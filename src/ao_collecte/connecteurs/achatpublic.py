"""Connecteur Achatpublic — « La salle des marchés » (www.achatpublic.com) — accès publics uniquement.

Paramètres validés par l'audit (DOCUMENTATION/audit/achatpublic/achatpublic-audit-technique.md, 18/09/2026,
validé par le propriétaire du projet) :
- application Struts 2 (pas Atexo MPE) → paquet dédié :mod:`ao_collecte.achatpublic` ;
- **aucune connexion au compte** : recherche publique temporaire (nature + départements du profil, dates vides),
  fiche publique de chaque candidate (intitulés de lots, description, CPV, DCE/avis/questions en métadonnées),
  avis public (CPV par lot) des candidates alloties, vérification unitaire des absentes ;
- ≈ 12 pages + 118 fiches + ~40 avis ≈ 170 requêtes ≈ 6 min à 2 s de politesse (mesure du 18/09).

Le profil métier est celui de l'application (``profils/metiers/``) ; aucun mot-clé n'est envoyé au serveur par
défaut (le filtre local est plus complet : fautes tolérées, description, CPV par lot).
"""
from __future__ import annotations

from pathlib import Path

from ..achatpublic.client import ClientAchatpublic
from ..achatpublic.collecte import CollecteurAchatpublic, OptionsAchatpublic, criteres_depuis_profil, mots_serveur  # noqa: F401
from ..achatpublic.plateforme import PLATEFORME_ACHATPUBLIC, PlateformeAchatpublic  # noqa: F401
from ..achatpublic.recherche import CriteresAchatpublic  # noqa: F401
from ..mpe.collecte import ResultatCollecte
from ..profil_metier import ProfilMetier

RACINE_PROJET = Path(__file__).resolve().parents[3]
PROFIL_PILOTE = RACINE_PROJET / "profils" / "metiers" / "photovoltaique-solaire.json"


def charger_profil_pilote() -> ProfilMetier:
    return ProfilMetier.charger(PROFIL_PILOTE)


def options_achatpublic(profil: ProfilMetier | None, **kw) -> OptionsAchatpublic:
    return OptionsAchatpublic(criteres=criteres_depuis_profil(profil), **kw)


def collecter_achatpublic(profil: ProfilMetier | None = None, options: OptionsAchatpublic | None = None,
                          client: ClientAchatpublic | None = None, cles_a_verifier: list[str] | None = None) -> ResultatCollecte:
    """Collecte publique Achatpublic. ``profil=None`` → profil pilote (le filtre métier est toujours appliqué :
    sans profil, la recherche « toutes natures, toute la France » représenterait ~1 800 fiches)."""
    profil = profil or charger_profil_pilote()
    if options is None:
        options = options_achatpublic(profil)
    elif options.criteres is None:
        options.criteres = criteres_depuis_profil(profil)
    return CollecteurAchatpublic(PLATEFORME_ACHATPUBLIC, client).collecter(profil, options, cles_a_verifier)
