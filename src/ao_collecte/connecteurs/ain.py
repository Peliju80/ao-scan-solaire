"""Connecteur Marchés publics des acheteurs de l'Ain (marchespublics.ain.fr) — accès publics uniquement.

Paramètres validés par l'audit (DOCUMENTATION/audit/ain/ain-audit-technique.md) :
- instance Atexo MPE sans préfixe ``/app.php`` ;
- flux RSS public ``rssOnline.xml`` (généré chaque jour vers 06:30, ttl 1440 min) ;
- 47 consultations en cours au 18/09/2026 → énumération complète via ``&AllCons`` (3 pages de 20).
"""
from __future__ import annotations

from pathlib import Path

from ..mpe.client import ClientMpe
from ..mpe.collecte import CollecteurMpe, OptionsCollecte, ResultatCollecte
from ..mpe.modele import PlateformeMpe
from ..profil_metier import ProfilMetier

RACINE_PROJET = Path(__file__).resolve().parents[3]

PLATEFORME_AIN = PlateformeMpe(
    code="ain",
    nom="Marchés publics des acheteurs de l'Ain",
    base_url="https://marchespublics.ain.fr",
    prefixe_fiche="",
    flux_rss="rssOnline.xml",
    taille_page_max=20,
    delai_requetes_s=1.0,
)

PROFIL_PILOTE = RACINE_PROJET / "profils" / "metiers" / "photovoltaique-solaire.json"


def charger_profil_pilote() -> ProfilMetier:
    return ProfilMetier.charger(PROFIL_PILOTE)


def collecter_ain(profil: ProfilMetier | None = None, options: OptionsCollecte | None = None,
                  client: ClientMpe | None = None) -> ResultatCollecte:
    """Collecte publique complète de l'Ain. ``profil=None`` → aucun filtre métier."""
    return CollecteurMpe(PLATEFORME_AIN, client).collecter(profil, options)
