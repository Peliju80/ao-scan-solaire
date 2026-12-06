"""« Tester la connexion » (Mes plateformes, 20/09/2026) — HORS LIGNE : sessions HTTP simulées (Keycloak, espace privé EMP), coffre et
base centrale temporaires, identifiants fictifs. Aucun accès réseau, aucun identifiant réel."""
from __future__ import annotations

import io
import logging
import re
import sqlite3
import unittest
from unittest import mock

try:
    from fastapi.testclient import TestClient
    from cryptography.fernet import Fernet
except ImportError:                      # pragma: no cover
    TestClient = None

import requests

from ao_app.services import test_connexion as tc
from ao_app.services.coffre import Coffre, generer_cle
from ao_app.services.entreprises import Central
from ao_app.services.orchestrateur import Orchestrateur
from ao_app.services.redaction import nombre_valeurs_injectees
from ao_collecte.aws.plateforme import PLATEFORME_AWS
from ao_collecte.emp.plateforme import PLATEFORME_EMP

from .util_app import compte_test, config_temporaire, descripteur_simule, jeu_standard, resultat

MDP_APP = "motdepasse-test"
AWS_A = ("aws-a@test.invalid", "mot-de-passe-aws-A-fictif")
EMP_A = ("emp-a@test.invalid", "mot-de-passe-emp-A-fictif")
SECRETS = AWS_A + EMP_A


class Rep:
    def __init__(self, texte="", json_=None, status=200, url=""):
        self._json = json_
        self.text = texte
        self.content = texte.encode("utf-8")
        self.headers = {"content-type": "application/json" if json_ is not None else "text/html; charset=UTF-8"}
        self.status_code = status
        self.encoding = "utf-8"
        self.url = url
        self.history = []

    def json(self):
        if self._json is None:
            raise ValueError
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class SessionKeycloak:
    """Point token simulé : ``mode`` = ok | refuse | reseau | bizarre. Enregistre le login reçu (jamais le mot de passe)."""

    def __init__(self, mode="ok"):
        self.mode, self.headers, self.logins = mode, {}, []

    def post(self, url, data=None, timeout=None):
        assert url == PLATEFORME_AWS.url_token()
        self.logins.append(data.get("username"))
        if self.mode == "reseau":
            raise requests.ConnectionError("simulé")
        if self.mode == "refuse":
            return Rep(json_={"error": "invalid_grant", "error_description": "Invalid user credentials"}, status=401)
        if self.mode == "bizarre":
            return Rep("<html>maintenance</html>", status=200)
        return Rep(json_={"access_token": "FIXTURE-ACCES-NON-REEL", "refresh_token": "FIXTURE-REFRESH-NON-REEL", "expires_in": 300, "refresh_expires_in": 1800})

    def close(self):
        pass


PAGE_CONNEXION = ('<html><body><form id="signin" method="post"><input type="hidden" name="jeton" value="x"><input name="login" value="">'
                  '<input name="pwd" type="password" value=""><button>OK</button></form></body></html>')


def session_emp(mode="ok"):
    """Espace privé simulé via ``requests.Session.request`` : GET page de connexion, POST formulaire → Bienvenue / refus / CAPTCHA."""
    posts = []

    def request(methode, url, timeout=None, **kw):
        if methode == "GET" and url.startswith(PLATEFORME_EMP.url_connexion()):
            return Rep(PAGE_CONNEXION, url=url)
        if methode == "POST":
            posts.append({k: (v.decode("iso-8859-15") if k != "pwd" else "***") for k, v in kw.get("data", {}).items()})
            if mode == "reseau":
                raise requests.ConnectionError("simulé")
            if mode == "captcha":
                return Rep("<html><body>merci de confirmer que vous n'êtes pas un robot <div class='g-recaptcha'></div></body></html>", url=url)
            if mode == "refuse":
                return Rep(PAGE_CONNEXION + "<p>Identifiants incorrects</p>", url=url)
            return Rep("<html><body>Bienvenue [NOM MASQUÉ] <a href='index.php?rub=alertes_recues'>Mes alertes reçues</a></body></html>", url=url)
        raise AssertionError("URL simulée inattendue : " + url)
    return request, posts


@unittest.skipIf(TestClient is None, "dépendances non installées")
class Base(unittest.TestCase):
    def setUp(self):
        self.cfg = config_temporaire()
        self.cfg.cle_coffre = generer_cle()
        self.ent, self.uid = compte_test(self.cfg, "gerant@test.invalid", MDP_APP, "gerant", "Entreprise test")
        _, self.membre = compte_test(self.cfg, "membre@test.invalid", MDP_APP, "membre", "Entreprise test")
        self.coffre = Coffre(self.cfg.central, self.cfg.cle_coffre)
        self.coffre.definir(self.ent, "aws", *AWS_A)
        self.coffre.definir(self.ent, "emp", *EMP_A)

    def assert_sans_secret(self, texte):
        for v in SECRETS:
            self.assertNotIn(v, texte)


class TestService(Base):
    def test_aws(self):
        t = tc.TesteurConnexion(delai_s=0)
        journal = io.StringIO()
        h = logging.StreamHandler(journal)
        logging.getLogger().addHandler(h)
        try:
            for mode, attendu in (("ok", "ok"), ("refuse", "refuse"), ("reseau", "erreur_reseau"), ("bizarre", "erreur")):
                s = SessionKeycloak(mode)
                with mock.patch.object(tc.requests, "Session", return_value=s):
                    r = t.tester(self.coffre, self.ent, "aws", timeout=5)
                self.assertEqual(r["resultat"], attendu, mode)
                self.assertEqual(r["message"], tc.LIBELLES[attendu])
                self.assertEqual(s.logins, [AWS_A[0]])                         # identifiants du coffre réellement utilisés
                e = self.coffre.etat(self.ent, "aws")
                self.assertEqual(e["dernier_test_resultat"], attendu)
                self.assertTrue(e["dernier_test_le"])
        finally:
            logging.getLogger().removeHandler(h)
        self.assert_sans_secret(journal.getvalue())
        self.assertEqual(nombre_valeurs_injectees(), 0)

    def test_emp(self):
        t = tc.TesteurConnexion(delai_s=0)
        for mode, attendu in (("ok", "ok"), ("refuse", "refuse"), ("captcha", "captcha"), ("reseau", "erreur_reseau")):
            requete, posts = session_emp(mode)
            with mock.patch.object(requests.Session, "request", side_effect=requete, autospec=False):
                r = t.tester(self.coffre, self.ent, "emp", timeout=5)
            self.assertEqual(r["resultat"], attendu, mode)
            self.assertEqual(posts[-1]["login"], EMP_A[0])                       # login du coffre envoyé, mot de passe masqué dans la trace
            self.assertEqual(self.coffre.etat(self.ent, "emp")["dernier_test_resultat"], attendu)
        self.assertEqual(nombre_valeurs_injectees(), 0)

    def test_limitation_et_compte_absent(self):
        t = tc.TesteurConnexion(delai_s=60)
        s = SessionKeycloak("ok")
        with mock.patch.object(tc.requests, "Session", return_value=s):
            self.assertEqual(t.tester(self.coffre, self.ent, "aws", timeout=5)["resultat"], "ok")
            r = t.tester(self.coffre, self.ent, "aws", timeout=5)
        self.assertIsNone(r["resultat"])
        self.assertIn("moins d'une minute", r["message"])
        self.assertEqual(len(s.logins), 1)                                          # second test non exécuté
        self.coffre.retirer(self.ent, "emp")
        r = tc.TesteurConnexion(delai_s=0).tester(self.coffre, self.ent, "emp", timeout=5)
        self.assertEqual((r["resultat"], r["message"]), (None, "Aucun compte enregistré pour cette plateforme."))
        with self.assertRaises(ValueError):
            t.tester(self.coffre, self.ent, "place")

    def test_exception_inattendue_jamais_vers_le_navigateur(self):
        t = tc.TesteurConnexion(testeurs={"aws": lambda fn, timeout: (_ for _ in ()).throw(RuntimeError(f"trace avec {fn()[1]}"))}, delai_s=0)
        journal = io.StringIO()
        h = logging.StreamHandler(journal)
        logging.getLogger("ao_app").addHandler(h)
        try:
            r = t.tester(self.coffre, self.ent, "aws")
        finally:
            logging.getLogger("ao_app").removeHandler(h)
        self.assertEqual(r["resultat"], "erreur")
        self.assert_sans_secret(r["message"] + journal.getvalue())                  # le mot de passe de l'exception est masqué (***)
        self.assertIn("***", journal.getvalue())


class TestRoute(Base):
    def setUp(self):
        super().setUp()
        from ao_app.web.app import creer_app
        jeu = jeu_standard()
        self.cfg.ordre_plateformes = ["ain"]
        self.orch = Orchestrateur(self.cfg, {"ain": descripteur_simule("ain", lambda p, c, s: resultat("ain", jeu["ain"]))})
        self.app = creer_app(self.cfg, self.orch)
        self.app.state.ctx.testeur = tc.TesteurConnexion(delai_s=0)

    def client(self, email="gerant@test.invalid"):
        c = TestClient(self.app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        r = c.get("/connexion")
        csrf = re.search(r'name="csrf" value="([^"]+)"', r.text).group(1)
        r = c.post("/connexion", data={"email": email, "mot_de_passe": MDP_APP, "csrf": csrf, "suivant": "/"}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        return c

    def csrf(self, c):
        return re.search(r'name="csrf" value="([^"]+)"', c.get("/compte/plateformes").text).group(1)

    def test_bouton_et_dernier_test(self):
        c = self.client()
        html = c.get("/compte/plateformes").text
        self.assertEqual(html.count(">Tester la connexion</button>"), 2)
        self.assertIn("Supprimer le compte", html)
        self.assertIn("Connexion non testée", html)
        self.assertNotIn("identifiants du fichier", html)                            # texte obsolète (.env) retiré
        self.assertIn("utilisent les comptes enregistrés ici", html)
        s = SessionKeycloak("ok")
        with mock.patch.object(tc.requests, "Session", return_value=s):
            r = c.post("/compte/plateformes/aws/tester", data={"csrf": self.csrf(c), "entreprise_id": "99"}, follow_redirects=True)
        self.assertIn("✓ Connexion réussie", r.text)
        self.assertIn("Dernier test :", r.text)
        self.assertIn("Connexion réussie", r.text)
        self.assertEqual(s.logins, [AWS_A[0]])                                        # entreprise de la session, champ falsifié ignoré
        self.assert_sans_secret(r.text)
        s = SessionKeycloak("refuse")
        with mock.patch.object(tc.requests, "Session", return_value=s):
            r = c.post("/compte/plateformes/aws/tester", data={"csrf": self.csrf(c)}, follow_redirects=True)
        self.assertIn("identifiants refusés", r.text)
        self.assertNotIn("invalid_grant", r.text)                                    # réponse technique jamais exposée
        self.assert_sans_secret(r.text)

    def test_csrf_role_campagne_et_plateforme_publique(self):
        c = self.client()
        r = c.post("/compte/plateformes/aws/tester", data={"csrf": "faux"}, follow_redirects=True)
        self.assertIn("Formulaire expiré", r.text)
        self.assertIsNone(self.coffre.etat(self.ent, "aws")["dernier_test_le"])
        self.assertIn("introuvable", c.post("/compte/plateformes/place/tester", data={"csrf": self.csrf(c)}).text.lower())
        cm = self.client("membre@test.invalid")
        r = cm.post("/compte/plateformes/aws/tester", data={"csrf": self.csrf(cm)}, follow_redirects=True)
        self.assertIn("ne permet pas", r.text)
        self.assertNotIn(">Tester la connexion</button>", cm.get("/compte/plateformes").text)
        # campagne active → refus du test
        self.orch.demander("carrelage-faiences-sols-chapes", entreprise_id=self.ent)
        r = c.post("/compte/plateformes/emp/tester", data={"csrf": self.csrf(c)}, follow_redirects=True)
        self.assertIn("test impossible pendant une campagne", r.text)
        self.assertIsNone(self.coffre.etat(self.ent, "emp")["dernier_test_le"])


if __name__ == "__main__":
    unittest.main()
