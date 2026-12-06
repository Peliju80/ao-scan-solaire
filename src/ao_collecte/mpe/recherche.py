"""Critères d'une recherche publique **temporaire** (formulaire ``EntrepriseAdvancedSearch&searchAnnCons``).

Traduit des critères internes (mots-clés, catégorie, type d'annonce, départements) en valeurs du formulaire
PRADO envoyées avec le bouton ``lancerRecherche`` — le seul bouton du formulaire autorisé par
:mod:`ao_collecte.mpe.prado`. Rien n'est enregistré côté plateforme : les cases « sauvegarder la recherche /
créer une alerte » restent décochées et le nom de recherche vide (contrôlé par ``prado.charge_postback``).

Observé pendant l'audit PLACE (18/09/2026, §3) : mots-clés = logique OU, recherche floue, cherche dans
titre + objet + intitulés et descriptions de lots ; ``categorie`` 1 = Travaux ; ``annonceType`` 3 = annonce de
consultation ; lieux d'exécution = ids internes MPE des départements (``idsSelectedGeoN2`` au format
``,,302,221,…,`` et ``numSelectedGeoN2`` au format ``01_03_…``), identiques sur l'Ain et PLACE ; fenêtres
de dates vidées pour ne rien exclure (le délai avant date limite n'est pas un critère du connecteur).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .html_utils import normaliser_pour_recherche

PREFIXE_FORMULAIRE = "ctl0$CONTENU_PAGE$AdvancedSearch$"
CIBLE_LANCER_RECHERCHE = PREFIXE_FORMULAIRE + "lancerRecherche"

CATEGORIES = {"travaux": "1", "fournitures": "2", "services": "3"}
TYPES_ANNONCE = {"consultation": "3", "tous": "0"}

_REFERENTIEL = Path(__file__).with_name("lieux_execution.json")


def ids_departements() -> dict[str, int]:
    """Code département (« 01 », « 2A ») → id interne MPE (référentiel relevé sur PLACE, identique sur l'Ain)."""
    d = json.loads(_REFERENTIEL.read_text(encoding="utf-8"))
    return {code: v["id"] for code, v in d["departements"].items()}


@dataclass
class CriteresRecherche:
    mots_cles: list[str] = field(default_factory=list)
    categorie: str | None = "Travaux"           # None = toutes
    type_annonce: str = "consultation"
    departements: list[str] = field(default_factory=list)

    @property
    def texte_mots_cles(self) -> str:
        """Mots envoyés au moteur, sans accents (forme testée pendant l'audit : « carrelage faiences sols chapes »)."""
        return " ".join(normaliser_pour_recherche(m) for m in self.mots_cles).strip()

    def valeurs_formulaire(self) -> dict[str, str]:
        ref = ids_departements()
        inconnus = [d for d in self.departements if d not in ref]
        if inconnus:
            raise ValueError(f"départements sans id MPE connu : {inconnus}")
        ids = [ref[d] for d in self.departements]
        v = {
            "keywordSearch": self.texte_mots_cles,
            "keywordSearchBottom": "",
            "categorie": CATEGORIES.get((self.categorie or "").lower(), "0"),
            "annonceType": TYPES_ANNONCE.get(self.type_annonce, "3"),
            "idsSelectedGeoN2": ("," + ",".join(str(i) for i in ids) + ",") if ids else "",
            "numSelectedGeoN2": "_".join(self.departements),
            # fenêtres de dates vidées : aucune restriction de date côté serveur
            "dateMiseEnLigneStart": "", "dateMiseEnLigneEnd": "",
            "dateMiseEnLigneCalculeStart": "", "dateMiseEnLigneCalculeEnd": "",
        }
        if ids:
            v["idsSelectedGeoN2"] = "," + v["idsSelectedGeoN2"]   # format observé : ",,302,221,…,"
        return {PREFIXE_FORMULAIRE + k: val for k, val in v.items()}
