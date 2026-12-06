"""Profils métier disponibles (``profils/metiers/*.json``) — lecture seule.

Le profil pilote n'est pas modifié : son libellé d'affichage court est défini ici (côté application), le libellé
complet du JSON reste consultable dans la fiche du profil.

Résolution ENTREPRISE → PROFIL (22/09/2026, multi-entreprise étape 1) — **centralisée** dans :func:`pour_entreprise` :
``entreprises.profil_code`` renseigné → ce profil (absent du dossier → :class:`ProfilIntrouvable`) ; NULL → comportement
historique = premier profil du dossier (ordre alphabétique des fichiers), exactement comme avant pour l'entreprise 1. Le code
de profil envoyé par un navigateur n'est jamais une source de vérité : les routes et les campagnes Web passent par cette fonction.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ao_collecte.profil_metier import ProfilMetier

from ..config import Config
from .normalisation import DEPARTEMENTS

LIBELLES_AFFICHAGE = {
    "photovoltaique-solaire": "Photovoltaïque / Panneaux solaires",
}


@dataclass
class FicheProfil:
    code: str
    libelle_court: str
    libelle_complet: str
    mots_cles: list[str]
    cpv: list[str]
    categorie: str | None
    departements: list[str]
    combinaison: str
    tolerance_fautes: bool
    version: int
    chemin: Path

    @property
    def zone(self) -> str:
        if not self.departements:
            return "non filtrée"
        return ", ".join(self.departements)

    @property
    def departements_libelles(self) -> list[str]:
        return [f"{d} — {DEPARTEMENTS.get(d, '')}".strip(" —") for d in self.departements]

    def charger(self) -> ProfilMetier:
        return ProfilMetier.charger(self.chemin)


def lister(config: Config) -> list[FicheProfil]:
    fiches = []
    for chemin in sorted(config.profils.glob("*.json")):
        p = ProfilMetier.charger(chemin)
        fiches.append(FicheProfil(code=p.code, libelle_court=LIBELLES_AFFICHAGE.get(p.code, p.libelle.split(" — ")[0]),
                                  libelle_complet=p.libelle, mots_cles=list(p.mots_cles), cpv=list(p.cpv), categorie=p.categorie,
                                  departements=list(p.departements), combinaison=p.combinaison,
                                  tolerance_fautes=p.tolerance_fautes, version=p.version, chemin=chemin))
    return fiches


def trouver(config: Config, code: str) -> FicheProfil | None:
    return next((f for f in lister(config) if f.code == code), None)


class ProfilIntrouvable(LookupError):
    """``entreprises.profil_code`` désigne un fichier absent de ``profils/metiers/`` (configuration à corriger, jamais de repli silencieux)."""


def pour_entreprise(config: Config, profil_code: str | None) -> FicheProfil | None:
    """Profil métier d'une entreprise d'après son ``profil_code`` (base centrale) : renseigné → ce profil ; NULL / vide →
    comportement historique (premier profil du dossier, ``None`` si le dossier est vide)."""
    code = (profil_code or "").strip()
    if code:
        fiche = trouver(config, code)
        if fiche is None:
            raise ProfilIntrouvable(f"profil métier « {code} » introuvable dans {config.profils}")
        return fiche
    fiches = lister(config)
    return fiches[0] if fiches else None


def zone_hors_69(fiche: FicheProfil | None) -> list[str]:
    """Départements du profil de l'entreprise sauf le Rhône (69) — filtre d'affichage « AURA hors 69 » (jamais un profil, jamais
    l'union des fichiers du dossier)."""
    if fiche is None:
        return []
    return sorted(d for d in dict.fromkeys(fiche.departements) if d != "69")
