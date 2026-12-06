"""Dates AWS → ISO 8601.

- liste JSON : ``dateExp`` = ``"2026-09-29T14:00:00"`` (**UTC sans suffixe** ; l'interface ajoute « Z » → 16h00 Paris), ``datePub`` =
  ``"2026-08-06"`` (date seule), ``rectifie`` / ``annule`` = ``"2026-09-16T00:00:00"`` (minuit UTC : on garde la date) ;
- avis HTML : ``Remise des offres le 29/09/26 à 16h00``, ``Envoi le 06/08/26 à la publication``, ``AVIS RECTIFICATIF DU 16/09/26``
  (année sur 2 chiffres, heure Paris).
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Optional

from ..mpe.dates import PARIS, _localiser

_RX_UTC = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?Z?)?$")
_RX_FR = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{2,4})(?:\s*(?:à\s*)?(\d{1,2})\s*(?:h|:)\s*(\d{2})?)?")


def depuis_utc(texte: Optional[str]) -> Optional[str]:
    """``"2026-09-29T14:00:00"`` (UTC) → ``"2026-09-29T16:00:00+02:00"`` ; ``"2026-08-06"`` → ``"2026-08-06"``."""
    if not texte:
        return None
    m = _RX_UTC.match(texte.strip())
    if not m:
        return None
    a, mo, j, h, mi, s = m.groups()
    try:
        if h is None:
            return datetime(int(a), int(mo), int(j)).date().isoformat()
        dt = datetime(int(a), int(mo), int(j), int(h), int(mi), int(s or 0), tzinfo=timezone.utc)
        return (dt.astimezone(PARIS) if PARIS is not None else dt).isoformat()
    except ValueError:
        return None


def date_seule(texte: Optional[str]) -> Optional[str]:
    """``"2026-09-16T00:00:00"`` → ``"2026-09-16"`` (champs ``rectifie`` / ``annule`` : la date compte, pas l'heure UTC)."""
    if not texte:
        return None
    m = _RX_UTC.match(texte.strip())
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


def depuis_texte(texte: Optional[str]) -> Optional[str]:
    """``"29/09/26 à 16h00"`` → ``"2026-09-29T16:00:00+02:00"`` ; ``"06/08/26"`` → ``"2026-08-06"``."""
    if not texte:
        return None
    m = _RX_FR.search(" ".join(texte.split()))
    if not m:
        return None
    jour, mois, annee = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if annee < 100:
        annee += 2000
    try:
        if m.group(4) is not None:
            return _localiser(datetime(annee, mois, jour, int(m.group(4)), int(m.group(5) or 0))).isoformat()
        return datetime(annee, mois, jour).date().isoformat()
    except ValueError:
        return None
