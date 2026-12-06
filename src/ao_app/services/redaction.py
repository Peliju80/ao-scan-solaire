"""Nettoyage central des diagnostics : aucun secret dans un rapport, un journal ou un écran.

Deux mécanismes complémentaires :
1. **motifs** — jetons Bearer/JWT, ``access_token``/``refresh_token``/``password``… (motifs du connecteur AWS réutilisés),
   cookies de session (``PHPSESSID``, ``SERVERID``, ``laravel_session``, ``XSRF-TOKEN``…), en-têtes ``Authorization`` /
   ``Cookie`` / ``Set-Cookie``, clés d'API ;
2. **valeurs** — toute occurrence littérale d'une valeur sensible connue de l'environnement ou du ``.env`` (variables
   ``*_PASSWORD``, ``*_LOGIN``, ``*_EMAIL``, ``*_SECRET``, ``*_TOKEN``, ``*_KEY``, ``*_CLE*``) est remplacée par ``***``.
   Les valeurs sont lues au moment du nettoyage et ne sont jamais renvoyées ni journalisées.
3. **valeurs injectées** (19/09/2026, préparation multi-entreprise) — les identifiants fournis à une campagne par un
   :class:`~ao_app.services.connecteurs.ContexteConnexion` (et non par ``.env``) sont enregistrés **le temps de leur usage**
   (:func:`enregistrer_valeurs` / :func:`oublier_valeurs`) pour être masqués comme les valeurs d'environnement. Le registre
   vit en mémoire du processus, n'est jamais lu ailleurs que par :func:`nettoyer`, et est vidé à la fin de chaque plateforme.
"""
from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from typing import Any, Iterable

from ao_collecte.aws.auth import masquer as _masquer_aws

RACINE_PROJET = Path(__file__).resolve().parents[3]
MASQUE = "***"

_RX_MOTIFS = [
    (re.compile(r"(?i)\b(authorization|cookie|set-cookie|x-api-key|x-auth-token)\s*[:=]\s*[^\r\n;]+"), r"\1: " + MASQUE),
    (re.compile(r"(?i)\b(PHPSESSID|SERVERID|laravel_session|XSRF-TOKEN|JSESSIONID|csrftoken|_csrf|remember_web[^=]*|KEYCLOAK_[A-Z_]+|AUTH_SESSION_ID)=[^;&\s\"']+"), r"\1=" + MASQUE),
    (re.compile(r"(?i)\b(api[_-]?key|apikey|client_secret|secret|token|jeton|mot_de_passe|motdepasse|mdp|passwd|pwd)([=:\"']+\s*\"?)[^&\"'\s,}]+"), r"\1\2" + MASQUE),
    (re.compile(r"\b(sk|rk|pk)-[A-Za-z0-9_-]{16,}"), MASQUE),
]
_SUFFIXES_SENSIBLES = ("_PASSWORD", "_LOGIN", "_EMAIL", "_SECRET", "_TOKEN", "_KEY", "_CLE", "_CLE_API", "_MDP")


def _valeurs_sensibles() -> list[str]:
    valeurs: set[str] = set()
    sources: dict[str, str] = dict(os.environ)
    env = RACINE_PROJET / ".env"
    if env.is_file():
        for ligne in env.read_text(encoding="utf-8", errors="replace").splitlines():
            ligne = ligne.strip()
            if ligne and not ligne.startswith("#") and "=" in ligne:
                k, v = ligne.split("=", 1)
                sources[k.strip()] = v.strip().strip('"').strip("'")
    for k, v in sources.items():
        ku = k.upper()
        if v and len(v) >= 4 and any(ku.endswith(s) or s.strip("_") in ku for s in _SUFFIXES_SENSIBLES):
            valeurs.add(v)
    return sorted(valeurs, key=len, reverse=True)      # les plus longues d'abord


_INJECTEES: set[str] = set()
_VERROU = threading.Lock()
LONGUEUR_MIN = 4          # même seuil que les valeurs d'environnement : une valeur plus courte rendrait le texte illisible


def enregistrer_valeurs(valeurs: Iterable[str]) -> None:
    """Ajoute des valeurs à masquer (identifiants injectés dans une campagne). Jamais journalisées, jamais renvoyées."""
    with _VERROU:
        _INJECTEES.update(v for v in valeurs if isinstance(v, str) and len(v) >= LONGUEUR_MIN)


def oublier_valeurs() -> None:
    """Vide le registre des valeurs injectées (fin de plateforme / de campagne)."""
    with _VERROU:
        _INJECTEES.clear()


def nombre_valeurs_injectees() -> int:
    with _VERROU:
        return len(_INJECTEES)


def nettoyer(texte: Any) -> str:
    """Texte nettoyé de tout secret (motifs + valeurs d'environnement + valeurs injectées). ``None`` → ``""``."""
    if texte is None:
        return ""
    t = str(texte)
    t = _masquer_aws(t)
    for rx, rep in _RX_MOTIFS:
        t = rx.sub(rep, t)
    with _VERROU:
        injectees = sorted(_INJECTEES, key=len, reverse=True)
    for v in injectees + _valeurs_sensibles():
        if v in t:
            t = t.replace(v, MASQUE)
    return t


_CLES_INTERDITES = {"authorization", "cookie", "set-cookie", "cookies", "headers", "access_token", "refresh_token", "id_token",
                    "session_state", "password", "mot_de_passe", "mdp", "username", "login", "secret", "api_key", "cle_api", "token", "jeton"}


def nettoyer_objet(obj: Any) -> Any:
    """Nettoyage récursif d'une structure JSON : clés interdites supprimées, chaînes nettoyées."""
    if isinstance(obj, dict):
        return {k: nettoyer_objet(v) for k, v in obj.items() if str(k).lower() not in _CLES_INTERDITES}
    if isinstance(obj, (list, tuple)):
        return [nettoyer_objet(v) for v in obj]
    if isinstance(obj, str):
        return nettoyer(obj)
    return obj
