"""Mon compte → Mes plateformes : comptes AWS Solutions / e-marchespublics de l'entreprise de la session, dans le coffre chiffré.

Règles :
- ``entreprise_id`` et ``role`` viennent **toujours** de la session revalidée en base (middleware), jamais d'un champ du navigateur ;
- lecture (état Configuré / Non configuré + login masqué) : tous les rôles ; écriture / suppression : ``admin_site`` et ``gerant`` ;
- le mot de passe n'est **jamais** renvoyé au navigateur (ni ``value=``, ni message) ; le login n'est affiché que masqué ;
- champs ``Form("")`` sans contrainte de validation → aucune réponse 422 de FastAPI ne peut réafficher une saisie ;
- coffre indisponible (``AO_CREDENTIALS_KEY`` absente / invalide, ``cryptography`` manquant) : page en lecture seule + message
  d'administration, aucun enregistrement en clair, aucun repli ;
- suppression en deux temps (page de confirmation) : ne retire que la ligne chiffrée (entreprise de la session, plateforme) — aucun
  effet sur le compte réel de la plateforme, aucune connexion réseau ;
- « Tester la connexion » (20/09/2026) : authentification seule (jeton Keycloak AWS / session EMP), avec les identifiants du coffre de
  l'entreprise de la session, 1 test par minute et par plateforme, jamais pendant une campagne active ; résultat = libellé fixe
  (``services/test_connexion.py``), date + mot-code enregistrés dans ``comptes_plateformes`` (colonnes existantes), aucun secret.
"""
from __future__ import annotations

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from ..services.coffre import Coffre, CompteInexistant, ErreurCoffre, etats_comptes, retirer_compte
from ..services.deploiement import campagne_active
from ..services.entreprises import ROLES_GESTION_COMPTES
from ..services.test_connexion import LIBELLES_COURTS
from .app import contexte, verifier_csrf

router = APIRouter(prefix="/compte")

PLATEFORMES = [
    {"code": "aws", "nom": "AWS Solutions", "compte": "necessaire",
     "note": "Compte nécessaire : le jeton de l'API de recherche est obtenu avec ces identifiants (lecture seule, jamais RC / DCE / dépôt)."},
    {"code": "emp", "nom": "e-marchespublics", "compte": "facultatif",
     "note": "Compte facultatif : sans lui, recherche publique seule ; avec lui, « Mes alertes reçues » (Gratuit) et pages d'avis connectées, en lecture seule stricte."},
    {"code": "ain", "nom": "Marchés publics de l'Ain", "compte": "aucun", "note": "Aucun compte nécessaire (accès public, lecture seule)."},
    {"code": "place", "nom": "PLACE", "compte": "aucun", "note": "Aucun compte nécessaire (recherche publique temporaire, lecture seule)."},
    {"code": "achatpublic", "nom": "Achatpublic", "compte": "aucun", "note": "Aucun compte nécessaire (recherche publique, lecture seule)."},
]


def _session(request: Request) -> dict:
    return request.session.get("utilisateur") or {}


def _peut_gerer(u: dict) -> bool:
    return u.get("role") in ROLES_GESTION_COMPTES


def _coffre(ctx):
    """Coffre ou ``(None, message d'administration)`` — jamais de clé ni de secret dans le message."""
    try:
        return Coffre.depuis_config(ctx.config), None
    except ErreurCoffre as exc:
        return None, f"Coffre indisponible : {exc}"


def _plateforme(code: str) -> dict | None:
    return next((p for p in PLATEFORMES if p["code"] == code and p["compte"] != "aucun"), None)


def _retour(message: tuple[str, str], request: Request, url: str = "/compte/plateformes") -> RedirectResponse:
    request.session["message"] = message
    return RedirectResponse(url=url, status_code=303)


@router.get("")
def mon_compte(request: Request):
    return RedirectResponse(url="/compte/plateformes", status_code=303)


@router.get("/plateformes")
def mes_plateformes(request: Request):
    ctx = contexte(request)
    u = _session(request)
    _, indisponible = _coffre(ctx)
    etats = etats_comptes(ctx.config.central, u["entreprise_id"])          # sans clé, sans déchiffrement, entreprise de la session
    for e in etats.values():
        e["dernier_test_libelle"] = LIBELLES_COURTS.get(e.get("dernier_test_resultat") or "", e.get("dernier_test_resultat"))
    lignes = [{**p, "etat": etats.get(p["code"])} for p in PLATEFORMES]
    return ctx.rendre(request, "compte_plateformes.html", plateformes=lignes, peut_gerer=_peut_gerer(u), coffre_indisponible=indisponible)


@router.get("/plateformes/{code}")
def formulaire_plateforme(request: Request, code: str):
    ctx = contexte(request)
    u = _session(request)
    p = _plateforme(code)
    if p is None:
        return ctx.rendre(request, "introuvable.html", cle=f"plateforme {code}")
    if not _peut_gerer(u):
        return _retour(("erreur", "Votre rôle ne permet pas de modifier les comptes de plateformes (lecture seule)."), request)
    _, indisponible = _coffre(ctx)
    etat = etats_comptes(ctx.config.central, u["entreprise_id"])[code]
    return ctx.rendre(request, "compte_plateforme_form.html", p=p, etat=etat, coffre_indisponible=indisponible)


@router.post("/plateformes/{code}")
def enregistrer_plateforme(request: Request, code: str, login: str = Form(""), mot_de_passe: str = Form(""), csrf: str = Form("")):
    ctx = contexte(request)
    u = _session(request)
    p = _plateforme(code)
    try:
        if p is None:
            return ctx.rendre(request, "introuvable.html", cle=f"plateforme {code}")
        if not verifier_csrf(request, csrf):
            return _retour(("erreur", "Formulaire expiré, veuillez réessayer."), request, f"/compte/plateformes/{code}")
        if not _peut_gerer(u):
            return _retour(("erreur", "Votre rôle ne permet pas de modifier les comptes de plateformes."), request)
        coffre, indisponible = _coffre(ctx)
        if coffre is None:
            return _retour(("erreur", indisponible + " — aucun identifiant n'a été enregistré."), request)
        login = login.strip()
        etat = coffre.etat(u["entreprise_id"], code)
        try:
            if etat["configure"]:
                if not coffre.modifier(u["entreprise_id"], code, login or None, mot_de_passe or None, utilisateur_id=u["id"]):
                    return _retour(("attention", f"{p['nom']} : aucune modification (champs vides = valeurs conservées)."), request)
                return _retour(("ok", f"{p['nom']} : compte mis à jour."), request)
            if not login or not mot_de_passe:
                return _retour(("erreur", f"{p['nom']} : identifiant et mot de passe sont requis pour un nouveau compte."), request,
                               f"/compte/plateformes/{code}")
            coffre.definir(u["entreprise_id"], code, login, mot_de_passe, utilisateur_id=u["id"])
            return _retour(("ok", f"{p['nom']} : compte enregistré (chiffré)."), request)
        except CompteInexistant:
            return _retour(("erreur", f"{p['nom']} : compte introuvable, réessayez."), request)
        except ErreurCoffre as exc:
            return _retour(("erreur", f"{p['nom']} : {exc}"), request)
        except ValueError:
            return _retour(("erreur", f"{p['nom']} : saisie refusée."), request, f"/compte/plateformes/{code}")
    finally:
        login = mot_de_passe = None  # type: ignore[assignment]


@router.post("/plateformes/{code}/supprimer")
def supprimer_plateforme(request: Request, code: str, csrf: str = Form(""), confirmer: str = Form("")):
    """Deux temps : 1) page de confirmation ; 2) ``confirmer=1`` → suppression de la ligne chiffrée (entreprise de la session) seulement."""
    ctx = contexte(request)
    u = _session(request)
    p = _plateforme(code)
    if p is None:
        return ctx.rendre(request, "introuvable.html", cle=f"plateforme {code}")
    if not verifier_csrf(request, csrf):
        return _retour(("erreur", "Formulaire expiré, veuillez réessayer."), request)
    if not _peut_gerer(u):
        return _retour(("erreur", "Votre rôle ne permet pas de supprimer les comptes de plateformes."), request)
    etat = etats_comptes(ctx.config.central, u["entreprise_id"])[code]
    if not etat["configure"]:
        return _retour(("attention", f"{p['nom']} : aucun compte enregistré."), request)
    if confirmer != "1":
        return ctx.rendre(request, "compte_plateforme_supprimer.html", p=p, etat=etat)
    retirer_compte(ctx.config.central, u["entreprise_id"], code)      # sans clé : seule la ligne chiffrée de cette entreprise est retirée
    return _retour(("ok", f"{p['nom']} : identifiants retirés de l'application (le compte sur la plateforme n'est pas touché)."), request)


@router.post("/plateformes/{code}/tester")
def tester_plateforme(request: Request, code: str, csrf: str = Form("")):
    """Test d'authentification seul, avec le compte du coffre de l'entreprise de la session (jamais un champ du navigateur)."""
    ctx = contexte(request)
    u = _session(request)
    p = _plateforme(code)
    if p is None:
        return ctx.rendre(request, "introuvable.html", cle=f"plateforme {code}")
    if not verifier_csrf(request, csrf):
        return _retour(("erreur", "Formulaire expiré, veuillez réessayer."), request)
    if not _peut_gerer(u):
        return _retour(("erreur", "Votre rôle ne permet pas de tester les comptes de plateformes."), request)
    if campagne_active(ctx.config):
        return _retour(("attention", f"{p['nom']} : test impossible pendant une campagne (en cours ou demandée) — réessayez ensuite."), request)
    coffre, indisponible = _coffre(ctx)
    if coffre is None:
        return _retour(("erreur", indisponible), request)
    r = ctx.testeur.tester(coffre, int(u["entreprise_id"]), code)
    genre = "ok" if r["resultat"] == "ok" else ("attention" if r["resultat"] is None else "erreur")
    return _retour((genre, f"{p['nom']} : {r['message']}"), request)

