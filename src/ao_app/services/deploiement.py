"""Aides au déploiement automatique (o2switch, ``scripts/deployer.sh``) — 20/09/2026.

- :func:`campagne_active` : une campagne ``en_cours`` ou ``demandee`` existe-t-elle ? (le déployeur ne redémarre jamais Passenger ni ne
  migre pendant une campagne) ;
- :func:`sauvegarder_bases` : copie cohérente (API ``backup`` SQLite, compatible WAL) de ``ao.sqlite`` et ``central.sqlite`` dans
  ``donnees/sauvegardes/<horodatage>/`` avant toute mise à jour, vérification d'intégrité, rotation (``conserver`` dernières).

Multi-entreprise (22/09/2026, étape 2) : les deux fonctions couvrent **toutes** les bases métier connues (:func:`ao_app.services.espaces.
bases_metier` : base historique + bases des entreprises). Une base d'entreprise est sauvegardée sous son chemin relatif à ``donnees/``
(``entreprises/2/ao.sqlite``) pour ne jamais écraser ``ao.sqlite``.

Aucun secret n'est lu ni affiché : les bases sont copiées telles quelles (comptes plateformes chiffrés), ``.env`` n'est jamais touché.
"""
from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Optional

from ..config import Config
from .espaces import bases_metier


def _campagne_active_dans(db: Path) -> Optional[dict]:
    if not Path(db).is_file():
        return None
    cnx = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    cnx.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in cnx.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "campagnes" not in tables:
            return None
        c = cnx.execute("SELECT id, etat FROM campagnes WHERE etat IN ('en_cours', 'demandee') ORDER BY id LIMIT 1").fetchone()
        return dict(c) if c else None
    finally:
        cnx.close()


def campagne_active(config: Config) -> Optional[dict]:
    """``{id, etat}`` de la première campagne ``en_cours`` / ``demandee`` trouvée dans l'une des bases métier, sinon ``None``.
    Base absente = aucune campagne. Lecture seule (``mode=ro``) : aucune base n'est créée."""
    for db in bases_metier(config):
        c = _campagne_active_dans(db)
        if c:
            return c
    return None


def _copier(source: Path, cible: Path) -> None:
    src = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
    dst = sqlite3.connect(cible)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    v = sqlite3.connect(f"file:{cible.as_posix()}?mode=ro", uri=True)
    try:
        if v.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError(f"sauvegarde non conforme : {cible.name}")
    finally:
        v.close()


def sauvegarder_bases(config: Config, conserver: int = 5, dossier: Path | None = None, horodatage: str | None = None) -> dict:
    """Sauvegarde toutes les bases métier connues et ``central.sqlite`` (celles qui existent) dans ``<dossier>/<horodatage>/`` puis ne
    garde que les ``conserver`` dossiers les plus récents. Renvoie ``{"dossier": Path, "fichiers": [...], "supprimes": [...]}``.
    Une base d'entreprise hors ``donnees/`` est copiée sous ``autres/<n>/<nom>``."""
    dossier = Path(dossier) if dossier else Path(config.db).parent / "sauvegardes"
    horodatage = horodatage or datetime.now().strftime("%Y-%m-%d_%H%M%S")
    cible = dossier / horodatage
    n = 1
    while cible.exists():
        n += 1
        cible = dossier / f"{horodatage}-{n}"
    cible.mkdir(parents=True, exist_ok=False)
    fichiers = []
    racine_donnees = Path(config.db).parent
    for n, source in enumerate([*bases_metier(config), Path(config.central)]):
        if not source.is_file():
            continue
        try:
            relatif = source.resolve().relative_to(racine_donnees.resolve())
        except ValueError:
            relatif = Path("autres") / str(n) / source.name
        (cible / relatif).parent.mkdir(parents=True, exist_ok=True)
        _copier(source, cible / relatif)
        fichiers.append(cible / relatif)
    if not fichiers:
        cible.rmdir()
        raise RuntimeError("aucune base à sauvegarder")
    supprimes = []
    anciens = sorted((d for d in dossier.iterdir() if d.is_dir()), key=lambda d: d.name)
    for d in anciens[:-max(conserver, 1)] if conserver > 0 else []:
        shutil.rmtree(d)
        supprimes.append(d)
    return {"dossier": cible, "fichiers": fichiers, "supprimes": supprimes}
