"""Connecteur AWS Solutions (awsolutions.fr) — API JSON de recherche **authentifiée** (jeton Keycloak) + avis **publics**.

Architecture validée par le propriétaire le 19/09/2026 (DOCUMENTATION/audit/AWS/aws-audit-technique.md, §10-15 et décisions) :
- application React + API REST `/apiSelenee/` (pas Atexo MPE) → paquet dédié :mod:`ao_collecte.aws` ;
- connexion Keycloak (realm ``selenee``, client public ``selenee-web``, grant ``password``) → jeton Bearer **en mémoire** ; le compte
  ne sert qu'à cela (aucune lecture ni écriture de ses données : profil, abonnements, notifications, consultations enregistrées…) ;
- deux recherches temporaires séparées (mots métier « carrelage faience chape sols » ; ``must_CPV`` 5 codes exacts) × Travaux ×
  région 84 (= 12 départements du profil, lieux d'exécution) → union dédoublonnée par ``referenceAWS`` (clé ``aws:<referenceAWS>``) ;
- avis publics (pages HTML de marches-publics.info / sites AWS) ouverts seulement pour les candidats nouveaux, modifiés ou jamais lus ;
  jamais RC, DCE, question, dépôt, correspondance ;
- ≈ 1 jeton + 3 pages de recherche + ~65 avis au premier scan (~2 min) ; ≈ 4-15 requêtes ensuite.

Les identifiants ``AWS_SOLUTIONS_LOGIN`` / ``AWS_SOLUTIONS_PASSWORD`` sont lus par :mod:`ao_collecte.aws.auth` au moment de la
connexion (environnement ou ``.env``), jamais ici, jamais journalisés.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..aws.client import ClientAws
from ..aws.collecte import CollecteurAws, OptionsAws  # noqa: F401
from ..aws.plateforme import PLATEFORME_AWS, PlateformeAws  # noqa: F401
from ..aws.recherche import CriteresAws, criteres_depuis_profil, mots_serveur  # noqa: F401
from ..mpe.collecte import ResultatCollecte
from ..profil_metier import ProfilMetier

RACINE_PROJET = Path(__file__).resolve().parents[3]
PROFIL_PILOTE = RACINE_PROJET / "profils" / "metiers" / "photovoltaique-solaire.json"


def charger_profil_pilote() -> ProfilMetier:
    return ProfilMetier.charger(PROFIL_PILOTE)


def options_aws(profil: ProfilMetier | None, **kw) -> OptionsAws:
    return OptionsAws(criteres=criteres_depuis_profil(profil), **kw)


def etat_precedent_depuis_suivi(suivi) -> dict[str, dict]:
    """Meilleur état connu des consultations AWS du suivi (toutes) : signature de liste, avis déjà lu, détail à reprendre."""
    if suivi is None:
        return {}
    out: dict[str, dict] = {}
    for ligne in suivi.lister(plateforme=PLATEFORME_AWS.code):
        try:
            out[ligne["cle"]] = json.loads(ligne["donnees_json"])
        except (KeyError, TypeError, ValueError):
            continue
    return out


def cles_actives_depuis_suivi(suivi) -> list[str]:
    if suivi is None:
        return []
    return [l["cle"] for l in suivi.lister(plateforme=PLATEFORME_AWS.code, etat="active")]


def collecter_aws(profil: ProfilMetier | None = None, options: OptionsAws | None = None, client: ClientAws | None = None,
                  etat_precedent: dict[str, dict] | None = None, cles_a_verifier: list[str] | None = None) -> ResultatCollecte:
    """Collecte AWS. ``profil=None`` → profil pilote (le filtre est toujours appliqué : sans mots ni CPV, la recherche
    « Travaux × AURA » représenterait ~270 consultations et autant d'avis)."""
    profil = profil or charger_profil_pilote()
    if options is None:
        options = options_aws(profil)
    elif options.criteres is None:
        options.criteres = criteres_depuis_profil(profil)
    collecteur = CollecteurAws(PLATEFORME_AWS, client)
    try:
        return collecteur.collecter(profil, options, etat_precedent, cles_a_verifier)
    finally:
        collecteur.client.auth.oublier()      # aucun jeton ne survit au scan
