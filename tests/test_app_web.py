"""Routes Web : protection par session, connexion/CSRF/déconnexion, pages principales, lancement et arrêt d'une campagne
(orchestrateur avec connecteurs simulés — aucun accès réseau), API de progression."""
import re
import threading
import unittest

try:
    from fastapi.testclient import TestClient
except ImportError:                      # dépendances Web absentes : tests Web ignorés (le moteur reste testé)
    TestClient = None

from ao_app.services.orchestrateur import Orchestrateur

from .util_app import compte_test, config_temporaire, descripteur_simule, jeu_standard, resultat

PROFIL = "carrelage-faiences-sols-chapes"


def csrf_de(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


@unittest.skipIf(TestClient is None, "fastapi / httpx non installés (pip install -r requirements-web.txt)")
class TestWeb(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from ao_app.web.app import creer_app
        cls.cfg = config_temporaire()
        cls.jeu = jeu_standard()
        cls.barriere = threading.Event()
        cls.barriere.set()

        def fabrique(code):
            def f(p, c, s):
                cls.barriere.wait(10)
                return resultat(code, cls.jeu[code])
            return f
        desc = {code: descripteur_simule(code, fabrique(code)) for code in cls.jeu}
        cls.cfg.ordre_plateformes = list(desc)
        cls.orch = Orchestrateur(cls.cfg, desc)
        compte_test(cls.cfg)
        cls.app = creer_app(cls.cfg, cls.orch)

    def client(self, connecte=True) -> "TestClient":
        c = TestClient(self.app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        if connecte:
            r = c.get("/connexion")
            r = c.post("/connexion", data={"email": "test@exemple.fr", "mot_de_passe": "motdepasse-test", "csrf": csrf_de(r.text), "suivant": "/"}, follow_redirects=False)
            self.assertEqual(r.status_code, 303)
        return c

    def test_protection(self):
        c = self.client(connecte=False)
        r = c.get("/", follow_redirects=False)
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/connexion?suivant=/"))
        self.assertEqual(c.get("/ao", follow_redirects=False).status_code, 303)
        self.assertEqual(c.get("/api/campagnes/1").status_code, 401)
        self.assertEqual(c.get("/sante").status_code, 200)
        self.assertEqual(c.get("/connexion").status_code, 200)

    def test_connexion_csrf_et_echec(self):
        c = self.client(connecte=False)
        r = c.post("/connexion", data={"email": "test@exemple.fr", "mot_de_passe": "motdepasse-test", "csrf": "faux"})
        self.assertIn("expiré", r.text)
        r = c.get("/connexion")
        r = c.post("/connexion", data={"email": "test@exemple.fr", "mot_de_passe": "faux", "csrf": csrf_de(r.text)})
        self.assertIn("Identifiants invalides", r.text)
        self.assertNotIn("inconnu", r.text)
        r = c.post("/connexion", data={"email": "test@exemple.fr", "mot_de_passe": "motdepasse-test", "csrf": csrf_de(r.text), "suivant": "//evil"}, follow_redirects=False)
        self.assertEqual(r.headers["location"], "/")          # redirection ouverte refusée
        self.assertEqual(c.get("/", follow_redirects=False).status_code, 200)
        r = c.get("/")
        r = c.post("/deconnexion", data={"csrf": csrf_de(r.text)}, follow_redirects=False)
        self.assertEqual(c.get("/", follow_redirects=False).status_code, 303)

    def test_pages_et_campagne(self):
        c = self.client()
        r = c.get("/")
        self.assertIn("Profil pilote interne", r.text)
        self.assertIn("Lancer la recherche", r.text)
        for url in ("/ao", "/ao?etat=tous&inclure_non_retenus=1", "/campagnes", "/controle", "/controle?reference=x", f"/profil/{PROFIL}"):
            self.assertEqual(c.get(url).status_code, 200, url)
        self.assertIn("Introuvable", c.get("/ao/inconnue:0:x").text)
        # lancement d'une campagne (connecteurs simulés, bloqués par la barrière pour observer l'état « en cours »)
        self.barriere.clear()
        r = c.post("/campagnes", data={"profil": PROFIL, "csrf": csrf_de(r.text)}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        cid = self.orch.campagne_en_cours()
        self.assertIsNotNone(cid)
        import time
        for _ in range(50):                                  # le thread passe la 1re plateforme « en cours » (quelques ms)
            e = c.get(f"/api/campagnes/{cid}").json()
            if e["plateformes"][0]["etat"] == "en_cours":
                break
            time.sleep(0.05)
        self.assertTrue(e["en_cours"])
        self.assertEqual([p["etat"] for p in e["plateformes"]], ["en_cours", "en_attente", "en_attente"])
        self.assertEqual(e["plateformes"][0]["requetes"], 3)   # compteur lu en direct sur le client injecté
        self.assertEqual(c.get("/api/campagnes/en-cours").json()["campagne_id"], cid)
        r = c.get("/")
        self.assertIn('data-en-cours="1"', r.text)
        self.assertIn("Arrêter après la plateforme en cours", r.text)
        self.assertIn("disabled", r.text)                       # bouton de lancement grisé
        r2 = c.post("/campagnes", data={"profil": PROFIL, "csrf": csrf_de(r.text)}, follow_redirects=True)
        self.assertIn("Impossible", r2.text)                    # une seule campagne à la fois
        # arrêt propre : la 1re plateforme termine, les autres ne sont pas lancées
        r = c.post(f"/campagnes/{cid}/arreter", data={"csrf": csrf_de(r.text), "retour": "/"}, follow_redirects=False)
        self.barriere.set()
        self.orch.attendre(10)
        e = c.get(f"/api/campagnes/{cid}").json()
        self.assertEqual(e["etat"], "arretee")
        self.assertEqual([p["etat"] for p in e["plateformes"]], ["termine", "non_lance", "non_lance"])
        self.assertEqual(e["bilan"]["nouveaux"], 3)
        r = c.get(f"/campagnes/{cid}")
        self.assertIn("Non lancé", r.text)
        self.assertEqual(c.get(f"/campagnes/{cid}/rapport.json").json()["campagne"]["etat"], "arretee")
        r = c.get("/ao?etat=nouveaux")
        self.assertIn("ain:1:org", r.text)
        cle = re.search(r'href="/ao/(ain:1:org)"', r.text).group(1)
        r = c.get(f"/ao/{cle}")
        self.assertIn("Pourquoi cet AO est retenu", r.text)
        self.assertIn("Carrelage faïence", r.text)
        self.assertIn("NOUVEAU", r.text)
        r = c.get("/controle?reference=ain:1:org")
        self.assertIn("TROUVÉ", r.text)
        # deuxième campagne complète : rien n'est recréé
        r = c.get("/")
        c.post("/campagnes", data={"profil": PROFIL, "csrf": csrf_de(r.text)}, follow_redirects=False)
        self.orch.attendre(10)
        e = c.get(f"/api/campagnes/{cid + 1}").json()
        self.assertEqual(e["etat"], "terminee")
        self.assertEqual((e["bilan"]["nouveaux"], e["bilan"]["identiques"]), (3, 2))
        self.assertIn("Recherche terminée", c.get("/").text)


if __name__ == "__main__":
    unittest.main()
