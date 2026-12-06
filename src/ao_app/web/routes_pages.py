"""Pages : accueil / recherche, appels d'offres, fiche, campagnes, contrôle d'un AO, profil métier."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from ..services import profils as svc_profils
from ..services.catalogue import COULEURS_NOTE, DECISIONS, LIBELLES_DECISIONS, LIBELLES_ONGLETS, Filtres, SuppressionRefusee
from ..services.profils import ProfilIntrouvable
from ..services.export_excel import ExportIndisponible, construire_xlsx
from ..services.contexte_entreprise import CoffreIndisponible, ConfigurationInvalide, EntrepriseInconnue, contexte_depuis_config
from ..services.normalisation import FAMILLES, libelle_plateforme
from ..services.orchestrateur import CampagneEnCours
from .app import contexte, verifier_csrf

router = APIRouter()


def _profil_ou_erreur(ctx, request: Request):
    """Profil métier de l'entreprise de la session ; ``(fiche, None)`` ou ``(None, message d'administration)``."""
    try:
        fiche = ctx.profil_entreprise(request)
    except ProfilIntrouvable as exc:
        return None, f"Configuration : {exc}."
    if fiche is None:
        return None, "Aucun profil métier trouvé dans profils/metiers/."
    return fiche, None


@router.get("/")
def accueil(request: Request):
    ctx = contexte(request)
    profil, erreur_profil = _profil_ou_erreur(ctx, request)
    db = ctx.espace(request).db                                   # base métier de l'entreprise de la session
    compteurs = ctx.catalogue_pour(request).compteurs_accueil()
    en_cours = ctx.orchestrateur.campagne_en_cours(db)
    derniere = compteurs["derniere_campagne"]
    campagne = ctx.orchestrateur.etat(en_cours, db) if en_cours else (ctx.orchestrateur.etat(derniere["id"], db) if derniere else None)
    return ctx.rendre(request, "accueil.html", profil=profil, erreur_profil=erreur_profil, compteurs=compteurs,
                      campagne=campagne, ordre=[(p, libelle_plateforme(p)) for p in ctx.config.ordre_plateformes])


@router.post("/campagnes")
def lancer_campagne(request: Request, profil: str = Form(""), csrf: str = Form("")):
    """Le profil métier de la campagne est celui de l'ENTREPRISE de la session (base centrale) : le champ ``profil`` du formulaire est
    **ignoré** (conservé pour compatibilité des formulaires ; un navigateur n'est jamais source de vérité pour le métier)."""
    ctx = contexte(request)
    if not verifier_csrf(request, csrf):
        request.session["message"] = ("erreur", "Formulaire expiré, veuillez réessayer.")
        return RedirectResponse(url="/", status_code=303)
    try:
        # entreprise et utilisateur : uniquement la session revalidée en base (jamais un champ du formulaire)
        u = request.session.get("utilisateur") or {}
        entreprise_id = int(u["entreprise_id"])
        fiche, erreur_profil = _profil_ou_erreur(ctx, request)
        if fiche is None:
            request.session["message"] = ("erreur", erreur_profil)
            return RedirectResponse(url="/", status_code=303)
        profil = fiche.code                                                       # session → entreprise → profil métier → campagne
        db = ctx.espace(request).db                                               # session → entreprise → base métier → campagne
        if ctx.config.lanceur == "cron":
            # o2switch / Passenger : aucun thread ici — la campagne est seulement enregistrée, le lanceur (cron) l'exécutera avec le
            # coffre de cette entreprise ; on vérifie tout de même dès maintenant que le contexte est constructible (coffre, entreprise)
            contexte_depuis_config(entreprise_id, ctx.config)
            cid = ctx.orchestrateur.demander(profil, declencheur="manuel", utilisateur_id=u.get("id"), entreprise_id=entreprise_id, db=db)
            request.session["message"] = ("ok", f"Campagne #{cid} demandée — en attente du lanceur (tâche planifiée du serveur).")
            return RedirectResponse(url="/", status_code=303)
        cx = contexte_depuis_config(entreprise_id, ctx.config)                     # coffre entreprise > fallback autorisé > absent / public
        cid = ctx.orchestrateur.lancer(profil, declencheur="manuel", utilisateur_id=u.get("id"), contexte=cx, entreprise_id=entreprise_id, db=db)
        request.session["message"] = ("ok", f"Campagne #{cid} lancée — comptes plateformes : " + ", ".join(
            f"{libelle_plateforme(pf)} = {cx.origines.get(pf, '?').replace('_', ' ')}" for pf in ("aws", "emp")) + ".")
    except CampagneEnCours as exc:
        request.session["message"] = ("erreur", f"Impossible : {exc}.")
    except CoffreIndisponible as exc:
        request.session["message"] = ("erreur", f"Administration : {exc}.")
    except (EntrepriseInconnue, ConfigurationInvalide) as exc:
        request.session["message"] = ("erreur", f"Configuration : {exc}.")
    except (ValueError, KeyError) as exc:
        request.session["message"] = ("erreur", str(exc) or "session invalide")
    return RedirectResponse(url="/", status_code=303)


@router.post("/campagnes/{campagne_id}/arreter")
def arreter_campagne(request: Request, campagne_id: int, csrf: str = Form(""), retour: str = Form("/")):
    ctx = contexte(request)
    if verifier_csrf(request, csrf):
        ok = ctx.orchestrateur.demander_arret(campagne_id, ctx.espace(request).db)      # campagne de SA base seulement
        request.session["message"] = ("ok", "Arrêt demandé (enregistré en base) : la plateforme en cours termine, les suivantes ne seront pas "
                                      "lancées ; une campagne encore en attente du lanceur est annulée.") if ok \
            else ("erreur", "Aucune campagne en cours à arrêter.")
    return RedirectResponse(url=retour if retour.startswith("/") else "/", status_code=303)


@router.get("/ao")
def liste_ao(request: Request):
    ctx = contexte(request)
    filtres = Filtres.depuis_requete(dict(request.query_params))
    donnees = ctx.catalogue_pour(request).lister(filtres, zone_hors_69=ctx.zone_hors_69(request))
    return ctx.rendre(request, "ao_liste.html", familles=list(FAMILLES), onglets=LIBELLES_ONGLETS, decisions=LIBELLES_DECISIONS,
                      url_courante=str(request.url.path) + ("?" + str(request.url.query) if request.url.query else ""),
                      query=str(request.url.query), **donnees)


@router.get("/ao/export.xlsx")
def exporter_ao(request: Request):
    """Export Excel de la vue courante : mêmes paramètres de requête que /ao (onglet, plateforme, département, texte, jours, tri…)."""
    ctx = contexte(request)
    filtres = Filtres.depuis_requete(dict(request.query_params))
    try:
        contenu, nom = construire_xlsx(ctx.catalogue_pour(request), filtres, zone_hors_69=ctx.zone_hors_69(request))
    except ExportIndisponible:
        request.session["message"] = ("erreur", "Export Excel indisponible sur ce serveur (bibliothèque manquante).")
        return RedirectResponse(url="/ao?" + str(request.url.query), status_code=303)
    return Response(contenu, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{nom}"'})


def _retour(retour: Optional[str], defaut: str = "/ao") -> str:
    return retour if retour and retour.startswith("/") and not retour.startswith("//") else defaut


@router.post("/ao/supprimer")
def supprimer_ao(request: Request, cles: list[str] = Form([]), csrf: str = Form(""), confirmer: str = Form(""), retour: str = Form("/ao?etat=clotures")):
    """Suppression volontaire d'AO clôturés, en deux temps : 1) page de confirmation listant les AO ; 2) POST confirmer=1."""
    ctx = contexte(request)
    retour = _retour(retour, "/ao?etat=clotures")
    if not verifier_csrf(request, csrf):
        request.session["message"] = ("erreur", "Formulaire expiré, veuillez réessayer.")
        return RedirectResponse(url=retour, status_code=303)
    cles = [c for c in cles if c]
    if not cles:
        request.session["message"] = ("erreur", "Aucun appel d'offres sélectionné.")
        return RedirectResponse(url=retour, status_code=303)
    prep = ctx.catalogue_pour(request).preparer_suppression(cles)
    if confirmer != "1":
        return ctx.rendre(request, "ao_supprimer.html", acceptees=prep["acceptees"], refusees=prep["refusees"], retour=retour)
    if prep["refusees"]:
        request.session["message"] = ("erreur", "Suppression refusée : " + "; ".join(f"{r['cle']} ({r['motif']})" for r in prep["refusees"]))
        return RedirectResponse(url=retour, status_code=303)
    try:
        u = request.session.get("utilisateur") or {}
        res = ctx.catalogue_pour(request).supprimer([e["cle"] for e in prep["acceptees"]], utilisateur_id=u.get("id"))
        request.session["message"] = ("ok", f"{res['nombre']} appel(s) d'offres supprimé(s). Ils ne seront plus réenregistrés par les scans (même clé).")
    except SuppressionRefusee as exc:
        request.session["message"] = ("erreur", f"Suppression refusée : {exc}")
    return RedirectResponse(url=retour, status_code=303)


@router.post("/ao/{cle:path}/na/retirer")
def retirer_na(request: Request, cle: str, csrf: str = Form(""), retour: str = Form("")):
    ctx = contexte(request)
    if verifier_csrf(request, csrf):
        request.session["message"] = ("ok", "Statut N/A retiré.") if ctx.catalogue_pour(request).retirer_na(cle) else ("erreur", "Cet AO n'était pas en N/A.")
    return RedirectResponse(url=_retour(retour, f"/ao/{cle}"), status_code=303)


@router.post("/ao/{cle:path}/na")
def definir_na(request: Request, cle: str, csrf: str = Form(""), retour: str = Form("")):
    ctx = contexte(request)
    if verifier_csrf(request, csrf):
        u = request.session.get("utilisateur") or {}
        ok = ctx.catalogue_pour(request).definir_na(cle, utilisateur_id=u.get("id"), entreprise_id=u.get("entreprise_id"))
        request.session["message"] = ("ok", "AO marqué N/A (pas intéressé). Il reste suivi techniquement par les scans.") if ok else ("erreur", "AO inconnu.")
    return RedirectResponse(url=_retour(retour, f"/ao/{cle}"), status_code=303)


@router.post("/ao/{cle:path}/decision/{statut}/retirer")
def retirer_decision(request: Request, cle: str, statut: str, csrf: str = Form(""), retour: str = Form("")):
    """Repli sans JavaScript des décisions À répondre / Déposé (et N/A) — états internes à AO-SCAN, aucune action sur une plateforme."""
    ctx = contexte(request)
    if statut in DECISIONS and verifier_csrf(request, csrf):
        lib = LIBELLES_DECISIONS[statut]
        request.session["message"] = ("ok", f"Statut {lib} retiré.") if ctx.catalogue_pour(request).retirer_decision(cle, statut) else ("erreur", f"Cet AO n'était pas marqué {lib}.")
    return RedirectResponse(url=_retour(retour, f"/ao/{cle}"), status_code=303)


@router.post("/ao/{cle:path}/decision/{statut}")
def definir_decision(request: Request, cle: str, statut: str, csrf: str = Form(""), retour: str = Form("")):
    ctx = contexte(request)
    if statut in DECISIONS and verifier_csrf(request, csrf):
        u = request.session.get("utilisateur") or {}
        ok = ctx.catalogue_pour(request).definir_decision(cle, statut, utilisateur_id=u.get("id"), entreprise_id=u.get("entreprise_id"))
        request.session["message"] = ("ok", f"AO marqué {LIBELLES_DECISIONS[statut]} (suivi interne AO-SCAN, rien n'est envoyé à la plateforme).") if ok else ("erreur", "AO inconnu.")
    return RedirectResponse(url=_retour(retour, f"/ao/{cle}"), status_code=303)


@router.post("/ao/{cle:path}/note")
def noter(request: Request, cle: str, texte: str = Form(""), couleur: str = Form(""), action: str = Form("enregistrer"), csrf: str = Form(""), retour: str = Form("")):
    """Repli sans JavaScript de la note (commentaire + couleur) de la fiche."""
    ctx = contexte(request)
    if verifier_csrf(request, csrf) and couleur in COULEURS_NOTE:
        u = request.session.get("utilisateur") or {}
        if action == "supprimer":
            texte, couleur = "", ""
        note = ctx.catalogue_pour(request).definir_note(cle, texte, couleur, utilisateur_id=u.get("id"), entreprise_id=u.get("entreprise_id"))
        request.session["message"] = ("erreur", "AO inconnu.") if note is None else ("ok", "Note supprimée." if not note["texte"] and not note["couleur"] else "Note enregistrée.")
    return RedirectResponse(url=_retour(retour, f"/ao/{cle}"), status_code=303)


@router.post("/ao/{cle:path}/telecharge/retirer")
def retirer_telecharge(request: Request, cle: str, csrf: str = Form(""), retour: str = Form("")):
    ctx = contexte(request)
    if verifier_csrf(request, csrf):
        request.session["message"] = ("ok", "Statut Téléchargé retiré.") if ctx.catalogue_pour(request).retirer_telecharge(cle) else ("erreur", "Cet AO n'était pas marqué Téléchargé.")
    return RedirectResponse(url=_retour(retour, f"/ao/{cle}"), status_code=303)


@router.post("/ao/{cle:path}/telecharge")
def definir_telecharge(request: Request, cle: str, csrf: str = Form(""), retour: str = Form("")):
    """Statut manuel « Téléchargé » (dossier déjà récupéré) — aucun téléchargement n'est effectué ici."""
    ctx = contexte(request)
    if verifier_csrf(request, csrf):
        u = request.session.get("utilisateur") or {}
        ok = ctx.catalogue_pour(request).definir_telecharge(cle, utilisateur_id=u.get("id"), entreprise_id=u.get("entreprise_id"))
        request.session["message"] = ("ok", "AO marqué Téléchargé (dossier récupéré). Une modification ultérieure sera signalée.") if ok else ("erreur", "AO inconnu.")
    return RedirectResponse(url=_retour(retour, f"/ao/{cle}"), status_code=303)


@router.get("/ao/{cle:path}")
def fiche_ao(request: Request, cle: str):
    ctx = contexte(request)
    fiche = ctx.catalogue_pour(request).fiche(cle)
    if not fiche:
        return ctx.rendre(request, "introuvable.html", cle=cle)
    profil, _ = _profil_ou_erreur(ctx, request)          # mots ENVOYÉS aux plateformes (profil de l'entreprise) ≠ mots détectés dans l'AO
    return ctx.rendre(request, "ao_fiche.html", ao=fiche, couleurs=COULEURS_NOTE, decisions=LIBELLES_DECISIONS,
                      mots_recherche=(profil.mots_cles if profil else []))


@router.get("/campagnes")
def liste_campagnes(request: Request):
    ctx = contexte(request)
    return ctx.rendre(request, "campagnes.html", campagnes=ctx.diagnostic_pour(request).campagnes())


@router.get("/campagnes/{campagne_id}")
def detail_campagne(request: Request, campagne_id: int):
    ctx = contexte(request)
    c = ctx.diagnostic_pour(request).campagne(campagne_id)
    if not c:
        return ctx.rendre(request, "introuvable.html", cle=f"campagne #{campagne_id}")
    live = ctx.orchestrateur.etat(campagne_id, ctx.espace(request).db) if c["etat"] in ("en_cours", "demandee") else None
    return ctx.rendre(request, "campagne.html", c=c, live=live)


@router.get("/campagnes/{campagne_id}/rapport.json")
def rapport_campagne(request: Request, campagne_id: int):
    ctx = contexte(request)
    r = ctx.diagnostic_pour(request).rapport(campagne_id)
    if not r:
        return JSONResponse({"erreur": "campagne inconnue"}, status_code=404)
    return JSONResponse(r, headers={"Content-Disposition": f'attachment; filename="rapport-campagne-{campagne_id}.json"'})


@router.get("/controle")
def controle(request: Request):
    ctx = contexte(request)
    q = request.query_params
    resultat = None
    if any(q.get(k) for k in ("reference", "url", "texte")):
        resultat = ctx.catalogue_pour(request).controler(q.get("reference", ""), q.get("url", ""), q.get("texte", ""), q.get("plateforme", ""))
    return ctx.rendre(request, "controle.html", resultat=resultat, q=q,
                      plateformes=[(p, libelle_plateforme(p)) for p in ctx.config.ordre_plateformes])


@router.get("/profil/{code}")
def profil_metier(request: Request, code: str):
    """Fiche du profil métier de l'entreprise de la session uniquement (un autre code du dossier → introuvable)."""
    ctx = contexte(request)
    f, _ = _profil_ou_erreur(ctx, request)
    if not f or f.code != code:
        return ctx.rendre(request, "introuvable.html", cle=f"profil {code}")
    return ctx.rendre(request, "profil.html", p=f)
