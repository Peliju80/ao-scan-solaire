"""Critères de la recherche publique **temporaire** ``rechercheCsl.action`` et pagination.

Paramètres serveur (audit §3.1) : ``searchCslBean.marche`` (3 Travaux / 2 Services / 1 Fournitures), ``.departement``
(codes ``!;!``-séparés : départements, DOM, régions ``R20``…), ``.intitule`` (mot-clé : sous-chaîne, phrase exacte,
titre + intitulés de lots + organisme + référence), ``.dlrpStart/.dlrpEnd`` (fenêtre de date limite ; vide = à
partir de maintenant), ``.lots`` (``true`` = consultations alloties seulement), ``.codeCPV`` (préfixe sur le CPV de
la consultation), ``.page`` (absolu, 0-indexé, sans état), ``.orderby`` (9 = du + récent au − récent).

Aucune sauvegarde possible par ce formulaire (la sauvegarde passe par ``espace/saveRecherche.action``, refusé
par le client).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .lieux import parametre_departements

NATURES = {"Travaux": "3", "Services": "2", "Fournitures": "1"}


@dataclass
class CriteresAchatpublic:
    nature: Optional[str] = "Travaux"            # libellé ou code ; None = toutes
    departements: list[str] = field(default_factory=list)   # codes ("01", "69", "R20"…) ; vide = toute la France
    mot_cle: Optional[str] = None                # facultatif (pré-filtre serveur ; sous-chaîne, pas de flou)
    alloties_seulement: bool = False
    code_cpv: Optional[str] = None               # préfixe sur le CPV de la consultation (rarement utile)
    date_limite_min: Optional[str] = None        # "jj/mm/aaaa" — vide = maintenant (comportement serveur) ; jamais fixé par le connecteur
    date_limite_max: Optional[str] = None
    tri: str = "9"

    def valeurs_formulaire(self, page: int = 0) -> dict[str, str]:
        code_nature = NATURES.get(self.nature or "", self.nature or "")
        return {
            "searchCslBean.initial": "0",
            "searchCslBean.intitule": self.mot_cle or "",
            "searchCslBean.marche": code_nature,
            "searchCslBean.region": "",
            "searchCslBean.departement": parametre_departements(self.departements),
            "searchCslBean.dlrpStart": self.date_limite_min or "",
            "searchCslBean.dlrpEnd": self.date_limite_max or "",
            "searchCslBean.procedure": "-1",
            "searchCslBean.codeCPV": self.code_cpv or "",
            "codeCPV": self.code_cpv or "",
            "searchCslBean.lots": "true" if self.alloties_seulement else "",
            "searchCslBean.page": str(page),
            "searchCslBean.orderby": self.tri,
        }

    @property
    def resume(self) -> str:
        parts = [self.nature or "toutes natures", ",".join(self.departements) or "France entière"]
        if self.mot_cle:
            parts.append(f"« {self.mot_cle} »")
        if self.alloties_seulement:
            parts.append("alloties")
        return " · ".join(parts)
