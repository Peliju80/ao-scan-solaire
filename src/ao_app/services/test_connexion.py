"""« Tester la connexion » (Mon compte → Mes plateformes, 20/09/2026) : vérifie les identifiants du coffre d'UNE entreprise sans campagne.

Strictement en lecture seule et limité à l'authentification :
- AWS Solutions : :class:`~ao_collecte.aws.auth.AuthKeycloak` (grant ``password``, même mécanisme que le connecteur) — réussite = jeton
  réellement délivré par Keycloak ; les jetons sont oubliés aussitôt (``oublier()``), aucune recherche n'est lancée ;
- e-marchespublics : :class:`~ao_collecte.emp.prive.ClientEmpPrive.connecter` (formulaire de connexion « ancien mode », liste blanche du
  client : connexion seulement) — réussite = session établie ; rien d'autre n'est ouvert.

Résultats (mots-codes de ``comptes_plateformes.dernier_test_resultat``, colonnes déjà présentes depuis la phase 2 — aucune migration) :
``ok`` · ``refuse`` · ``captcha`` · ``erreur_reseau`` · ``erreur``. Les messages destinés au navigateur sont des libellés fixes ; la
réponse technique de la plateforme n'est jamais renvoyée. Les valeurs déchiffrées sont enregistrées dans ``redaction`` le temps du test
(masquage de tout journal) puis oubliées. Aucun secret n'est journalisé ni stocké.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

import requests

from ao_collecte.aws.auth import AuthKeycloak, ErreurAuthentification
from ao_collecte.aws.plateforme import PLATEFORME_AWS
from ao_collecte.emp.client import UrlInterdite
from ao_collecte.emp.plateforme import PLATEFORME_EMP
from ao_collecte.emp.prive import ClientEmpPrive, ErreurEspacePrive, IdentifiantsAbsents

from .coffre import Coffre, CompteInexistant, ErreurCoffre
from .redaction import enregistrer_valeurs, nettoyer, oublier_valeurs

log = logging.getLogger(__name__)

TIMEOUT_S = 25.0
DELAI_ENTRE_TESTS_S = 60.0
LIBELLES = {
    "ok": "✓ Connexion réussie",
    "refuse": "✗ Échec de connexion : identifiants refusés",
    "captcha": "✗ La plateforme demande un CAPTCHA : test impossible pour le moment",
    "erreur_reseau": "✗ Impossible de joindre la plateforme",
    "erreur": "✗ Échec de connexion : réponse inattendue de la plateforme",
}
LIBELLES_COURTS = {"ok": "Connexion réussie", "refuse": "identifiants refusés", "captcha": "CAPTCHA demandé",
                   "erreur_reseau": "plateforme injoignable", "erreur": "réponse inattendue"}


def _tester_aws(fn, timeout: float) -> str:
    session = requests.Session()
    auth = AuthKeycloak(PLATEFORME_AWS, session, timeout=timeout, identifiants_fn=fn)
    try:
        auth.connecter()                                  # POST du point token uniquement (liste blanche du client AWS)
        return "ok"
    except ErreurAuthentification as exc:
        m = str(exc)
        if "erreur réseau" in m:
            return "erreur_reseau"
        if "HTTP 40" in m or "refusée" in m:
            return "refuse"
        return "erreur"
    finally:
        auth.oublier()
        session.close()


def _tester_emp(fn, timeout: float) -> str:
    client = ClientEmpPrive(PLATEFORME_EMP, timeout=timeout, tentatives=1, identifiants_fn=fn)
    try:
        return "ok" if client.connecter() else "refuse"    # GET page de connexion + POST du formulaire, rien d'autre
    except IdentifiantsAbsents:
        return "refuse"
    except ErreurEspacePrive as exc:
        m = str(exc)
        if "CAPTCHA" in m:
            return "captcha"
        if "échec réseau" in m:
            return "erreur_reseau"
        if "refusée" in m:
            return "refuse"
        return "erreur"
    except UrlInterdite:
        return "erreur"
    finally:
        client.session.close()


TESTEURS: dict[str, Callable[[Callable[[], tuple[str, str]], float], str]] = {"aws": _tester_aws, "emp": _tester_emp}


class TesteurConnexion:
    """Un test à la fois par (entreprise, plateforme), au plus un par minute ; refusé pendant une campagne active (session EMP partagée)."""

    def __init__(self, testeurs: dict | None = None, delai_s: float = DELAI_ENTRE_TESTS_S):
        self.testeurs = testeurs or TESTEURS
        self.delai_s = delai_s
        self._derniers: dict[tuple[int, str], float] = {}
        self._verrou = threading.Lock()

    def trop_tot(self, entreprise_id: int, plateforme: str) -> float:
        """Secondes restantes avant qu'un nouveau test soit autorisé (0 = autorisé)."""
        with self._verrou:
            t = self._derniers.get((entreprise_id, plateforme))
        return max(0.0, t + self.delai_s - time.monotonic()) if t else 0.0

    def tester(self, coffre: Coffre, entreprise_id: int, plateforme: str, timeout: float = TIMEOUT_S) -> dict:
        """``{"resultat": mot-code, "message": libellé}`` ; enregistre date + résultat dans ``comptes_plateformes``."""
        if plateforme not in self.testeurs:
            raise ValueError(f"plateforme sans compte : {plateforme!r}")
        attente = self.trop_tot(entreprise_id, plateforme)
        if attente:
            return {"resultat": None, "message": f"Test déjà effectué il y a moins d'une minute : réessayez dans {int(attente) + 1} s."}
        with self._verrou:
            self._derniers[(entreprise_id, plateforme)] = time.monotonic()
        try:
            login, mdp = coffre.lire_pour_connexion(entreprise_id, plateforme)
        except CompteInexistant:
            return {"resultat": None, "message": "Aucun compte enregistré pour cette plateforme."}
        except ErreurCoffre as exc:
            return {"resultat": None, "message": f"Coffre indisponible : {exc}"}
        enregistrer_valeurs((login, mdp))
        try:
            def fn() -> tuple[str, str]:
                return login, mdp
            try:
                resultat = self.testeurs[plateforme](fn, timeout)
            except Exception as exc:                       # jamais la réponse technique vers le navigateur ; journal nettoyé
                log.warning("test de connexion %s : %s", plateforme, nettoyer(f"{type(exc).__name__}: {exc}"))
                resultat = "erreur"
        finally:
            login = mdp = None  # type: ignore[assignment]
            oublier_valeurs()
        coffre.noter_test(entreprise_id, plateforme, resultat)
        return {"resultat": resultat, "message": LIBELLES[resultat]}
