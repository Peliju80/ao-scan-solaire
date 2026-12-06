"""Dates e-marchespublics → ISO 8601 (Europe/Paris).

Formats observés (audit) :
- cartes et en-tête d'avis : ``30/09/2026 à 12h00``, ``12/10/2026 à 12:00``, ``21/09/2026 à 17 h 00`` ;
- avis eForms : ``30/09/2026 17:00 +02:00`` ; ``Date d'envoi de l'avis : 27/08/2026`` ;
- avis HTML classique : ``Remise des offres : 15/10/26 à 12h00`` (année sur 2 chiffres), ``Envoi à la publication le : 01/09/26`` ;
- espace connecté : ``30/09/2026 à 12 h 00``, ``12/10/2026 à 12:00``, avis FNS ``15 Octobre 2026 à 12:00`` (mois en lettres).
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Optional

from ..mpe.dates import _localiser

_RX = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{2,4})(?:\s*(?:à\s*)?(\d{1,2})\s*(?:h|:)\s*(\d{2})?)?")
_MOIS = {"janvier": 1, "fevrier": 2, "février": 2, "mars": 3, "avril": 4, "mai": 5, "juin": 6, "juillet": 7, "aout": 8, "août": 8,
         "septembre": 9, "octobre": 10, "novembre": 11, "decembre": 12, "décembre": 12}
_RX_LETTRES = re.compile(r"(\d{1,2})(?:er)?\s+([A-Za-zéûÉÛ]+)\s+(\d{4})(?:\s*(?:à|-|–)?\s*(\d{1,2})\s*(?:h|:)\s*(\d{2})?)?")


def depuis_texte(texte: Optional[str]) -> Optional[str]:
    """``"30/09/2026 à 12h00"`` → ``"2026-09-30T12:00:00+02:00"`` ; ``"01/09/26"`` → ``"2026-09-01"`` ; ``None`` si rien."""
    if not texte:
        return None
    t = " ".join(texte.split())
    m = _RX.search(t)
    if not m:
        m = _RX_LETTRES.search(t)
        if not m or m.group(2).lower() not in _MOIS:
            return None
        jour, mois, annee = int(m.group(1)), _MOIS[m.group(2).lower()], int(m.group(3))
    else:
        jour, mois, annee = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if annee < 100:
        annee += 2000
    try:
        if m.group(4) is not None:
            return _localiser(datetime(annee, mois, jour, int(m.group(4)), int(m.group(5) or 0))).isoformat()
        return datetime(annee, mois, jour).date().isoformat()
    except ValueError:
        return None
