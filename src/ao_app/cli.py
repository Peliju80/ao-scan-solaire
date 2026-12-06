"""Commandes locales de l'application (lancées via ``python scripts/appli.py …``).

    appli.py serveur [--hote 127.0.0.1] [--port 8000]      démarre le serveur Web LOCAL avec rechargement automatique du code
                                                             Python de src/ (un seul lancement par phase de développement) ;
                                                             --sans-reload = sans surveillance (jamais utilisé par Passenger/o2switch)
    appli.py migrer                                          applique les migrations additives (fait aussi au démarrage)
    appli.py central migrer --entreprise "<nom>" [--executer] migration du compte initial vers la base centrale (plan par défaut ;
                                                             --executer = sauvegarde de ao.sqlite puis création de central.sqlite,
                                                             de l'entreprise 1 et import du compte existant, hachage conservé)
    appli.py central etat                                    contrôles de central.sqlite (sans secret)
    appli.py entreprise creer "<nom>" [--profil photovoltaique-solaire]
                                                             installation neuve : crée l'entreprise dans la base centrale
                                                             (créée si absente) et lui rattache un profil de profils/metiers/
    appli.py entreprise lister                               entreprises de la base centrale (id, nom, profil)
    appli.py utilisateur creer <email> --entreprise <id> [--role membre|gerant|admin_site]
                                                             crée un compte dans la base centrale (mot de passe demandé au terminal)
    appli.py utilisateur mot-de-passe <email>                change le mot de passe d'un compte (base centrale)
    appli.py utilisateur lister                              comptes de la base centrale (avec entreprise et rôle)
    appli.py campagne [--profil code] [--plateformes ain,aws] lance une campagne depuis le terminal (même moteur que le bouton)
    appli.py lanceur [--toutes]                              lanceur indépendant (cron, AO_APP_LANCEUR=cron) : prend la plus ancienne
                                                             campagne « demandee » sous verrou fichier, contexte = coffre de SON entreprise,
                                                             exécution synchrone, progression en base ; --toutes = enchaîne les demandes
    appli.py rapport <campagne_id>                           affiche le rapport JSON nettoyé d'une campagne
    appli.py campagne-active                                 code retour 1 si une campagne est en cours / demandée, 0 sinon (déployeur)
    appli.py sauvegarder [--conserver 5]                     sauvegarde ao.sqlite + central.sqlite dans donnees/sauvegardes/<horodatage>/
"""
from __future__ import annotations

import argparse
import logging
import getpass
import json
import sqlite3
import sys
import time
from pathlib import Path

from .config import Config
from .persistance import ouvrir_app
from .persistance.migrations import version
from .services import profils as svc_profils
from .services.auth import normaliser_email
from .services.deploiement import campagne_active, sauvegarder_bases
from .services.diagnostic import Diagnostic
from .services.entreprises import Central
from .services.migration_centrale import MigrationRefusee, controles_central, migrer_compte_initial, resume
from .services.orchestrateur import CampagneEnCours, Orchestrateur
from .services.verrou import VerrouFichier


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="commande", required=True)
    s = sub.add_parser("serveur"); s.add_argument("--hote", default=None); s.add_argument("--port", type=int, default=None)
    s.add_argument("--sans-reload", action="store_true", help="serveur local sans rechargement automatique du code Python")
    sub.add_parser("migrer")
    u = sub.add_parser("utilisateur"); u.add_argument("action", choices=["creer", "mot-de-passe", "lister"]); u.add_argument("email", nargs="?")
    u.add_argument("--entreprise", type=int, default=None); u.add_argument("--role", default="membre")
    ce = sub.add_parser("central"); ce.add_argument("action", choices=["migrer", "etat"]); ce.add_argument("--entreprise", default=None)
    ce.add_argument("--executer", action="store_true")
    en = sub.add_parser("entreprise"); en.add_argument("action", choices=["creer", "lister"]); en.add_argument("nom", nargs="?")
    en.add_argument("--profil", default=None, help="code d'un profil de profils/metiers/ (défaut : le premier du dossier)")
    c = sub.add_parser("campagne"); c.add_argument("--profil", default=None); c.add_argument("--plateformes", default=None)
    r = sub.add_parser("rapport"); r.add_argument("campagne_id", type=int)
    la = sub.add_parser("lanceur"); la.add_argument("--toutes", action="store_true")
    sub.add_parser("campagne-active")
    sv = sub.add_parser("sauvegarder"); sv.add_argument("--conserver", type=int, default=5)
    a = ap.parse_args(argv)
    cfg = Config.charger()

    if a.commande == "migrer":
        # ``ouvrir_app`` applique déjà les migrations à l'ouverture : le compte rendu compare la version du fichier avant / après.
        # Toutes les bases métier connues (historique + bases EXISTANTES des entreprises : une base jamais ouverte n'est pas créée ici).
        from .services.espaces import bases_metier
        for db in bases_metier(cfg):
            if db != Path(cfg.db) and not Path(db).is_file():
                print("base :", db, "| absente (créée à la première utilisation par son entreprise)")
                continue
            avant = 0
            if Path(db).is_file():
                c0 = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
                avant = int(c0.execute("PRAGMA user_version").fetchone()[0]); c0.close()
            cnx = ouvrir_app(db)
            appliquees = list(range(avant + 1, version(cnx) + 1))
            print("base :", db, "| migrations appliquées :", appliquees or "aucune (à jour)")
            cnx.close()
        return 0

    if a.commande == "central":
        if a.action == "etat":
            if not cfg.central.is_file():
                print("base centrale absente :", cfg.central); return 1
            c = controles_central(cfg.central)
            print(f"base centrale : {c['chemin']} | intégrité {c['integrite']} | FK {c['cles_etrangeres'] or 'ok'} | schéma v{c['user_version']}")
            for e in c["entreprises"]:
                print(f"  entreprise #{e['id']} « {e['nom']} » actif={e['actif']} créée {e['cree_le']} "
                      f"profil={e.get('profil_code') or 'NULL (historique : premier profil du dossier)'} "
                      f"base={e.get('base_metier') or 'NULL (historique : ' + str(cfg.db.name) + ')'}")
            for x in c["utilisateurs"]:
                print(f"  utilisateur #{x['id']} {x['email_masque']} entreprise {x['entreprise_id']} rôle {x['role']} actif={x['actif']} hash scrypt={x['hash_scrypt']}")
            print(f"  comptes_plateformes : {c['comptes_plateformes']}")
            return 0
        if not a.entreprise:
            ap.error("--entreprise \"<nom>\" requis (nom fourni par le propriétaire)")
        try:
            print(resume(migrer_compte_initial(cfg, a.entreprise, executer=a.executer)))
        except MigrationRefusee as exc:
            print("migration refusée :", exc); return 1
        return 0

    if a.commande == "entreprise":
        central = Central(cfg.central)
        if a.action == "lister":
            if not cfg.central.is_file():
                print("base centrale absente :", cfg.central); return 1
            for e in central.entreprises():
                print(f"  #{e['id']} « {e['nom']} » profil={e.get('profil_code') or '(premier du dossier)'} actif={e['actif']}")
            return 0
        if not a.nom:
            ap.error("nom de l'entreprise requis : appli.py entreprise creer \"Mon entreprise\"")
        fiches = svc_profils.lister(cfg)
        code = a.profil or (fiches[0].code if fiches else None)
        if not code or svc_profils.trouver(cfg, code) is None:
            print("profil métier introuvable :", code, "| disponibles :", ", ".join(f.code for f in fiches) or "aucun"); return 1
        try:
            eid = central.creer_entreprise(a.nom)
        except ValueError as exc:
            print("erreur :", exc); return 1
        central.definir_profil(eid, code)
        print(f"entreprise #{eid} « {a.nom.strip()} » créée, profil {code}")
        print(f"compte suivant : python scripts/appli.py utilisateur creer <email> --entreprise {eid} --role admin_site")
        return 0

    if a.commande == "utilisateur":
        central = Central(cfg.central)
        if a.action == "lister":
            if not cfg.central.is_file():
                print("base centrale absente :", cfg.central); return 1
            noms = {e["id"]: e["nom"] for e in central.entreprises()}
            for x in central.utilisateurs():
                print(f"  #{x['id']} {x['email']} entreprise {x['entreprise_id']} « {noms.get(x['entreprise_id'], '?')} » rôle {x['role']} "
                      f"créé {x['cree_le']} actif={x['actif']} dernier accès {x['dernier_acces_le'] or '—'}")
            return 0
        if not a.email:
            ap.error("e-mail requis")
        if a.action == "creer" and not a.entreprise:
            ap.error("--entreprise <id> requis")
        mdp = getpass.getpass("Mot de passe (8 caractères minimum, non affiché) : ")
        if mdp != getpass.getpass("Confirmer : "):
            print("les deux saisies diffèrent"); return 1
        try:
            if a.action == "creer":
                print("compte créé, id", central.creer_utilisateur(a.entreprise, a.email, mdp, a.role))
            else:
                cible = next((x for x in central.utilisateurs() if x["email"] == normaliser_email(a.email)), None)
                print("mot de passe modifié" if cible and central.changer_mot_de_passe(cible["id"], mdp) else "compte inconnu")
        except ValueError as exc:
            print("erreur :", exc); return 1
        return 0

    if a.commande == "lanceur":
        return lanceur(cfg, toutes=a.toutes)

    if a.commande == "campagne-active":
        c = campagne_active(cfg)
        print(f"campagne #{c['id']} {c['etat']}" if c else "aucune campagne active")
        return 1 if c else 0

    if a.commande == "sauvegarder":
        try:
            r = sauvegarder_bases(cfg, conserver=a.conserver)
        except Exception as exc:
            print("sauvegarde impossible :", exc); return 1
        print("sauvegarde :", r["dossier"], "|", ", ".join(f.name for f in r["fichiers"]), "| supprimées :", len(r["supprimes"]))
        return 0

    if a.commande == "campagne":
        fiches = svc_profils.lister(cfg)
        code = a.profil or (fiches[0].code if fiches else None)
        if not code:
            print("aucun profil métier"); return 1
        orch = Orchestrateur(cfg)
        orch.reprendre_interrompues()
        cid = orch.lancer(code, [p.strip() for p in a.plateformes.split(",")] if a.plateformes else None, declencheur="cli")
        print(f"campagne #{cid} lancée (profil {code})")
        while orch.active:
            e = orch.etat(cid)
            print("  " + " | ".join(f"{p['nom']}: {p['etat']}" + (f" ({p.get('requetes')} req.)" if p.get('requetes') else "") for p in e["plateformes"]))
            time.sleep(5)
        e = orch.etat(cid)
        print(f"campagne #{cid} : {e['etat']} — bilan {json.dumps(e['bilan'], ensure_ascii=False)}")
        return 0

    if a.commande == "rapport":
        rap = Diagnostic(cfg).rapport(a.campagne_id)
        print(json.dumps(rap, ensure_ascii=False, indent=1) if rap else "campagne inconnue")
        return 0 if rap else 1

    if a.commande == "serveur":
        import uvicorn
        hote, port = a.hote or cfg.hote, a.port or cfg.port
        print(f"AO-SCAN — http://{hote}:{port}/  (base {cfg.db})")
        uvicorn.run(**options_serveur(hote, port, reload=not a.sans_reload))
        return 0
    return 1


def options_serveur(hote: str, port: int, reload: bool = True) -> dict:
    """Arguments de ``uvicorn.run`` pour le **serveur local** (``appli.py serveur``, jamais utilisé par Passenger/o2switch).

    Par défaut le code Python de ``src/`` est surveillé et le serveur redémarre seul à chaque modification (rechargement à chaud :
    un seul lancement pendant une phase de développement, un simple rafraîchissement de la page ensuite). uvicorn exige alors une
    chaîne d'import : ``ao_app.web.app:creer_app`` en mode fabrique (``creer_app()`` sans argument lit ``.env``). Le processus
    superviseur ne charge pas l'application ; seul le processus serveur la construit — et la reconstruit à chaque redémarrage
    (une campagne en mode ``thread`` en cours serait interrompue par une modification du code : elle est marquée « interrompue »
    au redémarrage, comme pour tout arrêt). ``--sans-reload`` rétablit le comportement précédent (application déjà construite).
    """
    if not reload:
        from .web.app import creer_app
        return {"app": creer_app(), "host": hote, "port": port, "workers": 1, "log_level": "info"}
    return {"app": "ao_app.web.app:creer_app", "factory": True, "host": hote, "port": port, "log_level": "info",
            "reload": True, "reload_dirs": [str(Path(__file__).resolve().parents[1])]}     # src/ uniquement : ni donnees/ ni sorties/


if __name__ == "__main__":
    sys.exit(main())


def lanceur(cfg: Config, toutes: bool = False, orchestrateur: Orchestrateur | None = None, fabrique_contexte=None) -> int:
    """Lanceur indépendant (cron). Verrou fichier ``donnees/lanceur.lock`` (un seul lanceur à la fois ; ``flock -n`` possible en plus
    dans le cron) ; journal dans ``logs/lanceur.log`` (messages nettoyés par l'orchestrateur, jamais de secret). Codes de retour : 0."""
    cfg.logs.mkdir(parents=True, exist_ok=True)
    journal = logging.FileHandler(cfg.logs / "lanceur.log", encoding="utf-8")
    journal.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s : %(message)s"))
    racine_log = logging.getLogger()
    racine_log.addHandler(journal)
    if racine_log.level == logging.NOTSET or racine_log.level > logging.INFO:
        racine_log.setLevel(logging.INFO)
    log = logging.getLogger("ao_app.lanceur")
    try:
        with VerrouFichier(cfg.db.parent / "lanceur.lock") as verrou:
            if not verrou.acquis:
                log.info("un autre lanceur détient le verrou : rien à faire")
                print("lanceur : verrou détenu par un autre processus, sortie")
                return 0
            orch = orchestrateur or Orchestrateur(cfg)
            interrompues = orch.reprendre_interrompues(role="lanceur")     # une campagne « en_cours » orpheline (lanceur tué) → interrompue
            if interrompues:
                log.warning("campagnes orphelines marquées interrompues : %s", interrompues)
            faites = 0
            while True:
                try:
                    cid = orch.executer_prochaine(fabrique_contexte=fabrique_contexte)
                except CampagneEnCours as exc:
                    log.warning("lanceur : %s", exc)
                    print("lanceur :", exc)
                    return 0
                if cid is None:
                    break
                faites += 1
                e = orch.etat(cid) or {}
                log.info("campagne #%s terminée : %s", cid, e.get("etat"))
                print(f"campagne #{cid} : {e.get('etat')}")
                if not toutes:
                    break
            if not faites:
                print("lanceur : aucune campagne demandée")
            return 0
    finally:
        racine_log.removeHandler(journal)
        journal.close()

