"""Lieux d'exécution AWS → codes département.

- avis : « Lieu d'exécution principal » = ``FRK26 - Rhône`` (NUTS-3 + libellé) ; par lot : « Lieu d'exécution : 55 rue Louis Plasse
  69400 VILLEFRANCHE-SUR-SAONE » (adresse libre avec code postal) ;
- la liste JSON ne porte aucun lieu (le critère serveur ``localisation_region`` garantit seulement « au moins un lieu d'exécution
  dans la région ») ; l'adresse de l'**acheteur** n'est jamais utilisée.

Table NUTS-3 → département reprise d'e-marchespublics (``NUTS_AURA``, FRK25/26/28 observés dans les avis AWS de l'audit) complétée
par les libellés de départements pour les codes hors table.
"""
from __future__ import annotations

import re

from ..emp.lieux import NUTS_AURA, departement_depuis_cp
from ..mpe.html_utils import normaliser_pour_recherche

_RX_NUTS = re.compile(r"\b(FR[A-Z0-9]\d{2})\b")
_RX_CP = re.compile(r"(?<!\d)(\d{5})(?!\d)")
_DEPARTEMENTS = {
    "ain": "01", "allier": "03", "ardeche": "07", "cantal": "15", "drome": "26", "isere": "38", "loire": "42", "haute-loire": "43",
    "puy-de-dome": "63", "rhone": "69", "savoie": "73", "haute-savoie": "74",
}


def codes_depuis_principal(libelle: str | None) -> list[str]:
    """``"FRK26 - Rhône"`` → ``["69"]`` (NUTS AURA connu, sinon libellé de département AURA, sinon code postal d'une adresse :
    « 450 rue champs blancs 69420 LES HAIES » → ``["69"]`` — observé sur les avis réels, sinon vide)."""
    if not libelle:
        return []
    for nuts in _RX_NUTS.findall(libelle):
        if nuts in NUTS_AURA:
            return [NUTS_AURA[nuts]]
    lib = normaliser_pour_recherche(libelle.split("-", 1)[-1]).replace(" ", "-")
    d = _DEPARTEMENTS.get(lib)
    if d:
        return [d]
    return codes_depuis_adresse(libelle)


def codes_depuis_adresse(texte: str | None) -> list[str]:
    """``"55 rue Louis Plasse 69400 VILLEFRANCHE-SUR-SAONE"`` → ``["69"]`` (codes postaux, ordre d'apparition, sans doublon)."""
    out: list[str] = []
    for cp in _RX_CP.findall(texte or ""):
        d = departement_depuis_cp(cp)
        if d and d not in out:
            out.append(d)
    return out
