"""Préparation o2switch (20/09/2026) — HORS LIGNE : mode ``AO_APP_LANCEUR`` thread / cron, campagne « demandee », lanceur indépendant
sous verrou, progression et arrêt persistés en base, démarrage du processus Web sans effet sur les campagnes du lanceur, callable Passenger.
Connecteurs simulés, base centrale et coffre temporaires, identifiants fictifs."""
from __future__ import annotations

import importlib
import io
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

try:
    from fastapi.testclient import TestClient
    from cryptography.fernet import Fernet
    import a2wsgi
except ImportError:                      # pragma: no cover
    TestClient = None

from ao_app import cli
from ao_app.config import Config
from ao_app.persistance import VERSION_SCHEMA, ouvrir_app
from ao_app.persistance.migrations import colonnes, version
from ao_app.services.coffre import Coffre, generer_cle
from ao_app.services.connecteurs import Descripteur, Execution
from ao_app.services.orchestrateur import CampagneEnCours, Orchestrateur
from ao_app.services.verrou import VerrouFichier

from .util_app import ClientSimule, compte_test, config_temporaire, consultation, descripteur_simule, jeu_standard, resultat

RACINE = Path(__file__).resolve().parents[1]
PROFIL = "carrelage-faiences-sols-chapes"
MDP_APP = "motdepasse-test"
AWS_A = ("aws-a@test.invalid", "mot-de-passe-aws-A-fictif")
EMP_A = ("emp-a@test.invalid", "mot-de-passe-emp-A-fictif")
AWS_B = ("aws-b@test.invalid", "mot-de-passe-aws-B-fictif")
SECRETS = AWS_A + EMP_A + AWS_B


def csrf_de(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


@unittest.skipIf(TestClient is None, "fastapi / httpx / cryptography / a2wsgi non installés")
class Base(unittest.TestCase):
    def setUp(self):
        from ao_app.web.app import creer_app
        self.cfg = config_temporaire()
        self.cfg.cle_coffre = generer_cle()
        self.cfg.logs = self.cfg.db.parent / "logs"
        self.central_a, self.uid_a = compte_test(self.cfg, "admin-a@test.invalid", MDP_APP, "admin_site", "Entreprise A")
        self.central_b, self.uid_b = compte_test(self.cfg, "admin-b@test.invalid", MDP_APP, "admin_site", "Entreprise B")
        self.coffre = Coffre(self.cfg.central, self.cfg.cle_coffre)
        self.coffre.definir(self.central_a, "aws", *AWS_A)
        self.coffre.definir(self.central_a, "emp", *EMP_A)
        self.coffre.definir(self.central_b, "aws", *AWS_B)
        self.vus: dict[str, list] = {"aws": [], "emp": []}
        self.pendant_plateforme = None            # hook appelé pendant l'exécution d'une plateforme (simule une action externe)
        jeu = jeu_standard()

        def a_compte(code):
            def executer(profil, client, suivi, contexte):
                fn = contexte.fermeture(code)
                self.vus[code].append(fn() if fn else None)
                if self.pendant_plateforme:
                    self.pendant_plateforme(code)
                return Execution(resultat(code, [consultation(code, 1, f"Carrelage {code}", lots=["Carrelage"])]))
            return Descripteur(code, code.upper(), {"code": code, "nom": code, "base_url": "https://exemple.invalid"}, lambda contexte: ClientSimule(), executer)
        self.desc = {"ain": descripteur_simule("ain", lambda p, c, s: resultat("ain", jeu["ain"])), "aws": a_compte("aws"), "emp": a_compte("emp")}
        self.cfg.ordre_plateformes = ["ain", "aws", "emp"]
        self.creer_app = creer_app

    def app(self, lanceur: str):
        self.cfg.lanceur = lanceur
        self.orch = Orchestrateur(self.cfg, self.desc)
        return self.creer_app(self.cfg, self.orch)

    def client(self, app, email="admin-a@test.invalid") -> "TestClient":
        c = TestClient(app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        r = c.get("/connexion")
        r = c.post("/connexion", data={"email": email, "mot_de_passe": MDP_APP, "csrf": csrf_de(r.text), "suivant": "/"}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        return c

    def demander(self, c) -> str:
        r = c.get("/")
        return c.post("/campagnes", data={"profil": PROFIL, "csrf": csrf_de(r.text)}, follow_redirects=True).text

    def campagnes(self) -> list[dict]:
        cnx = sqlite3.connect(self.cfg.db)
        cnx.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in cnx.execute("SELECT * FROM campagnes ORDER BY id")]
        finally:
            cnx.close()

    def executer_lanceur(self, **kw) -> int:
        """Lanceur indépendant : NOUVELLE instance d'orchestrateur (= autre processus), sortie standard capturée."""
        orch = Orchestrateur(self.cfg, self.desc)
        sortie, ancien = io.StringIO(), sys.stdout
        sys.stdout = sortie
        try:
            return cli.lanceur(self.cfg, orchestrateur=orch, **kw)
        finally:
            sys.stdout = ancien
            self.sortie_lanceur = sortie.getvalue()


# =============================================================================================================
class TestConfigEtSchema(unittest.TestCase):
    def test_mode_lanceur(self):
        racine = Path(tempfile.mkdtemp(prefix="ao_cfg_"))
        self.assertEqual(Config.charger(env={}, racine=racine).lanceur, "thread")
        self.assertEqual(Config.charger(env={"AO_APP_LANCEUR": "cron"}, racine=racine).lanceur, "cron")
        self.assertEqual(Config.charger(env={"AO_APP_LANCEUR": " Thread "}, racine=racine).lanceur, "thread")
        with self.assertRaises(ValueError):
            Config.charger(env={"AO_APP_LANCEUR": "celery"}, racine=racine)
        self.assertEqual(Config.charger(env={}, racine=racine).logs, racine / "logs")

    def test_migration_v3_entreprise_id(self):
        cfg = config_temporaire()
        cnx = ouvrir_app(cfg.db)
        self.assertEqual(version(cnx), VERSION_SCHEMA)
        self.assertGreaterEqual(VERSION_SCHEMA, 3)
        self.assertIn("entreprise_id", colonnes(cnx, "campagnes"))
        cnx.close()


# =============================================================================================================
class TestModeThread(Base):
    def test_inchange_avec_entreprise_enregistree(self):
        app = self.app("thread")
        c = self.client(app)
        html = self.demander(c)
        self.orch.attendre(15)
        self.assertIn("lancée", html)
        camp = self.campagnes()[-1]
        self.assertEqual((camp["etat"], camp["entreprise_id"], camp["utilisateur_id"]), ("terminee", self.central_a, self.uid_a))
        self.assertEqual(self.vus, {"aws": [AWS_A], "emp": [EMP_A]})
        self.assertIsNone(self.orch.campagne_en_cours())


# =============================================================================================================
class TestModeCron(Base):
    def test_post_cree_une_campagne_demandee_sans_thread(self):
        app = self.app("cron")
        c = self.client(app)
        html = self.demander(c)
        self.assertIn("demandée", html)
        self.assertIn("En attente du lanceur", html)                              # accueil : campagne en cours = la demandée
        self.assertFalse(self.orch.active)
        self.assertEqual(self.vus, {"aws": [], "emp": []})                          # aucun connecteur appelé
        camp = self.campagnes()[-1]
        self.assertEqual((camp["etat"], camp["entreprise_id"], camp["utilisateur_id"]), ("demandee", self.central_a, self.uid_a))
        self.assertEqual(self.orch.campagne_en_cours(), camp["id"])                  # lu en base, pas en mémoire
        api = c.get(f"/api/campagnes/{camp['id']}").json()
        self.assertTrue(api["demandee"] and api["en_cours"])
        self.assertEqual([p["etat"] for p in api["plateformes"]], ["en_attente"] * 3)
        page = c.get(f"/campagnes/{camp['id']}").text
        self.assertIn("En attente du lanceur", page)
        self.assertIn("Annuler la demande", page)
        # une seule campagne globale : seconde demande refusée
        html2 = self.demander(c)
        self.assertIn("déjà demandée", html2)
        self.assertEqual(len(self.campagnes()), 1)
        # le bouton de recherche est désactivé tant qu'une campagne est active
        self.assertIn("disabled", c.get("/").text)

    def test_lanceur_execute_la_demande_avec_le_coffre_de_l_entreprise(self):
        app = self.app("cron")
        c = self.client(app)
        self.demander(c)
        cid = self.campagnes()[-1]["id"]
        self.assertEqual(self.executer_lanceur(), 0)
        self.assertIn(f"campagne #{cid} : terminee", self.sortie_lanceur)
        camp = self.campagnes()[-1]
        self.assertEqual(camp["etat"], "terminee")
        self.assertEqual(self.vus, {"aws": [AWS_A], "emp": [EMP_A]})                # identifiants du coffre de l'entreprise A
        prog = json.loads(camp["progression_json"])
        self.assertEqual({pf: p["etat"] for pf, p in prog.items()}, {"ain": "termine", "aws": "termine", "emp": "termine"})
        self.assertEqual(prog["aws"]["compte"], "coffre entreprise")
        # progression persistée : un tout nouveau processus Web (nouvel orchestrateur) la lit intégralement depuis SQLite
        autre = Orchestrateur(self.cfg, self.desc)
        e = autre.etat(cid)
        self.assertEqual((e["etat"], e["nb_terminees"], e["nb_total"], e["en_cours"]), ("terminee", 3, 3, False))
        self.assertEqual(c.get(f"/api/campagnes/{cid}").json()["etat"], "terminee")   # l'app Web (processus « Passenger ») aussi
        self.assertIn("coffre entreprise", c.get(f"/campagnes/{cid}").text)
        # journal du lanceur et progression : aucun secret
        journal = (self.cfg.logs / "lanceur.log").read_text(encoding="utf-8")
        for v in SECRETS:
            self.assertNotIn(v, journal)
            self.assertNotIn(v, camp["progression_json"])
        self.assertIn(f"campagne #{cid} terminée : terminee", journal)
        # lanceur sans demande : rien à faire
        self.assertEqual(self.executer_lanceur(), 0)
        self.assertIn("aucune campagne demandée", self.sortie_lanceur)

    def test_entreprise_a_puis_b_sans_fuite(self):
        app = self.app("cron")
        ca = self.client(app, "admin-a@test.invalid")
        self.demander(ca)
        self.executer_lanceur()
        cb = self.client(app, "admin-b@test.invalid")
        self.demander(cb)
        self.executer_lanceur()
        camps = self.campagnes()
        self.assertEqual([(x["etat"], x["entreprise_id"]) for x in camps], [("terminee", self.central_a), ("terminee", self.central_b)])
        self.assertEqual(self.vus["aws"], [AWS_A, AWS_B])
        self.assertEqual(self.vus["emp"], [EMP_A, None])                            # B : pas de compte EMP → public, jamais EMP_A
        self.assertIn('"compte": "public (sans compte)"', camps[1]["progression_json"])
        for x in camps:
            for v in SECRETS:
                self.assertNotIn(v, x["progression_json"])

    def test_un_seul_lanceur_a_la_fois(self):
        app = self.app("cron")
        c = self.client(app)
        self.demander(c)
        with VerrouFichier(self.cfg.db.parent / "lanceur.lock") as v:              # un autre lanceur détient le verrou
            self.assertTrue(v.acquis)
            self.assertEqual(self.executer_lanceur(), 0)
            self.assertIn("verrou", self.sortie_lanceur)
            self.assertEqual(self.campagnes()[-1]["etat"], "demandee")                # rien exécuté
            self.assertEqual(self.vus, {"aws": [], "emp": []})
        self.assertEqual(self.executer_lanceur(), 0)                                # verrou libéré : exécution
        self.assertEqual(self.campagnes()[-1]["etat"], "terminee")
        # une campagne « en_cours » en base (autre lanceur réellement actif) : executer_prochaine refuse
        cnx = sqlite3.connect(self.cfg.db)
        cnx.execute("UPDATE campagnes SET etat='en_cours' WHERE id=1")
        cnx.commit()
        cnx.close()
        with self.assertRaises(CampagneEnCours):
            Orchestrateur(self.cfg, self.desc).executer_prochaine()

    def test_arret_persiste_relu_par_le_lanceur(self):
        app = self.app("cron")
        c = self.client(app)
        self.demander(c)
        cid = self.campagnes()[-1]["id"]

        def arret_externe(code):                    # pendant la 2e plateforme, l'utilisateur clique « Arrêter » depuis le processus Web
            if code == "aws":
                r = c.post(f"/campagnes/{cid}/arreter", data={"csrf": csrf_de(c.get("/").text), "retour": "/"}, follow_redirects=False)
                self.assertEqual(r.status_code, 303)
        self.pendant_plateforme = arret_externe
        self.executer_lanceur()
        camp = self.campagnes()[-1]
        prog = json.loads(camp["progression_json"])
        self.assertEqual(camp["etat"], "arretee")
        self.assertEqual(camp["arret_demande"], 1)
        self.assertEqual({pf: p["etat"] for pf, p in prog.items()}, {"ain": "termine", "aws": "termine", "emp": "non_lance"})
        self.assertEqual(self.vus["emp"], [])
        # une campagne encore demandée peut être annulée depuis l'interface
        self.demander(c)
        cid2 = self.campagnes()[-1]["id"]
        c.post(f"/campagnes/{cid2}/arreter", data={"csrf": csrf_de(c.get("/").text), "retour": "/"}, follow_redirects=False)
        self.assertEqual(self.campagnes()[-1]["etat"], "annulee")
        self.assertIsNone(self.orch.campagne_en_cours())
        self.executer_lanceur()
        self.assertIn("aucune campagne demandée", self.sortie_lanceur)

    def test_nouveau_processus_web_ne_touche_pas_une_campagne_du_lanceur(self):
        app = self.app("cron")
        c = self.client(app)
        self.demander(c)
        cid = self.campagnes()[-1]["id"]
        cnx = sqlite3.connect(self.cfg.db)
        cnx.execute("UPDATE campagnes SET etat='en_cours' WHERE id=?", (cid,))       # le lanceur (autre processus) l'exécute
        cnx.commit()
        cnx.close()
        app2 = self.creer_app(self.cfg, Orchestrateur(self.cfg, self.desc))          # « nouveau processus Passenger »
        with TestClient(app2):                                                        # lifespan → demarrage(role=web)
            pass
        self.assertEqual(self.campagnes()[-1]["etat"], "en_cours")                    # intacte
        # en mode thread (local), le démarrage marque bien une campagne orpheline comme interrompue (comportement historique)
        self.cfg.lanceur = "thread"
        with TestClient(self.creer_app(self.cfg, Orchestrateur(self.cfg, self.desc))):
            pass
        self.assertEqual(self.campagnes()[-1]["etat"], "interrompue")
        # et le lanceur (rôle lanceur, sous verrou) traite lui-même une campagne orpheline avant d'en prendre une autre
        self.cfg.lanceur = "cron"
        cnx = sqlite3.connect(self.cfg.db)
        cnx.execute("UPDATE campagnes SET etat='en_cours' WHERE id=?", (cid,))
        cnx.commit()
        cnx.close()
        self.executer_lanceur()
        self.assertEqual(self.campagnes()[-1]["etat"], "interrompue")

    def test_coffre_indisponible_ou_entreprise_absente_campagne_echouee_sans_secret(self):
        app = self.app("cron")
        c = self.client(app)
        self.demander(c)
        cid = self.campagnes()[-1]["id"]
        cnx = sqlite3.connect(self.cfg.db)
        cnx.execute("UPDATE campagnes SET entreprise_id=NULL WHERE id=?", (cid,))    # campagne sans entreprise (donnée corrompue)
        cnx.commit()
        cnx.close()
        self.executer_lanceur()
        camp = self.campagnes()[-1]
        self.assertEqual(camp["etat"], "echouee")
        self.assertIn("sans entreprise", camp["message"])
        self.assertEqual(self.vus, {"aws": [], "emp": []})
        # coffre indisponible côté lanceur (clé absente) avec compte chiffré → échouée, message d'administration, aucun secret
        self.demander(c)
        self.cfg.cle_coffre = ""
        self.executer_lanceur()
        camp = self.campagnes()[-1]
        self.assertEqual(camp["etat"], "echouee")
        self.assertIn("AO_CREDENTIALS_KEY", camp["message"])
        for v in SECRETS:
            self.assertNotIn(v, camp["message"])


# =============================================================================================================
@unittest.skipIf(TestClient is None, "dépendances Web non installées")
class TestPassenger(unittest.TestCase):
    def _environ(self, chemin: str, methode: str = "GET") -> dict:
        return {"REQUEST_METHOD": methode, "PATH_INFO": chemin, "QUERY_STRING": "", "SERVER_NAME": "ao.test.invalid", "SERVER_PORT": "443",
                "SERVER_PROTOCOL": "HTTP/1.1", "wsgi.version": (1, 0), "wsgi.url_scheme": "https", "wsgi.input": io.BytesIO(b""),
                "wsgi.errors": io.StringIO(), "wsgi.multithread": False, "wsgi.multiprocess": True, "wsgi.run_once": False,
                "HTTP_HOST": "ao.test.invalid"}

    def _appeler(self, application, chemin: str):
        statut, entetes = [], []

        def start_response(s, h, exc_info=None):
            statut.append(s); entetes.extend(h)
        corps = b"".join(application(self._environ(chemin), start_response))
        return statut[0], dict((k.lower(), v) for k, v in entetes), corps

    def test_callable_passenger(self):
        cfg = config_temporaire()
        cfg.lanceur = "cron"
        compte_test(cfg, "admin@test.invalid", MDP_APP, "admin_site", "Entreprise test")
        env = {"AO_APP_DB": str(cfg.db), "AO_APP_CENTRAL": str(cfg.central), "AO_APP_SECRET": "x" * 40, "AO_APP_LANCEUR": "cron",
               "AO_APP_SORTIES": str(cfg.sorties), "AO_APP_LOGS": str(cfg.logs)}
        sauvegarde = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            sys.modules.pop("passenger_wsgi", None)
            if str(RACINE) not in sys.path:
                sys.path.insert(0, str(RACINE))
            module = importlib.import_module("passenger_wsgi")           # construit `application` avec la configuration temporaire (env)
            self.assertTrue(callable(module.application))
            self.assertIsInstance(module.application, a2wsgi.ASGIMiddleware)
            s, h, corps = self._appeler(module.application, "/sante")
            self.assertTrue(s.startswith("200"))
            self.assertEqual(json.loads(corps)["ok"], True)
            s, h, corps = self._appeler(module.application, "/")            # page protégée → redirection connexion (session vide)
            self.assertTrue(s.startswith("303"))
            self.assertEqual(h["location"], "/connexion?suivant=/")
            s, h, corps = self._appeler(module.application, "/connexion")
            self.assertTrue(s.startswith("200"))
            self.assertIn(b'name="csrf"', corps)
            # construction explicite avec une Config injectée (sans variables d'environnement)
            app2 = module.construire_application(cfg)
            self.assertTrue(self._appeler(app2, "/sante")[0].startswith("200"))
        finally:
            for k, v in sauvegarde.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            sys.modules.pop("passenger_wsgi", None)
        self.assertFalse((RACINE / "donnees" / "central_test.sqlite").exists())         # rien créé dans le projet réel


if __name__ == "__main__":
    unittest.main()
