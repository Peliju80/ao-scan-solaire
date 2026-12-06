"""Application FastAPI : pages Jinja2 + petites routes JSON (progression), sessions signées, routes protégées.

Création par :func:`creer_app` (injection de la configuration et de l'orchestrateur → tests hors ligne avec connecteurs
simulés). Un seul processus / un seul worker : le thread de campagne vit dans ce processus.
"""
from __future__ import annotations

import json
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import Undefined
from markupsafe import Markup, escape
from starlette.middleware.sessions import SessionMiddleware

from .. import __version__
from ..config import Config
from ..services import profils as svc_profils
from ..services.catalogue import Catalogue
from ..services.diagnostic import Diagnostic
from ..services.entreprises import Central
from ..services.espaces import EspaceEntreprise, espace_historique, espace_pour_entreprise
from ..services.test_connexion import TesteurConnexion
from ..services.orchestrateur import Orchestrateur
from ..services.normalisation import libelle_plateforme
from ..services.signal_metier import decouper

log = logging.getLogger(__name__)
DOSSIER = Path(__file__).resolve().parent
CHEMINS_PUBLICS = ("/connexion", "/static", "/sante", "/favicon.ico")


# ---- filtres Jinja -------------------------------------------------------------------------------------------------
def _absent(v) -> bool:
    return v is None or v == "" or isinstance(v, Undefined)


def _dt(v: Optional[str], fmt: str) -> str:
    if _absent(v):
        return "—"
    try:
        return datetime.fromisoformat(str(v)).strftime(fmt)
    except ValueError:
        return str(v)


def filtre_date(v):
    return _dt(v, "%d/%m/%Y")


def filtre_datetime(v):
    return _dt(v, "%d/%m/%Y %H:%M")


def filtre_duree(secondes) -> str:
    if _absent(secondes):
        return "—"
    s = int(float(secondes))
    return f"{s // 60} min {s % 60:02d} s" if s >= 60 else f"{s} s"


def filtre_nombre(v) -> str:
    return "—" if _absent(v) else str(v)


def filtre_jours(v) -> str:
    if _absent(v):
        return ""
    if v < 0:
        return "dépassée"
    return "aujourd'hui" if v == 0 else f"{v} j"


def filtre_json(v) -> str:
    return json.dumps(v, ensure_ascii=False, indent=1, default=str)


def filtre_surligner(texte, formes=None):
    """Met en évidence les termes métier **réellement présents** dans un texte de plateforme (22/09/2026).

    Sécurité : chaque fragment est échappé séparément (``escape``) puis assemblé ; aucun HTML fourni par une plateforme n'est
    rendu tel quel, seule la balise ``<mark>`` est ajoutée par nous. Sans terme à surligner, le texte échappé est renvoyé tel quel."""
    texte = "" if _absent(texte) else str(texte)
    morceaux = decouper(texte, list(formes or []))
    if not morceaux:
        return Markup("")
    return Markup("").join(
        Markup('<mark class="signal">%s</mark>') % m if marque else escape(m) for m, marque in morceaux)


class Contexte:
    """Objets partagés par les routes (un par application)."""

    def __init__(self, config: Config, orchestrateur: Orchestrateur):
        self.config = config
        self.orchestrateur = orchestrateur
        self.catalogue = Catalogue(config)               # espace HISTORIQUE (Config.db) — les routes utilisent catalogue_pour(request)
        self.diagnostic = Diagnostic(config)
        self.central = Central(config.central)          # authentification : base centrale (entreprises, utilisateurs, rôles)
        self.testeur = TesteurConnexion()                # « Tester la connexion » (Mes plateformes) : 1 test / min / plateforme / entreprise
        self.templates = Jinja2Templates(directory=str(DOSSIER / "templates"))
        env = self.templates.env
        env.filters.update({"date": filtre_date, "datetime": filtre_datetime, "duree": filtre_duree, "nombre": filtre_nombre,
                            "jours": filtre_jours, "json": filtre_json, "plateforme": libelle_plateforme,
                            "surligner": filtre_surligner})
        env.globals.update({"version_app": __version__})

    def espace(self, request: Request) -> EspaceEntreprise:
        """Espace de données de l'ENTREPRISE de la session (revalidée en base par le middleware) : base métier (``entreprises.base_metier``,
        NULL = ``Config.db`` historique), sorties, code de profil. Jamais déduit d'un champ du navigateur. Sans session (page de connexion) :
        espace historique."""
        u = request.session.get("utilisateur") or {}
        entreprise = self.central.entreprise(int(u["entreprise_id"])) if u.get("entreprise_id") is not None else None
        return espace_pour_entreprise(self.config, entreprise) if entreprise else espace_historique(self.config)

    def catalogue_pour(self, request: Request) -> Catalogue:
        return Catalogue(self.config, db=self.espace(request).db)

    def diagnostic_pour(self, request: Request) -> Diagnostic:
        return Diagnostic(self.config, db=self.espace(request).db)

    def profil_entreprise(self, request: Request) -> svc_profils.FicheProfil | None:
        """Profil métier de l'ENTREPRISE de la session (revalidée en base par le middleware) : ``entreprises.profil_code`` → profil, NULL →
        comportement historique (premier profil du dossier). Seule source de vérité des pages et des campagnes Web — jamais un champ du
        navigateur. ``profil_code`` désignant un fichier absent → :class:`ao_app.services.profils.ProfilIntrouvable` (à corriger en base)."""
        return svc_profils.pour_entreprise(self.config, self.espace(request).profil_code)

    def zone_hors_69(self, request: Request) -> list[str]:
        """Filtre d'affichage « AURA hors 69 » calculé sur le seul profil de l'entreprise de la session."""
        return svc_profils.zone_hors_69(self.profil_entreprise(request))

    def rendre(self, request: Request, nom: str, **ctx):
        ctx.setdefault("utilisateur", request.session.get("utilisateur"))
        ctx.setdefault("csrf", jeton_csrf(request))
        if "campagne_en_cours" not in ctx:
            # campagne de l'entreprise de la session (lien /campagnes/<id> valable dans SA base) ; « ailleurs » = une autre entreprise
            # occupe les plateformes (règle globale : une seule campagne à la fois) → bouton désactivé, sans lien
            espace = self.espace(request)
            ctx["campagne_en_cours"] = self.orchestrateur.campagne_en_cours(espace.db)
            occupee = self.orchestrateur.occupee() if ctx["campagne_en_cours"] is None else None
            ctx["campagne_ailleurs"] = bool(occupee)
        ctx.setdefault("campagne_ailleurs", False)
        ctx.setdefault("secret_ephemere", self.config.secret_ephemere)
        message = request.session.pop("message", None)
        ctx.setdefault("message", message)
        return self.templates.TemplateResponse(request, nom, ctx)


def jeton_csrf(request: Request) -> str:
    if "csrf" not in request.session:
        request.session["csrf"] = secrets.token_urlsafe(32)
    return request.session["csrf"]


def verifier_csrf(request: Request, jeton: Optional[str]) -> bool:
    attendu = request.session.get("csrf")
    return bool(attendu and jeton and secrets.compare_digest(attendu, jeton))


def creer_app(config: Config | None = None, orchestrateur: Orchestrateur | None = None) -> FastAPI:
    config = config or Config.charger()
    orchestrateur = orchestrateur or Orchestrateur(config)
    ctx = Contexte(config, orchestrateur)

    def demarrage() -> None:
        """Tâches de démarrage du processus Web (rôle ``web`` : en mode cron, ne juge jamais les campagnes du lanceur). Appelée par le
        lifespan ASGI (uvicorn) **et** explicitement par ``passenger_wsgi.py`` (l'adaptateur WSGI n'exécute pas le lifespan)."""
        interrompues = orchestrateur.reprendre_interrompues(role="web")
        if interrompues:
            log.warning("campagnes marquées interrompues au démarrage : %s", interrompues)
        if config.secret_ephemere:
            log.warning("AO_APP_SECRET absent : secret de session éphémère (les sessions expireront au redémarrage) — à définir dans .env")
        if ctx.central.nombre_utilisateurs() == 0:
            log.warning("aucun utilisateur dans la base centrale : migration du compte initial (python scripts/appli.py central migrer "
                        "--entreprise <nom> --executer) ou création (python scripts/appli.py utilisateur creer <email> --entreprise <id>)")
        if config.lanceur == "cron":
            log.info("AO_APP_LANCEUR=cron : les campagnes sont exécutées par `python scripts/appli.py lanceur` (cron), jamais par ce processus")

    ctx.demarrage = demarrage

    @asynccontextmanager
    async def cycle_de_vie(app: FastAPI):
        demarrage()
        yield

    app = FastAPI(title="AO-SCAN", version=__version__, docs_url=None, redoc_url=None, openapi_url=None, lifespan=cycle_de_vie)
    app.state.ctx = ctx
    app.mount("/static", StaticFiles(directory=str(DOSSIER / "static")), name="static")

    @app.middleware("http")
    async def proteger(request: Request, call_next):
        chemin = request.url.path
        if not any(chemin == p or chemin.startswith(p + "/") for p in CHEMINS_PUBLICS):
            u = request.session.get("utilisateur")
            # revalidation EN BASE à chaque requête (jamais confiance au cookie seul) : utilisateur existant et actif, entreprise
            # existante et active, appartenance inchangée → sinon la session est invalidée immédiatement
            if u:
                u = ctx.central.session_valide(u.get("id"), u.get("entreprise_id"))
                if u:
                    request.session["utilisateur"] = u          # valeurs à jour (rôle, e-mail) depuis la base
                else:
                    request.session.clear()
            if not u:
                if chemin.startswith("/api/"):
                    return JSONResponse({"erreur": "authentification requise"}, status_code=401)
                return RedirectResponse(url=f"/connexion?suivant={chemin}", status_code=303)
        reponse = await call_next(request)
        reponse.headers.setdefault("X-Frame-Options", "DENY")
        reponse.headers.setdefault("X-Content-Type-Options", "nosniff")
        reponse.headers.setdefault("Referrer-Policy", "same-origin")
        reponse.headers.setdefault("Cache-Control", "no-store")
        return reponse

    # ajouté après le middleware de protection → plus externe : la session est disponible dans ``proteger``
    app.add_middleware(SessionMiddleware, secret_key=config.secret, session_cookie="ao_session", max_age=config.duree_session_s,
                       same_site="lax", https_only=config.cookie_secure)

    @app.get("/sante")
    def sante():
        return JSONResponse({"ok": True, "version": __version__})

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        """Les navigateurs demandent aussi /favicon.ico à la racine (indépendamment des balises <link>)."""
        return FileResponse(DOSSIER / "static" / "logo" / "favicon.ico", media_type="image/x-icon")

    @app.exception_handler(RequestValidationError)
    async def validation_neutre(request: Request, exc: RequestValidationError):
        """Jamais la réponse 422 par défaut (elle renvoie ``input`` = les valeurs soumises) : message neutre, sans écho de la saisie."""
        if request.url.path.startswith("/api/"):
            return JSONResponse({"erreur": "requête invalide"}, status_code=400)
        return PlainTextResponse("Requête invalide.", status_code=400)

    from . import routes_auth, routes_compte, routes_pages, routes_api   # noqa: E402  (enregistrement des routes)
    app.include_router(routes_auth.router)
    app.include_router(routes_pages.router)
    app.include_router(routes_api.router)
    app.include_router(routes_compte.router)
    return app


def contexte(request: Request) -> Contexte:
    return request.app.state.ctx
