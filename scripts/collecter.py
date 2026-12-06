"""Collecte publique d'une plateforme MPE → JSON normalisé + base SQLite de suivi.

Usage (depuis la racine du projet) :
    python scripts/collecter.py ain                    # Ain : énumération AllCons, profil pilote, fiches des retenues
    python scripts/collecter.py place                  # PLACE : recherche filtrée (profil pilote), fiches des retenues
    python scripts/collecter.py ain --sans-profil      # Ain : tout le périmètre, sans filtre métier (PLACE : refusé)
    python scripts/collecter.py place --fiche aucune   # sans lecture des fiches
    python scripts/collecter.py place --sans-db        # ne pas enregistrer le scan dans la base de suivi
    python scripts/collecter.py achatpublic            # Achatpublic : recherche publique + fiches de toutes les candidates + avis (sans compte)
    python scripts/collecter.py achatpublic --rapide   # Achatpublic : pré-filtre serveur par mots du profil (moins fiable, plus court)
    python scripts/collecter.py emp                    # e-marchespublics : recherche publique + « Mes alertes reçues » (lecture seule, si .env) + <= 20 avis par scan
    python scripts/collecter.py emp --quota 10         # e-marchespublics : moins d'ouvertures d'avis (jamais plus que le quota de la plateforme)
    python scripts/collecter.py emp --sans-compte      # e-marchespublics : mode public seul (espace connecté ignoré)
    python scripts/collecter.py aws                    # AWS Solutions : jeton Keycloak (.env) + 2 recherches temporaires (mots, CPV) + avis publics nécessaires
    python scripts/collecter.py aws --sans-avis        # AWS Solutions : listes seulement (aucun avis ouvert)

Lecture seule, aucun retrait de DCE, aucune recherche sauvegardée (recherche temporaire uniquement) ; aucun identifiant
sauf AWS (jeton Keycloak lu dans l'environnement / .env par le connecteur, jamais affiché). Sorties : <sortie>/<horodatage>_<plateforme>.json (toutes les consultations conservées) et
<horodatage>_<plateforme>_retenues.json (celles qui correspondent au profil).
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE / "src"))
for _flux in (sys.stdout, sys.stderr):   # consoles Windows en cp1252 : ne pas planter sur un caractère accentué
    if hasattr(_flux, "reconfigure"):
        _flux.reconfigure(errors="replace")

from ao_collecte.achatpublic.collecte import OptionsAchatpublic  # noqa: E402
from ao_collecte.connecteurs import achatpublic, ain, aws, emp, place  # noqa: E402
from ao_collecte.mpe.collecte import OptionsCollecte  # noqa: E402
from ao_collecte.profil_metier import ProfilMetier  # noqa: E402
from ao_collecte.suivi import Suivi  # noqa: E402

PLATEFORMES = {"ain": ain.PLATEFORME_AIN, "place": place.PLATEFORME_PLACE, "achatpublic": achatpublic.PLATEFORME_ACHATPUBLIC,
               "emp": emp.PLATEFORME_EMP, "aws": aws.PLATEFORME_AWS}


def collecter(code: str, profil, options: OptionsCollecte, cles_a_verifier=None, etat_precedent=None):
    if code == "ain":
        return ain.collecter_ain(profil, options)
    if code == "place":
        return place.collecter_place(profil, options, cles_a_verifier=cles_a_verifier)
    if code == "achatpublic":
        return achatpublic.collecter_achatpublic(profil, options, cles_a_verifier=cles_a_verifier)
    if code == "emp":
        return emp.collecter_emp(profil, options, etat_precedent=etat_precedent)
    if code == "aws":
        return aws.collecter_aws(profil, options, etat_precedent=etat_precedent, cles_a_verifier=cles_a_verifier)
    raise SystemExit(f"plateforme inconnue : {code}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("plateforme", choices=sorted(PLATEFORMES))
    ap.add_argument("--profil", default=None, help="fichier JSON de profil métier (défaut : profil pilote)")
    ap.add_argument("--sans-profil", action="store_true", help="ne pas appliquer de filtre métier (Ain seulement)")
    ap.add_argument("--fiche", choices=["aucune", "retenues", "toutes"], default="retenues")
    ap.add_argument("--sans-rss", action="store_true")
    ap.add_argument("--sans-lots", action="store_true", help="ne pas ouvrir la popup lots pour les consultations sans lots connus")
    ap.add_argument("--sortie", default=None, help="dossier de sortie (défaut : sorties/<plateforme>)")
    ap.add_argument("--db", default=str(RACINE / "donnees" / "ao.sqlite"), help="base SQLite locale de suivi (ignorée par Git)")
    ap.add_argument("--sans-db", action="store_true", help="ne pas enregistrer le scan dans la base de suivi")
    ap.add_argument("--rapide", action="store_true", help="Achatpublic : pré-filtre serveur par mots du profil au lieu de la liste complète")
    ap.add_argument("--sans-avis", action="store_true", help="Achatpublic : ne pas lire les avis publics (CPV par lot) ; e-marchespublics / AWS : n'ouvrir aucune page d'avis")
    ap.add_argument("--quota", type=int, default=None, help="e-marchespublics : nombre max de pages d'avis ouvertes pendant ce scan (<= 20, quota de la plateforme)")
    ap.add_argument("--sans-compte", action="store_true", help="e-marchespublics : ne pas utiliser l'espace connecté (mode public seul)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    code = args.plateforme
    pf = PLATEFORMES[code]
    profil = None if args.sans_profil else (ProfilMetier.charger(args.profil) if args.profil else ain.charger_profil_pilote())
    options = OptionsCollecte(utiliser_rss=not args.sans_rss, completer_lots=not args.sans_lots, completer_fiche=args.fiche)
    if code == "place":
        if profil is None:
            ap.error("PLACE : le filtre métier est obligatoire (pas d'énumération des ~2 000 consultations)")
        options.mode_liste = "recherche"
        options.criteres_recherche = place.criteres_depuis_profil(profil)
    if code == "achatpublic":
        if profil is None:
            ap.error("Achatpublic : le filtre métier est obligatoire (nature + départements de la recherche publique)")
        fiche = {"aucune": "aucune", "retenues": "retenues", "toutes": "toutes"}[args.fiche]
        if args.fiche == "retenues":
            fiche = "candidates"      # la lecture des fiches de toutes les candidates est ce qui permet de voir les lots
        options = achatpublic.options_achatpublic(profil, completer_fiche=fiche, lire_avis="aucun" if args.sans_avis else "alloties",
                                                  mots_cles_serveur=args.rapide)

    if code == "emp":
        if profil is None:
            ap.error("e-marchespublics : le filtre métier est obligatoire (recherche publique par mots du profil)")
        options = emp.options_emp(profil, quota_avis=args.quota, ouvrir_avis=not args.sans_avis, utiliser_compte=(False if args.sans_compte else None))

    if code == "aws":
        if profil is None:
            ap.error("AWS Solutions : le filtre métier est obligatoire (mots et CPV des recherches temporaires)")
        options = aws.options_aws(profil, ouvrir_avis=not args.sans_avis)

    suivi = None if args.sans_db else Suivi(args.db)
    cles_a_verifier = None
    etat_precedent = None
    if suivi is not None and code == "emp":
        etat_precedent = emp.etat_precedent_depuis_suivi(suivi)
    if suivi is not None and code == "aws":
        etat_precedent = aws.etat_precedent_depuis_suivi(suivi)
        cles_a_verifier = aws.cles_actives_depuis_suivi(suivi)
    if suivi is not None and code in ("place", "achatpublic"):
        cles_a_verifier = [l["cle"] for l in suivi.lister(plateforme=code, etat="active")]

    res = collecter(code, profil, options, cles_a_verifier, etat_precedent)

    dossier = Path(args.sortie or (RACINE / "sorties" / code))
    dossier.mkdir(parents=True, exist_ok=True)
    horodatage = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    entete = {"plateforme": res.plateforme, "collecte_le": res.collecte_le, "rss_genere_le": res.rss_genere_le,
              "profil": profil.code if profil else None, "stats": res.stats, "erreurs": res.erreurs}
    (dossier / f"{horodatage}_{code}.json").write_text(
        json.dumps({**entete, "consultations": [c.to_dict() for c in res.consultations]}, ensure_ascii=False, indent=1), encoding="utf-8")
    if profil:
        (dossier / f"{horodatage}_{code}_retenues.json").write_text(
            json.dumps({**entete, "consultations": [c.to_dict() for c in res.retenues]}, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"\nCollecte {res.plateforme} le {res.collecte_le} — RSS généré le {res.rss_genere_le}")
    print("stats :", json.dumps(res.stats, ensure_ascii=False))
    if res.erreurs:
        print("erreurs :", *res.erreurs, sep="\n  ")
    if profil:
        print(f"\n{len(res.retenues)} consultation(s) retenue(s) pour le profil « {profil.code} » :")
        for c in sorted(res.retenues, key=lambda c: c.date_limite or ""):
            p = c.profil
            marqueurs = " | SOLS SEULEMENT" if p.get("sols_seulement") else ""
            marqueurs += " | FUZZY" if p.get("mots_fuzzy") else ""
            marqueurs += " | RECTIFICATIF" if getattr(c, "rectificatif", False) else ""
            if p.get("niveau"):
                marqueurs += " | " + p["niveau"].upper()
            if p.get("niveau") in ("candidat_incomplet", "candidat_relaye"):
                marqueurs += f" ({p.get('enrichissement')})"
            print(f"  - {c.cle} | limite {c.date_limite} | {c.categorie} {c.procedure} | {c.nb_lots} lots | {c.statut} | zone {p.get('zone')} | critères {'+'.join(p.get('criteres', []))}{marqueurs}")
            print(f"      {c.intitule}")
            if p.get("mots_trouves"):
                print(f"      mots : {', '.join(p['mots_trouves'])}")
            if p.get("cpv_trouves"):
                print(f"      cpv : {', '.join(f'{x['code']} ({x['source']})' for x in p['cpv_trouves'])}")
            if p.get("lots_correspondants"):
                print(f"      lots : {' | '.join(p['lots_correspondants'])}")
            if p.get("champs_source"):
                print(f"      source : {'; '.join(f'{m} ← {', '.join(v)}' for m, v in p['champs_source'].items())}")
    if code == "emp":
        st = res.stats
        al, cpt = st.get("alertes") or {}, st.get("compte") or {}
        print(f"\ne-marchespublics : {st.get('resultats_bruts')} résultats bruts -> {st.get('candidats')} candidats natifs ; relayés « 26-… » (Abonné) EXCLUS : {st.get('relayes_exclus')} ; "
              f"sol/sols seulement : {st.get('sol_seulement_serveur')} ; qualifiables par le titre : {st.get('qualifiables_titre')} ; "
              f"RECT : {st.get('rectificatif')} ; date dépassée : {st.get('cloturees_date')}")
        print(f"  compte : {cpt.get('etat')}{' — ' + cpt['message'] if cpt.get('message') else ''}")
        if al:
            print(f"  alertes reçues : {al.get('pages')} pages, {al.get('lignes')} lignes ; Gratuit {al.get('gratuit')} (clos {al.get('gratuit_clos')}, hébergés EMP {al.get('gratuit_heberges')}, "
                  f"relais presse {al.get('gratuit_relais')}, RECT {al.get('gratuit_rect')}, liens Dossier {al.get('dossiers')}) ; Abonné ignorés : {al.get('abonne_ignores')} ; "
                  f"fusionnés {al.get('fusionnes')}, ajoutés {al.get('ajoutes')}, clos ignorés {al.get('clos_ignores')}{' ; ERREUR ' + al['erreur'] if al.get('erreur') else ''}")
        print(f"  quota : {st.get('avis_ouverts')} / {st.get('quota_avis')} avis ouverts {st.get('avis_ouverts_par_source')} ; backlog avant {st.get('backlog_avant')} -> après {st.get('backlog_apres')} ; "
              f"reCAPTCHA rencontré : {st.get('captcha_rencontre')} ; formats : {st.get('avis_formats')} ; Dossier ouvert : {st.get('dossiers_ouverts')} ; objets = texte : {st.get('objets_egaux_au_texte')}")
        print(f"  niveaux : confirmés {st.get('niveau_confirme')} (dont sols seulement {st.get('confirmes_sols_seulement')}), non confirmés {st.get('niveau_non_confirme')}, "
              f"candidats incomplets {st.get('niveau_candidat_incomplet')} ; lots {st.get('lots_inspectes')} (avec CPV {st.get('lots_avec_cpv')}) ; avec lots pertinents {st.get('avec_lots_pertinents')} ; "
              f"avec Dossier {st.get('avec_dossier')} ; requêtes compte {st.get('requetes_http_compte')}")
    if code == "aws":
        st = res.stats
        print(f"\nAWS : authentification {st.get('authentification')} ; recherches {json.dumps(st.get('recherches'), ensure_ascii=False)} ; "
              f"union {st.get('liste_lignes')} (doublons mots/CPV {st.get('doublons_mots_cpv')}, découverte {st.get('decouverte')}) ; "
              f"vérifiées unitairement {st.get('verifiees_unitairement')} ; annulées {st.get('annulees')} ; rectifiées {st.get('rectifiees')} ; date dépassée {st.get('cloturees_date')}")
        print(f"  avis : à lire {st.get('avis_a_lire')} → ouverts {st.get('avis_ouverts')} (non lus {st.get('avis_non_lus')}) ; lots {st.get('lots_inspectes')} (avec CPV {st.get('lots_avec_cpv')}) ; "
              f"niveaux : confirmés {st.get('niveau_confirme')}, non confirmés {st.get('niveau_non_confirme')}, incomplets {st.get('niveau_candidat_incomplet')} ; "
              f"retenues {st.get('retenues')} (sols seulement {st.get('retenues_sols_seulement')}, fuzzy {st.get('retenues_fuzzy_implique')}) ; zones {st.get('zones')}")
        print(f"  mesure 45432100 : {json.dumps(st.get('mesure_45432100'), ensure_ascii=False)}")
        print(f"  requêtes : {st.get('requetes_http')} (recherche {st.get('requetes_recherche')}, avis {st.get('requetes_avis')}, connexions {st.get('connexions')}, refresh {st.get('refresh_jeton')}) ; durée {st.get('duree_s')} s")
    print(f"\nfichiers écrits dans {dossier}")

    if suivi is not None:
        suivi.declarer_plateforme(pf)
        bilan = suivi.enregistrer_scan(res, profil.code if profil else None)
        print("\n" + bilan.resume())
        for cle in bilan.nouveaux:
            f = suivi.consultation(cle)
            print(f"  NOUVEAU   {cle} | limite {f['date_limite']} | {f['etat']} | {(f['intitule'] or '')[:70]}")
        for cle, chs in bilan.modifies.items():
            print(f"  MODIFIE   {cle}")
            for ch in chs:
                print("            - " + ch.resume())
        for cle, chs in bilan.reapparus.items():
            print(f"  REAPPARU  {cle}")
            for ch in chs:
                print("            - " + ch.resume())
        for cle in bilan.clotures:
            print(f"  CLOTURE   {cle}")
        for cle in bilan.disparus:
            print(f"  DISPARU   {cle}  (absente avant la date limite : à vérifier)")
        suivi.fermer()
        print(f"base : {args.db}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
