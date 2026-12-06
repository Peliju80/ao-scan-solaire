"""Verrou fichier inter-processus du lanceur (un seul lanceur à la fois), compatible ``flock`` sous Linux (o2switch / cron) et
``msvcrt.locking`` sous Windows (tests locaux). Le fichier de verrou vit dans ``donnees/`` (jamais versionné).

Usage : ``with VerrouFichier(config.donnees_verrou()) as v: if not v.acquis: return`` — ou, dans le cron, ``flock -n`` en plus,
ceinture et bretelles (les deux mécanismes verrouillent le même fichier)."""
from __future__ import annotations

import os
from pathlib import Path

try:                                    # POSIX (o2switch)
    import fcntl
except ImportError:                     # Windows
    fcntl = None
    import msvcrt


class VerrouFichier:
    def __init__(self, chemin: str | Path):
        self.chemin = Path(chemin)
        self._fd = None
        self.acquis = False

    def acquerir(self) -> bool:
        """Non bloquant : ``True`` si le verrou est pris, ``False`` si un autre processus le détient."""
        self.chemin.parent.mkdir(parents=True, exist_ok=True)
        self._fd = os.open(self.chemin, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                msvcrt.locking(self._fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            os.close(self._fd)
            self._fd = None
            return False
        try:                                                    # trace du détenteur (diagnostic) — sans importance fonctionnelle
            os.lseek(self._fd, 0, os.SEEK_END)
            os.write(self._fd, f"{os.getpid()}\n".encode("ascii"))
        except OSError:
            pass
        self.acquis = True
        return True

    def liberer(self) -> None:
        if self._fd is None:
            return
        try:
            if fcntl is not None:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            else:
                try:
                    os.lseek(self._fd, 0, os.SEEK_SET)
                    msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        finally:
            os.close(self._fd)
            self._fd = None
            self.acquis = False

    def __enter__(self) -> "VerrouFichier":
        self.acquerir()
        return self

    def __exit__(self, *exc) -> None:
        self.liberer()
