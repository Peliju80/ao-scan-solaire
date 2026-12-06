"""Conversion des dates MPE vers ISO 8601 (fuseau Europe/Paris)."""
from __future__ import annotations

import re
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Optional

try:
    from zoneinfo import ZoneInfo
    PARIS = ZoneInfo("Europe/Paris")
except Exception:  # pragma: no cover - environnement sans base de fuseaux
    PARIS = None

# Abréviations affichées dans les listes MPE ("11 Sept. 2026", "21 Août 2026", "8 Juil. 2026").
# "Fév." et "Avril" observés sur PLACE (audit du 18/09/2026, écart n° 1) — même moteur que l'Ain.
_MOIS = {
    "janv": 1, "jan": 1, "févr": 2, "fév": 2, "fev": 2, "fevr": 2, "mars": 3, "mar": 3, "avr": 4, "avril": 4,
    "mai": 5, "juin": 6, "juil": 7, "août": 8, "aout": 8, "sept": 9, "sep": 9, "oct": 10, "nov": 11,
    "déc": 12, "dec": 12,
}


def _localiser(dt: datetime) -> datetime:
    if dt.tzinfo is None and PARIS is not None:
        dt = dt.replace(tzinfo=PARIS)
    return dt


def depuis_rfc822(texte: Optional[str]) -> Optional[str]:
    """``"Fri, 25 Sep 2026 12:00:00 +0200"`` → ``"2026-09-25T12:00:00+02:00"``.
    Les dates "1970" (valeur absente côté MPE) renvoient ``None``."""
    if not texte:
        return None
    try:
        dt = parsedate_to_datetime(texte.strip())
    except (TypeError, ValueError):
        return None
    if dt.year <= 1971:
        return None
    return dt.isoformat()


def depuis_liste(jour: str, mois: str, annee: str, heure: Optional[str] = None) -> Optional[str]:
    """``("25", "Sept.", "2026", "12:00")`` → ISO. Sans heure → date seule ``"2026-09-25"``."""
    m = _MOIS.get(mois.strip(" .").lower())
    if not m:
        return None
    try:
        if heure:
            h, mi = heure.split(":")
            return _localiser(datetime(int(annee), m, int(jour), int(h), int(mi))).isoformat()
        return datetime(int(annee), m, int(jour)).date().isoformat()
    except ValueError:
        return None


def depuis_fiche(texte: Optional[str]) -> Optional[str]:
    """``"25/09/2026 12:00"`` ou ``"25/09/2026"`` → ISO."""
    if not texte:
        return None
    m = re.search(r"(\d{2})/(\d{2})/(\d{4})(?:\s+(\d{1,2}):(\d{2}))?", texte)
    if not m:
        return None
    j, mo, a, h, mi = m.groups()
    try:
        if h is not None:
            return _localiser(datetime(int(a), int(mo), int(j), int(h), int(mi))).isoformat()
        return datetime(int(a), int(mo), int(j)).date().isoformat()
    except ValueError:
        return None
