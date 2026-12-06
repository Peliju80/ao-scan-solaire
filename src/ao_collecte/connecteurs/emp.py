"""Connecteur e-marchespublics (Dematis) — site public `www.e-marchespublics.com` **+** espace entreprise connecté (lecture seule).

Architecture hybride validée par le propriétaire le 19/09/2026 (DOCUMENTATION/audit/e-marchespublics/, partie D) :
- découverte : recherche publique temporaire (catégorie + 12 départements du profil interne + une recherche par forme de mot)
  → candidats natifs avec mots responsables ; **les relayés « 26-… » (= Abonné) sont exclus** ;
- espace connecté (si ``EMP_LOGIN`` / ``EMP_PASSWORD`` sont dans ``.env`` — lus au moment du scan, jamais journalisés) :
  « Mes alertes reçues » → lignes Gratuit (parution, Dossier **enregistré jamais ouvert**, RECT, lots de l'infobulle), fusion
  par identifiant ; sans identifiants : mode public seul ;
- enrichissement des avis natifs sous quota strict commun (20 pages par scan, public + connecté, aucun contournement) ;
- objet = intitulé du marché (jamais le texte intégral) ; lots de tous les formats observés ; aucun DCE.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..emp.client import ClientEmp
from ..emp.collecte import CollecteurEmp, OptionsEmp  # noqa: F401
from ..emp.plateforme import PLATEFORME_EMP, PlateformeEmp  # noqa: F401
from ..emp.prive import ClientEmpPrive, identifiants_disponibles  # noqa: F401
from ..emp.recherche import CriteresEmp, criteres_depuis_profil, mots_serveur  # noqa: F401
from ..mpe.collecte import ResultatCollecte
from ..profil_metier import ProfilMetier

RACINE_PROJET = Path(__file__).resolve().parents[3]
PROFIL_PILOTE = RACINE_PROJET / "profils" / "metiers" / "photovoltaique-solaire.json"


def charger_profil_pilote() -> ProfilMetier:
    return ProfilMetier.charger(PROFIL_PILOTE)


def options_emp(profil: ProfilMetier | None, **kw) -> OptionsEmp:
    return OptionsEmp(criteres=criteres_depuis_profil(profil), **kw)


def etat_precedent_depuis_suivi(suivi) -> dict[str, dict]:
    """Meilleur état connu des consultations e-marchespublics du suivi (toutes, actives ou non) : sert au backlog
    (état d'enrichissement, date de première détection) et à la reprise du détail déjà lu (liens Dossier compris)."""
    if suivi is None:
        return {}
    out: dict[str, dict] = {}
    for ligne in suivi.lister(plateforme=PLATEFORME_EMP.code):
        try:
            out[ligne["cle"]] = json.loads(ligne["donnees_json"])
        except (KeyError, TypeError, ValueError):
            continue
    return out


def collecter_emp(profil: ProfilMetier | None = None, options: OptionsEmp | None = None, client: ClientEmp | None = None,
                  etat_precedent: dict[str, dict] | None = None, client_prive: ClientEmpPrive | None = None) -> ResultatCollecte:
    """Collecte e-marchespublics. ``profil=None`` → profil pilote (le filtre est toujours appliqué : la recherche publique sans mot
    représenterait ~500 avis Travaux × AURA). ``client_prive`` : injectable (tests) ; sinon construit au scan si des identifiants
    existent, avec le **même compteur de quota** que le client public."""
    profil = profil or charger_profil_pilote()
    if options is None:
        options = options_emp(profil)
    elif options.criteres is None:
        options.criteres = criteres_depuis_profil(profil)
    if options.utiliser_compte is None:
        # espace connecté implicite seulement pour un usage réel (aucun client, ou le vrai ``ClientEmp``) — jamais avec un client simulé
        options.utiliser_compte = client is None or type(client) is ClientEmp
    return CollecteurEmp(PLATEFORME_EMP, client, client_prive).collecter(profil, options, etat_precedent)
