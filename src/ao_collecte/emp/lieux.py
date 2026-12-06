"""Lieux e-marchespublics → codes département.

- carte d'un avis **natif** : « 74000 ANNECY », « 01103 BOURG EN BRESSE CEDEX », « 6 Lyon Cedex 02 » (CP tronqué → inconnu)
  = code postal + ville de l'**acheteur** (pas nécessairement le lieu d'exécution) ;
- carte d'un avis **relayé** : « 73 », « 20A », ou liste « 01 03 07 … » (multi-départements) ;
- texte d'un avis : « Lieu principal d'exécution du marché : … 71480 Cuiseaux », « Lieu d'exécution de tous les lots du
  marché : … 03230 Paray-Le-Frésil », eForms « Lieu d'exécution Ville : … Subdivision pays (NUTS) : Rhône ( FRK26 ) »
  (le code postal ou le NUTS de l'acheteur et des organismes de recours ne sont volontairement pas utilisés).

Aucun code « FR » n'est produit : la plateforme n'exprime pas « France entière » ; un lieu illisible donne ``[]``
(zone ``inconnue`` pour le profil, conservée et signalée).
"""
from __future__ import annotations

import re

# NUTS 3 d'Auvergne-Rhône-Alpes (nomenclature NUTS 2021 ; FRK26 = Rhône observé dans un avis eForms de l'audit,
# les autres codes proviennent de la nomenclature — À CONFIRMER au fil des avis)
NUTS_AURA = {"FRK11": "03", "FRK12": "15", "FRK13": "43", "FRK14": "63", "FRK21": "01", "FRK22": "07", "FRK23": "26",
             "FRK24": "38", "FRK25": "42", "FRK26": "69", "FRK27": "73", "FRK28": "74"}

_RX_CP = re.compile(r"(?<!\d)(\d{5})(?!\d)")
_RX_LIEU_EXEC = re.compile(r"(?i)lieu[^:]{0,60}ex[ée]cution[^:]{0,40}:\s*(.{0,160})")
_RX_NUTS = re.compile(r"\b(FRK\d{2})\b")
_RX_STOP = re.compile(r"\s(?:Code [Pp]ostal|Adresse|Classification CPV|Dur[ée]e|Forme du march|Mots descripteurs|Valeur estim)\b")


def departement_depuis_cp(cp: str) -> str | None:
    if not re.fullmatch(r"\d{5}", cp or ""):
        return None
    if cp.startswith("97") or cp.startswith("98"):
        return cp[:3]
    if cp.startswith("20"):
        return "2A" if int(cp) < 20200 else "2B"
    return cp[:2]


def codes_depuis_lieu(libelle: str | None) -> list[str]:
    """Libellé d'une carte → codes département (liste vide si illisible)."""
    if not libelle:
        return []
    t = " ".join(libelle.split())
    m = re.match(r"^(\d{5})\b", t)
    if m:                                        # « 74000 ANNECY » : CP en tête
        d = departement_depuis_cp(m.group(1))
        return [d] if d else []
    if re.fullmatch(r"(?:\d{2}|2[AB]|20[AB])(?:\s+(?:\d{2}|2[AB]|20[AB]))*", t):   # « 73 », « 20A », « 01 03 07 »
        out: list[str] = []
        for x in t.split():
            x = {"20A": "2A", "20B": "2B"}.get(x, x)
            if x not in out:
                out.append(x)
        return out
    return []


def codes_depuis_texte(texte: str | None) -> list[str]:
    """Codes département tirés du texte d'un avis : codes postaux et codes NUTS AURA des mentions « Lieu … d'exécution »
    seulement. Ordre d'apparition, sans doublon."""
    if not texte:
        return []
    out: list[str] = []
    for m in _RX_LIEU_EXEC.finditer(texte):
        seg = _RX_STOP.split(m.group(1).lstrip(": "), maxsplit=1)[0]   # s'arrête aux libellés suivants (« Code Postal : … » de l'acheteur…)
        for cp in _RX_CP.findall(seg):
            d = departement_depuis_cp(cp)
            if d and d not in out:
                out.append(d)
        for nuts in _RX_NUTS.findall(seg):
            d = NUTS_AURA.get(nuts)
            if d and d not in out:
                out.append(d)
    return out
