"""Configuration de l'application (variables ``AO_APP_*``).

Lues dans l'environnement, puis dans le fichier ``.env`` à la racine du projet (jamais versionné). Seules les variables
``AO_APP_*`` — et, depuis la phase 2 (19/09/2026), ``AO_CREDENTIALS_KEY`` (clé du coffre, champ ``cle_coffre`` exclu de ``repr``,
jamais journalisée) — sont lues ici : les identifiants des plateformes (``AWS_SOLUTIONS_*`` …) restent du ressort exclusif des
connecteurs et ne transitent jamais par cette configuration. L'absence de ``AO_CREDENTIALS_KEY`` n'empêche pas le démarrage :
le coffre n'est pas utilisé par le fonctionnement courant.
"""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

RACINE_PROJET = Path(__file__).resolve().parents[2]
PREFIXE = "AO_APP_"
VAR_CLE_COFFRE = "AO_CREDENTIALS_KEY"


def lire_env_fichier(chemin: Path, prefixe: str = PREFIXE) -> dict[str, str]:
    """Lit les lignes ``CLE=valeur`` d'un fichier ``.env`` (commentaires ``#`` ignorés), limitées à ``prefixe``."""
    valeurs: dict[str, str] = {}
    if not chemin.is_file():
        return valeurs
    for ligne in chemin.read_text(encoding="utf-8").splitlines():
        ligne = ligne.strip()
        if not ligne or ligne.startswith("#") or "=" not in ligne:
            continue
        cle, val = ligne.split("=", 1)
        cle, val = cle.strip(), val.strip().strip('"').strip("'")
        if cle.startswith(prefixe) and val:
            valeurs[cle] = val
    return valeurs


@dataclass
class Config:
    racine: Path = RACINE_PROJET
    db: Path = RACINE_PROJET / "donnees" / "ao.sqlite"
    central: Path = RACINE_PROJET / "donnees" / "central.sqlite"     # base centrale (entreprises, utilisateurs, coffre) — phase 2, non branchée
    cle_coffre: str = field(default="", repr=False)                  # AO_CREDENTIALS_KEY ; vide = coffre inutilisable, application fonctionnelle
    sorties: Path = RACINE_PROJET / "sorties"
    profils: Path = RACINE_PROJET / "profils" / "metiers"
    hote: str = "127.0.0.1"
    port: int = 8000
    secret: str = ""                       # signature des sessions ; généré (éphémère) si absent
    secret_ephemere: bool = False
    cookie_secure: bool = False            # True derrière HTTPS (VPS)
    duree_session_s: int = 12 * 3600
    ordre_plateformes: list[str] = field(default_factory=lambda: ["ain", "aws", "place", "emp", "achatpublic"])
    env_fallback_entreprise: str = ""      # AO_APP_ENV_FALLBACK_ENTREPRISE : id de la SEULE entreprise autorisée au fallback .env (vide = aucun) ;
                                           # chaîne brute, validée par services/contexte_entreprise.py
    lanceur: str = "thread"                # AO_APP_LANCEUR : "thread" (local : campagne dans un thread du serveur) | "cron" (o2switch :
                                           # POST /campagnes = campagne « demandee », exécutée par `appli.py lanceur` lancé par cron)
    logs: Path = RACINE_PROJET / "logs"    # AO_APP_LOGS : journal du lanceur (ignoré par Git)

    @classmethod
    def charger(cls, env: dict[str, str] | None = None, racine: Path | None = None) -> "Config":
        racine = racine or RACINE_PROJET
        v = dict(lire_env_fichier(racine / ".env"))
        v.update(lire_env_fichier(racine / ".env", VAR_CLE_COFFRE))
        source = env if env is not None else os.environ
        v.update({k: val for k, val in source.items() if (k.startswith(PREFIXE) or k == VAR_CLE_COFFRE) and val})
        cfg = cls(racine=racine)

        def chemin(cle: str, defaut: Path) -> Path:
            p = Path(v[cle]) if cle in v else defaut
            return p if p.is_absolute() else (racine / p)

        cfg.db = chemin("AO_APP_DB", racine / "donnees" / "ao.sqlite")
        cfg.central = chemin("AO_APP_CENTRAL", racine / "donnees" / "central.sqlite")
        cfg.cle_coffre = v.get(VAR_CLE_COFFRE, "")
        cfg.sorties = chemin("AO_APP_SORTIES", racine / "sorties")
        cfg.profils = chemin("AO_APP_PROFILS", racine / "profils" / "metiers")
        cfg.hote = v.get("AO_APP_HOST", cfg.hote)
        cfg.port = int(v.get("AO_APP_PORT", cfg.port))
        cfg.cookie_secure = v.get("AO_APP_COOKIE_SECURE", "0") in ("1", "true", "True", "oui")
        cfg.duree_session_s = int(v.get("AO_APP_SESSION_S", cfg.duree_session_s))
        cfg.env_fallback_entreprise = v.get("AO_APP_ENV_FALLBACK_ENTREPRISE", "").strip()
        lanceur = v.get("AO_APP_LANCEUR", "thread").strip().lower() or "thread"
        if lanceur not in ("thread", "cron"):
            raise ValueError("AO_APP_LANCEUR doit valoir 'thread' (défaut) ou 'cron'")
        cfg.lanceur = lanceur
        cfg.logs = chemin("AO_APP_LOGS", racine / "logs")
        if v.get("AO_APP_ORDRE_PLATEFORMES"):
            cfg.ordre_plateformes = [p.strip() for p in v["AO_APP_ORDRE_PLATEFORMES"].split(",") if p.strip()]
        cfg.secret = v.get("AO_APP_SECRET", "")
        if not cfg.secret:
            cfg.secret, cfg.secret_ephemere = secrets.token_urlsafe(48), True
        return cfg
