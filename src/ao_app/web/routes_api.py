"""Routes JSON minimales : polling de la progression d'une campagne ; décisions manuelles (N/A, À répondre, Déposé, Téléchargé) et
notes sans rechargement (21/09/2026). Aucune de ces actions ne touche une plateforme : états de suivi internes à AO-SCAN."""
from __future__ import annotations

from urllib.parse import parse_qs

from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse

from ..services.catalogue import COULEURS_NOTE, DECISIONS, LIBELLES_DECISIONS, STATUT_TELECHARGE, Filtres
from .app import contexte, verifier_csrf

router = APIRouter(prefix="/api")
MARQUES = DECISIONS + (STATUT_TELECHARGE,)
ACTIONS = ("definir", "retirer")


@router.post("/ao/{cle:path}/marque")
def marquer_ao(request: Request, cle: str, statut: str = Form(""), action: str = Form(""), filtres: str = Form(""), csrf: str = Form("")):
    """Décision manuelle sur un AO depuis le tableau (fetch) : ``statut`` = na | a_repondre | depose | telecharge, ``action`` = definir |
    retirer, ``filtres`` = query string de la page courante (pour dire si la ligne reste visible). na / a_repondre / depose sont exclusifs
    (définir l'un remplace l'autre) ; telecharge est indépendant. Réponse : état complet de l'AO, ``dans_vue``, compteurs des onglets.
    Messages neutres, jamais de détail technique. ``entreprise_id`` / ``utilisateur_id`` = session seulement."""
    ctx = contexte(request)
    u = request.session.get("utilisateur") or {}
    if not verifier_csrf(request, csrf):
        return JSONResponse({"ok": False, "erreur": "Formulaire expiré : rechargez la page."}, status_code=403)
    if statut not in MARQUES or action not in ACTIONS:
        return JSONResponse({"ok": False, "erreur": "Action inconnue."}, status_code=400)
    cat = ctx.catalogue_pour(request)                       # base métier de l'entreprise de la session
    if statut == STATUT_TELECHARGE:
        ok = cat.definir_telecharge(cle, utilisateur_id=u.get("id"), entreprise_id=u.get("entreprise_id")) if action == "definir" else cat.retirer_telecharge(cle)
    else:
        ok = cat.definir_decision(cle, statut, utilisateur_id=u.get("id"), entreprise_id=u.get("entreprise_id")) if action == "definir" \
            else cat.retirer_decision(cle, statut)
    q = {k: v[0] for k, v in parse_qs(filtres.lstrip("?"), keep_blank_values=True).items()}
    etat = cat.marques(cle, Filtres.depuis_requete(q), zone_hors_69=ctx.zone_hors_69(request))
    if etat is None:
        return JSONResponse({"ok": False, "erreur": "Appel d'offres inconnu."}, status_code=404)
    if not ok and action == "definir":
        return JSONResponse({"ok": False, "erreur": "Appel d'offres inconnu."}, status_code=404)
    lib = LIBELLES_DECISIONS.get(statut, "Téléchargé")
    libelle = f"AO marqué {lib}." if action == "definir" else f"Statut {lib} retiré."
    return JSONResponse({"ok": True, "message": libelle if ok else "Aucun changement.", **etat})


@router.post("/ao/{cle:path}/note")
def noter_ao(request: Request, cle: str, texte: str = Form(""), couleur: str = Form(""), action: str = Form("enregistrer"), csrf: str = Form("")):
    """Commentaire / note + couleur d'un AO (fetch depuis la fiche). ``action`` = enregistrer | supprimer. La note est renvoyée telle
    que stockée (texte brut : c'est le client qui l'insère en texte, jamais en HTML)."""
    ctx = contexte(request)
    u = request.session.get("utilisateur") or {}
    if not verifier_csrf(request, csrf):
        return JSONResponse({"ok": False, "erreur": "Formulaire expiré : rechargez la page."}, status_code=403)
    if action not in ("enregistrer", "supprimer") or couleur not in COULEURS_NOTE:
        return JSONResponse({"ok": False, "erreur": "Action inconnue."}, status_code=400)
    if action == "supprimer":
        texte, couleur = "", ""
    note = ctx.catalogue_pour(request).definir_note(cle, texte, couleur, utilisateur_id=u.get("id"), entreprise_id=u.get("entreprise_id"))
    if note is None:
        return JSONResponse({"ok": False, "erreur": "Appel d'offres inconnu."}, status_code=404)
    message = "Note supprimée." if not note["texte"] and not note["couleur"] else "Note enregistrée."
    return JSONResponse({"ok": True, "message": message, "cle": cle, **note})


@router.get("/campagnes/en-cours")
def campagne_en_cours(request: Request):
    ctx = contexte(request)
    return JSONResponse({"campagne_id": ctx.orchestrateur.campagne_en_cours(ctx.espace(request).db)})


@router.get("/campagnes/{campagne_id}")
def etat_campagne(request: Request, campagne_id: int):
    ctx = contexte(request)
    etat = ctx.orchestrateur.etat(campagne_id, ctx.espace(request).db)
    if etat is None:
        return JSONResponse({"erreur": "campagne inconnue"}, status_code=404)
    return JSONResponse(etat)
