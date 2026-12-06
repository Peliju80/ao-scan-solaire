"""Lieux d'exécution Achatpublic : libellés texte → codes département (``"69"``), ``"FR"`` (France métropolitaine /
nationale), DOM (``"974"``), Corse (``"20"`` tel que codé par la plateforme).

Formes observées (audit §4) : un nom de département (« Rhône »), « France Métropolitaine », ou une liste
« 01 - Ain 03 - Allier 10 - Aube … ». Le référentiel ``lieux.json`` (120 entrées : départements, DOM, régions
``R01``…``R23``) est extrait du JavaScript d'autocomplétion du site (``script-initform.js``).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from ..mpe.html_utils import normaliser_pour_recherche

_REF = json.loads((Path(__file__).parent / "lieux.json").read_text(encoding="utf-8"))
CODES: dict[str, str] = {e["code"]: e["libelle"] for e in _REF}          # "69" → "Rhône", "R20" → "Auvergne-Rhônes-Alpes"
_PAR_LIBELLE: dict[str, str] = {normaliser_pour_recherche(e["libelle"]): e["code"] for e in _REF}
# variantes d'orthographe rencontrées dans les fiches (le site écrit « Rhônes » dans la région, « Rhône » ailleurs)
_PAR_LIBELLE.update({"auvergne-rhone-alpes": "R20", "auvergne rhone alpes": "R20", "corse-du-sud": "20", "haute-corse": "20",
                     "la reunion": "974", "reunion": "974"})
REGIONS: dict[str, list[str]] = {
    # composition des régions telle qu'observée côté serveur (R20 ≡ 12 départements, 118 = 118 résultats — audit §4)
    "R20": ["01", "03", "07", "15", "26", "38", "42", "43", "63", "69", "73", "74"],
}
_RX_LISTE = re.compile(r"(?<!\d)(\d{2,3}|2A|2B)\s*-\s*[A-Za-zÀ-ÿ]")


def codes_depuis_libelle(libelle: str | None) -> list[str]:
    """« Rhône » → ``["69"]`` ; « France Métropolitaine » → ``["FR"]`` ; « 01 - Ain 03 - Allier » → ``["01", "03"]`` ;
    inconnu → ``[]`` (le libellé brut est conservé par ailleurs dans ``lieu_execution_libelle``)."""
    if not libelle:
        return []
    t = " ".join(libelle.split())
    codes = _RX_LISTE.findall(t)
    if codes:
        return list(dict.fromkeys(codes))
    n = normaliser_pour_recherche(t)
    if n.startswith("france"):
        return ["FR"]
    code = _PAR_LIBELLE.get(n)
    if code:
        return REGIONS.get(code, [code]) if code.startswith("R") else [code]
    return []


def parametre_departements(codes: list[str]) -> str:
    """Valeur du champ ``searchCslBean.departement`` : codes joints par ``!;!`` (observé dans le JS du formulaire)."""
    return "!;!".join(dict.fromkeys(c for c in codes if c and c != "FR"))
