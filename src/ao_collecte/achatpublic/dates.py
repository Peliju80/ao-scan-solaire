"""Dates Achatpublic → ISO 8601 (Europe/Paris).

Formats observés (audit §5.1) :
- carte de liste / entête de fiche : ``21 Sept. 2026 12 : 00`` (3 spans : jour, « Sept. 2026 », « 12 : 00 ») ;
- bloc description de la fiche : ``21 septembre 2026 12:00 (heure de Paris)``, ``3 août 2026 10:36 (heure de Paris)`` ;
- avis : ``21 septembre 2026 à 12 h 00``, ``29/07/2026``, ``02.10.2026 à 16h00`` ;
- onglet Pièces : ``03/08/26`` (date d'une archive DCE) ;
- « Indéterminée » (systèmes d'acquisition dynamique) → ``None``.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Optional

from ..mpe.dates import _MOIS, _localiser

_MOIS_LONGS = {
    "janvier": 1, "fevrier": 2, "février": 2, "mars": 3, "avril": 4, "mai": 5, "juin": 6, "juillet": 7,
    "aout": 8, "août": 8, "septembre": 9, "octobre": 10, "novembre": 11, "decembre": 12, "décembre": 12,
}
_RX_TEXTE = re.compile(r"(\d{1,2})\s+([A-Za-zéûÉÛ]+)\.?\s+(\d{4})(?:\s*(?:à\s*)?(\d{1,2})\s*[:h]\s*(\d{2})?)?", re.I)
_RX_NUM = re.compile(r"(\d{1,2})[/.](\d{1,2})[/.](\d{2,4})(?:\s*(?:à\s*)?(\d{1,2})\s*[:h]\s*(\d{2})?)?")


def _mois(nom: str) -> Optional[int]:
    n = nom.strip(" .").lower()
    return _MOIS_LONGS.get(n) or _MOIS.get(n) or _MOIS.get(n[:4]) or _MOIS.get(n[:3])


def _iso(annee: int, mois: int, jour: int, heure: Optional[str], minute: Optional[str]) -> Optional[str]:
    try:
        if heure is not None:
            return _localiser(datetime(annee, mois, jour, int(heure), int(minute or 0))).isoformat()
        return datetime(annee, mois, jour).date().isoformat()
    except ValueError:
        return None


def depuis_texte(texte: Optional[str]) -> Optional[str]:
    """``"21 Sept. 2026 12 : 00"``, ``"21 septembre 2026 12:00 (heure de Paris)"``, ``"21 septembre 2026 à 12 h 00"``,
    ``"03/08/26"``, ``"02.10.2026 à 16h00"`` → ISO. ``None`` si vide ou « Indéterminée »."""
    if not texte:
        return None
    t = " ".join(texte.split())
    if "indétermin" in t.lower() or "indetermin" in t.lower():
        return None
    m = _RX_TEXTE.search(t)
    if m:
        mois = _mois(m.group(2))
        if mois:
            return _iso(int(m.group(3)), mois, int(m.group(1)), m.group(4), m.group(5))
    m = _RX_NUM.search(t)
    if m:
        annee = int(m.group(3))
        if annee < 100:
            annee += 2000
        return _iso(annee, int(m.group(2)), int(m.group(1)), m.group(4), m.group(5))
    return None


def depuis_carte(jour: Optional[str], mois_annee: Optional[str], heure: Optional[str]) -> Optional[str]:
    """Les trois spans de la carte : ``("21", "Sept. 2026", "12 : 00")`` → ISO."""
    if not jour or not mois_annee:
        return None
    return depuis_texte(f"{jour} {mois_annee} {heure or ''}")
