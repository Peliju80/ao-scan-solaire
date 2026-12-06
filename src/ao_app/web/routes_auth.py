"""Connexion / déconnexion (session signée, CSRF, message d'échec neutre). Source d'authentification : base centrale
(``central.sqlite`` — utilisateurs rattachés à une entreprise) ; ``entreprise_id`` et ``role`` en session viennent de la base."""
from __future__ import annotations

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from .app import contexte, jeton_csrf, verifier_csrf

router = APIRouter()


def _suivant_sur(suivant: str | None) -> str:
    return suivant if suivant and suivant.startswith("/") and not suivant.startswith("//") else "/"


@router.get("/connexion")
def page_connexion(request: Request, suivant: str | None = None):
    ctx = contexte(request)
    if request.session.get("utilisateur"):
        return RedirectResponse(url=_suivant_sur(suivant), status_code=303)
    return ctx.rendre(request, "connexion.html", suivant=_suivant_sur(suivant), aucun_utilisateur=ctx.central.nombre_utilisateurs() == 0)


@router.post("/connexion")
def connexion(request: Request, email: str = Form(""), mot_de_passe: str = Form(""), suivant: str = Form("/"), csrf: str = Form("")):
    ctx = contexte(request)
    erreur = None
    if not verifier_csrf(request, csrf):
        erreur = "Formulaire expiré, veuillez réessayer."
    elif ctx.central.bloque_jusqua(email):
        erreur = "Trop de tentatives : réessayez dans une minute."
    else:
        u = ctx.central.authentifier(email, mot_de_passe)          # {id, email, entreprise_id, role} — depuis la base uniquement
        if u:
            request.session.clear()
            request.session["utilisateur"] = u
            jeton_csrf(request)
            return RedirectResponse(url=_suivant_sur(suivant), status_code=303)
        erreur = "Identifiants invalides."
    return ctx.rendre(request, "connexion.html", erreur=erreur, email=email, suivant=_suivant_sur(suivant), aucun_utilisateur=ctx.central.nombre_utilisateurs() == 0)


@router.post("/deconnexion")
def deconnexion(request: Request, csrf: str = Form("")):
    if verifier_csrf(request, csrf):
        request.session.clear()
    return RedirectResponse(url="/connexion", status_code=303)
