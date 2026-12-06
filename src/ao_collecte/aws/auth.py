"""Authentification Keycloak (OpenID Connect) d'AWS Solutions — jeton Bearer **en mémoire seulement**.

Mécanisme validé le 19/09/2026 (audit §2) : ``POST /auth/realms/selenee/protocol/openid-connect/token`` avec
``grant_type=password`` sur le client public ``selenee-web`` → ``access_token`` (~300 s) + ``refresh_token`` (~1 800 s).

Règles :
- les identifiants sont lus dans les variables d'environnement ``AWS_SOLUTIONS_LOGIN`` / ``AWS_SOLUTIONS_PASSWORD`` (ou dans le
  fichier ``.env`` de la racine du projet, ignoré par Git) **au moment de la connexion**, jamais conservés ni journalisés ;
  ``identifiants_fn`` (ajout du 19/09/2026, préparation multi-entreprise) permet à l'appelant de fournir sa propre source
  d'identifiants (fermeture appelée au moment de la connexion seulement) ; sans ce paramètre, le comportement ``.env`` reste le défaut ;
- aucun jeton n'est écrit sur disque ; ``repr``/``str`` ne montrent jamais de jeton ; ``masquer()`` nettoie tout message ;
- renouvellement : ``refresh_token`` avant l'expiration du jeton d'accès (marge ``marge_jeton_s``), reconnexion par mot de passe si le
  refresh est expiré ou refusé ; ``ErreurAuthentification`` explicite (identifiants absents, refus du serveur, réponse inattendue).
"""
from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path
from typing import Callable, Optional

import requests

from .plateforme import PLATEFORME_AWS, PlateformeAws

log = logging.getLogger(__name__)

VAR_LOGIN = "AWS_SOLUTIONS_LOGIN"
VAR_MDP = "AWS_SOLUTIONS_PASSWORD"
RACINE_PROJET = Path(__file__).resolve().parents[3]
UA = "ao-collecte/0.1 (veille appels d'offres ; lecture seule)"

_RX_SECRETS = [
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._-]{16,}"), r"\1***"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "***JWT***"),
    (re.compile(r"\b(access_token|refresh_token|id_token|session_state|password|username|code)([=:\"']+\s*\"?)[^&\"'\s,}]+"), r"\1\2***"),
]


class ErreurAuthentification(RuntimeError):
    """Connexion impossible (identifiants absents, refus du serveur, réponse inattendue). Le message ne contient aucun secret."""


def masquer(texte: str) -> str:
    """Masque jetons, codes OIDC et identifiants dans un texte destiné aux journaux ou aux messages d'erreur."""
    for rx, rep in _RX_SECRETS:
        texte = rx.sub(rep, texte)
    return texte


def charger_env(chemin: Path | None = None) -> None:
    """Complète ``os.environ`` avec les variables d'un fichier ``.env`` (``CLE=valeur``, ``#`` = commentaire) **sans écraser**
    celles déjà définies. Valeurs jamais journalisées."""
    p = chemin or (RACINE_PROJET / ".env")
    if not p.exists():
        return
    for ligne in p.read_text(encoding="utf-8").splitlines():
        ligne = ligne.strip()
        if not ligne or ligne.startswith("#") or "=" not in ligne:
            continue
        cle, _, val = ligne.partition("=")
        cle = cle.strip()
        if cle and cle not in os.environ:
            os.environ[cle] = val.strip().strip('"').strip("'")


def identifiants() -> tuple[str, str]:
    """Identifiants lus à l'instant de l'appel (environnement puis ``.env``). Ne jamais les conserver."""
    if VAR_LOGIN not in os.environ or VAR_MDP not in os.environ:
        charger_env()
    login, mdp = os.environ.get(VAR_LOGIN, "").strip(), os.environ.get(VAR_MDP, "").strip()
    if not login or not mdp:
        raise ErreurAuthentification(f"identifiants AWS absents : définir {VAR_LOGIN} et {VAR_MDP} (environnement ou .env, jamais dans le code)")
    return login, mdp


class AuthKeycloak:
    """Fournit un jeton d'accès valide (``jeton()``), en le renouvelant de façon transparente."""

    def __init__(self, plateforme: PlateformeAws | None = None, session: requests.Session | None = None, timeout: float = 60.0,
                 identifiants_fn: Callable[[], tuple[str, str]] | None = None):
        self.pf = plateforme or PLATEFORME_AWS
        self._identifiants = identifiants_fn or identifiants      # défaut : environnement / .env (comportement historique)
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", UA)
        self.timeout = timeout
        self._acces: Optional[str] = None
        self._refresh: Optional[str] = None
        self._expire_acces = 0.0
        self._expire_refresh = 0.0
        self.nb_connexions = 0
        self.nb_refresh = 0
        self.nb_requetes = 0

    def __repr__(self) -> str:  # jamais de jeton
        return f"<AuthKeycloak realm={self.pf.realm} client={self.pf.client_id} connecte={self.connecte}>"

    @property
    def connecte(self) -> bool:
        return bool(self._acces) and time.monotonic() < self._expire_acces

    # ---- appels au point token --------------------------------------------------------------------
    def _token(self, donnees: dict, note: str) -> dict:
        self.nb_requetes += 1
        try:
            rep = self.session.post(self.pf.url_token(), data=donnees, timeout=self.timeout)
        except requests.RequestException as exc:
            raise ErreurAuthentification(f"{note} : erreur réseau vers le point token ({exc.__class__.__name__})") from None
        finally:
            donnees = None  # type: ignore[assignment]
        if rep.status_code != 200:
            detail = ""
            try:
                j = rep.json()
                detail = f" — {j.get('error')}: {j.get('error_description')}"
            except ValueError:
                pass
            raise ErreurAuthentification(f"{note} refusée par Keycloak (HTTP {rep.status_code}){masquer(detail)}")
        try:
            j = rep.json()
        except ValueError:
            raise ErreurAuthentification(f"{note} : réponse non JSON du point token") from None
        if not j.get("access_token"):
            raise ErreurAuthentification(f"{note} : pas d'access_token dans la réponse")
        return j

    def _garder(self, j: dict) -> None:
        now = time.monotonic()
        self._acces = j["access_token"]
        self._refresh = j.get("refresh_token") or self._refresh
        self._expire_acces = now + int(j.get("expires_in", 300)) - self.pf.marge_jeton_s
        if j.get("refresh_token"):
            self._expire_refresh = now + int(j.get("refresh_expires_in", 1800)) - self.pf.marge_jeton_s
        j.clear()

    def connecter(self) -> None:
        """Connexion par mot de passe (grant ``password``). Les identifiants ne survivent pas à l'appel."""
        login, mdp = self._identifiants()
        try:
            j = self._token({"grant_type": "password", "client_id": self.pf.client_id, "username": login, "password": mdp,
                             "scope": "openid"}, "connexion")
        finally:
            login = mdp = None  # type: ignore[assignment]
        self._garder(j)
        self.nb_connexions += 1
        log.info("AWS : connexion Keycloak réussie (jeton d'accès en mémoire, ~%d s)", int(self._expire_acces - time.monotonic()))

    def rafraichir(self) -> None:
        if not self._refresh or time.monotonic() >= self._expire_refresh:
            raise ErreurAuthentification("refresh_token absent ou expiré")
        j = self._token({"grant_type": "refresh_token", "client_id": self.pf.client_id, "refresh_token": self._refresh}, "rafraîchissement")
        self._garder(j)
        self.nb_refresh += 1
        log.debug("AWS : jeton d'accès rafraîchi")

    def jeton(self, forcer: bool = False) -> str:
        """Jeton d'accès valide : réutilisé tant qu'il n'expire pas, sinon rafraîchi, sinon reconnexion."""
        if not forcer and self.connecte:
            return self._acces  # type: ignore[return-value]
        if self._refresh and time.monotonic() < self._expire_refresh:
            try:
                self.rafraichir()
                return self._acces  # type: ignore[return-value]
            except ErreurAuthentification as exc:
                log.warning("AWS : rafraîchissement impossible (%s) — reconnexion", masquer(str(exc)))
        self.connecter()
        return self._acces  # type: ignore[return-value]

    def oublier(self) -> None:
        """Efface les jetons de la mémoire (fin de scan)."""
        self._acces = self._refresh = None
        self._expire_acces = self._expire_refresh = 0.0
