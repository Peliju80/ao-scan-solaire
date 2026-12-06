"""Page « Mon compte → Mes plateformes » (19/09/2026) — HORS LIGNE : base centrale temporaire, clé Fernet en mémoire, identifiants fictifs.
Aucune connexion aux plateformes, aucun test réseau ; le bouton de recherche reste en mode historique."""
from __future__ import annotations

import re
import sqlite3
import unittest

try:
    from fastapi.testclient import TestClient
    from cryptography.fernet import Fernet
except ImportError:                      # pragma: no cover
    TestClient = None

from ao_app.services.coffre import Coffre, generer_cle
from ao_app.services.entreprises import Central
from ao_app.services.orchestrateur import Orchestrateur

from .util_app import compte_test, config_temporaire, descripteur_simule, jeu_standard, resultat

PROFIL = "carrelage-faiences-sols-chapes"
MDP_APP = "motdepasse-test"
AWS_A = ("aws-a@test.invalid", "mot-de-passe-aws-A-fictif")
AWS_A2 = ("aws-a2@test.invalid", "mot-de-passe-aws-A2-fictif")
EMP_A = ("emp-a@test.invalid", "mot-de-passe-emp-A-fictif")
AWS_B = ("aws-b@test.invalid", "mot-de-passe-aws-B-fictif")
SECRETS = AWS_A + AWS_A2 + EMP_A + AWS_B


def csrf_de(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


@unittest.skipIf(TestClient is None, "fastapi / httpx / cryptography non installés")
class Base(unittest.TestCase):
    def setUp(self):
        from ao_app.web.app import creer_app
        self.cfg = config_temporaire()
        self.cfg.cle_coffre = generer_cle()                          # clé TEMPORAIRE en mémoire
        jeu = jeu_standard()
        desc = {code: descripteur_simule(code, (lambda c: (lambda p, cl, s: resultat(c, jeu[c])))(code)) for code in jeu}
        self.cfg.ordre_plateformes = list(desc)
        self.orch = Orchestrateur(self.cfg, desc)
        self.central = Central(self.cfg.central)
        self.ent_a, self.admin_a = compte_test(self.cfg, "admin-a@test.invalid", MDP_APP, "admin_site", "Entreprise A")
        _, self.gerant_a = compte_test(self.cfg, "gerant-a@test.invalid", MDP_APP, "gerant", "Entreprise A")
        _, self.membre_a = compte_test(self.cfg, "membre-a@test.invalid", MDP_APP, "membre", "Entreprise A")
        self.ent_b, self.admin_b = compte_test(self.cfg, "admin-b@test.invalid", MDP_APP, "admin_site", "Entreprise B")
        self.coffre = Coffre(self.cfg.central, self.cfg.cle_coffre)
        self.app = creer_app(self.cfg, self.orch)

    def client(self, email: str) -> "TestClient":
        c = TestClient(self.app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        r = c.get("/connexion")
        r = c.post("/connexion", data={"email": email, "mot_de_passe": MDP_APP, "csrf": csrf_de(r.text), "suivant": "/"}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        return c

    def csrf(self, c) -> str:
        return csrf_de(c.get("/compte/plateformes").text)

    def enregistrer(self, c, code: str, login: str = "", mdp: str = "", extra: dict | None = None):
        r = c.post(f"/compte/plateformes/{code}", data={"login": login, "mot_de_passe": mdp, "csrf": self.csrf(c), **(extra or {})}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        return r.text

    def assert_sans_secret(self, texte: str):
        for v in SECRETS:
            self.assertNotIn(v, texte)

    def brut(self) -> bytes:
        cnx = sqlite3.connect(self.cfg.central)
        cnx.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        cnx.close()
        return self.cfg.central.read_bytes()


# =============================================================================================================
class TestAffichage(Base):
    def test_entreprise_dans_la_barre_et_le_profil(self):
        c = self.client("admin-a@test.invalid")
        for chemin in ("/", "/ao", f"/profil/{PROFIL}", "/compte/plateformes"):
            html = c.get(chemin).text
            self.assertIn("Entreprise A", html, chemin)
            self.assertIn("Mon compte", html)
        self.assertNotIn("Entreprise B", c.get("/").text)
        # le nom vient de la base centrale : renommée → affichée à la requête suivante (revalidation en base)
        cnx = sqlite3.connect(self.cfg.central)
        cnx.execute("UPDATE entreprises SET nom='Entreprise A renommée' WHERE id=?", (self.ent_a,))
        cnx.commit()
        cnx.close()
        self.assertIn("Entreprise A renommée", c.get("/").text)

    def test_cinq_plateformes_et_etats(self):
        c = self.client("admin-a@test.invalid")
        html = c.get("/compte/plateformes").text
        for nom in ("AWS Solutions", "e-marchespublics", "Marchés publics de l&#39;Ain", "PLACE", "Achatpublic"):   # apostrophe échappée par Jinja
            self.assertIn(nom, html)
        self.assertEqual(html.count('<span class="badge neutre">Aucun compte nécessaire</span>'), 3)   # badge + note par plateforme publique
        self.assertEqual(html.count("Non configuré"), 2)
        self.assertIn("Compte nécessaire", html)
        self.assertIn("Compte facultatif", html)
        self.assertEqual(c.get("/compte", follow_redirects=False).headers["location"], "/compte/plateformes")
        self.assertEqual(c.get("/compte/plateformes/place").status_code, 200)         # pas de formulaire pour une plateforme publique
        self.assertIn("introuvable", c.get("/compte/plateformes/place").text.lower())


# =============================================================================================================
class TestEnregistrement(Base):
    def test_aws_et_emp_configures_sans_secret_dans_le_html(self):
        c = self.client("admin-a@test.invalid")
        html = self.enregistrer(c, "aws", *AWS_A)
        self.assertIn("compte enregistré", html)
        self.assertIn("Configuré", html)
        self.assertIn("a***@t***.invalid", html)
        self.assert_sans_secret(html)
        self.enregistrer(c, "emp", *EMP_A)
        self.assertEqual(self.coffre.lire_pour_connexion(self.ent_a, "aws"), AWS_A)
        self.assertEqual(self.coffre.lire_pour_connexion(self.ent_a, "emp"), EMP_A)
        e = self.coffre.etat(self.ent_a, "aws")
        self.assertEqual((e["configure"], e["login_masque"], e["modifie_par_utilisateur_id"]), (True, "a***@t***.invalid", self.admin_a))
        # formulaire de modification : aucun value= rempli, mot de passe jamais présent
        form = c.get("/compte/plateformes/aws").text
        self.assert_sans_secret(form)
        self.assertIn('name="mot_de_passe" value=""', form)
        self.assertIn('name="login" value=""', form)
        self.assertIn("Compte configuré", form)
        # aucune valeur claire dans le fichier
        brut = self.brut()
        for v in SECRETS:
            self.assertNotIn(v.encode(), brut)
        self.assertNotIn(self.cfg.cle_coffre.encode(), brut)

    def test_modification_partielle(self):
        c = self.client("admin-a@test.invalid")
        self.enregistrer(c, "aws", *AWS_A)
        # login seul
        self.assertIn("mis à jour", self.enregistrer(c, "aws", login=AWS_A2[0]))
        self.assertEqual(self.coffre.lire_pour_connexion(self.ent_a, "aws"), (AWS_A2[0], AWS_A[1]))
        # mot de passe seul
        self.assertIn("mis à jour", self.enregistrer(c, "aws", mdp=AWS_A2[1]))
        self.assertEqual(self.coffre.lire_pour_connexion(self.ent_a, "aws"), AWS_A2)
        # champs vides = conservation
        self.assertIn("aucune modification", self.enregistrer(c, "aws"))
        self.assertEqual(self.coffre.lire_pour_connexion(self.ent_a, "aws"), AWS_A2)
        # nouveau compte incomplet refusé
        self.assertIn("requis", self.enregistrer(c, "emp", login=EMP_A[0]))
        self.assertFalse(self.coffre.etat(self.ent_a, "emp")["configure"])

    def test_entreprise_id_falsifie_ignore_et_isolation_a_b(self):
        ca = self.client("admin-a@test.invalid")
        self.enregistrer(ca, "aws", *AWS_A, extra={"entreprise_id": str(self.ent_b)})     # champ falsifié : ignoré
        self.assertTrue(self.coffre.etat(self.ent_a, "aws")["configure"])
        self.assertFalse(self.coffre.etat(self.ent_b, "aws")["configure"])
        cb = self.client("admin-b@test.invalid")
        html = cb.get("/compte/plateformes").text
        self.assertIn("Entreprise B", html)
        self.assertNotIn("a***@t***.invalid", html)                                          # B ne voit pas l'état de A
        self.assertEqual(html.count("Non configuré"), 2)
        # B « supprime » AWS : rien chez A, message « aucun compte » chez B
        r = cb.post("/compte/plateformes/aws/supprimer", data={"csrf": self.csrf(cb), "confirmer": "1", "entreprise_id": str(self.ent_a)}, follow_redirects=True)
        self.assertIn("aucun compte enregistré", r.text)
        self.assertTrue(self.coffre.etat(self.ent_a, "aws")["configure"])
        # B configure le sien : indépendant
        self.enregistrer(cb, "aws", *AWS_B)
        self.assertEqual(self.coffre.lire_pour_connexion(self.ent_b, "aws"), AWS_B)
        self.assertEqual(self.coffre.lire_pour_connexion(self.ent_a, "aws"), AWS_A)
        # aucun secret dans la base métier ni dans les diagnostics
        self.assert_sans_secret(str(self.brut()))

    def test_suppression_en_deux_temps(self):
        c = self.client("admin-a@test.invalid")
        self.enregistrer(c, "aws", *AWS_A)
        r = c.post("/compte/plateformes/aws/supprimer", data={"csrf": self.csrf(c)})
        self.assertEqual(r.status_code, 200)
        self.assertIn("Retirer les identifiants", r.text)                                    # confirmation, rien supprimé
        self.assertTrue(self.coffre.etat(self.ent_a, "aws")["configure"])
        r = c.post("/compte/plateformes/aws/supprimer", data={"csrf": self.csrf(c), "confirmer": "1"}, follow_redirects=True)
        self.assertIn("identifiants retirés", r.text)
        self.assertFalse(self.coffre.etat(self.ent_a, "aws")["configure"])
        cnx = sqlite3.connect(self.cfg.central)
        self.assertEqual(cnx.execute("SELECT count(*) FROM comptes_plateformes").fetchone()[0], 0)
        self.assertEqual(cnx.execute("SELECT count(*) FROM entreprises").fetchone()[0], 2)     # rien d'autre touché
        cnx.close()

    def test_csrf(self):
        c = self.client("admin-a@test.invalid")
        r = c.post("/compte/plateformes/aws", data={"login": AWS_A[0], "mot_de_passe": AWS_A[1], "csrf": "faux"}, follow_redirects=True)
        self.assertIn("Formulaire expiré", r.text)
        self.assertFalse(self.coffre.etat(self.ent_a, "aws")["configure"])
        self.enregistrer(c, "aws", *AWS_A)
        r = c.post("/compte/plateformes/aws/supprimer", data={"csrf": "faux", "confirmer": "1"}, follow_redirects=True)
        self.assertIn("Formulaire expiré", r.text)
        self.assertTrue(self.coffre.etat(self.ent_a, "aws")["configure"])

    def test_validation_neutre_sans_echo(self):
        """Une requête invalide (ex. identifiant de campagne non numérique) ne renvoie jamais le 422 détaillé de FastAPI."""
        c = self.client("admin-a@test.invalid")
        r = c.get("/campagnes/abc")
        self.assertEqual(r.status_code, 400)
        self.assertNotIn("abc", r.text)
        self.assertEqual(c.get("/api/campagnes/abc").status_code, 400)


# =============================================================================================================
class TestDroits(Base):
    def test_membre_lecture_seule(self):
        ca = self.client("admin-a@test.invalid")
        self.enregistrer(ca, "aws", *AWS_A)
        cm = self.client("membre-a@test.invalid")
        html = cm.get("/compte/plateformes").text
        self.assertIn("Configuré", html)
        self.assertIn("a***@t***.invalid", html)
        self.assertIn("lecture seule", html)
        self.assertNotIn('href="/compte/plateformes/aws"', html)
        r = cm.get("/compte/plateformes/aws", follow_redirects=True)
        self.assertIn("ne permet pas", r.text)
        r = cm.post("/compte/plateformes/aws", data={"login": AWS_B[0], "mot_de_passe": AWS_B[1], "csrf": self.csrf(cm)}, follow_redirects=True)
        self.assertIn("ne permet pas", r.text)
        r = cm.post("/compte/plateformes/aws/supprimer", data={"csrf": self.csrf(cm), "confirmer": "1"}, follow_redirects=True)
        self.assertIn("ne permet pas", r.text)
        self.assertEqual(self.coffre.lire_pour_connexion(self.ent_a, "aws"), AWS_A)

    def test_gerant_et_admin_modifient(self):
        cg = self.client("gerant-a@test.invalid")
        self.assertIn("compte enregistré", self.enregistrer(cg, "emp", *EMP_A))
        self.assertEqual(self.coffre.etat(self.ent_a, "emp")["modifie_par_utilisateur_id"], self.gerant_a)
        ca = self.client("admin-a@test.invalid")
        self.assertIn("mis à jour", self.enregistrer(ca, "emp", mdp=AWS_A2[1]))
        self.assertEqual(self.coffre.lire_pour_connexion(self.ent_a, "emp"), (EMP_A[0], AWS_A2[1]))


# =============================================================================================================
class TestSansCle(Base):
    def test_erreur_neutre_et_aucun_enregistrement(self):
        from ao_app.web.app import creer_app
        self.cfg.cle_coffre = ""
        self.app = creer_app(self.cfg, self.orch)
        c = self.client("admin-a@test.invalid")
        html = c.get("/compte/plateformes").text
        self.assertIn("Coffre indisponible", html)
        self.assertIn("AO_CREDENTIALS_KEY", html)
        self.assertIn("Non configuré", html)                                                  # l'état reste lisible sans clé
        r = self.enregistrer(c, "aws", *AWS_A)
        self.assertIn("aucun identifiant n&#39;a été enregistré", r)
        self.assert_sans_secret(r)
        cnx = sqlite3.connect(self.cfg.central)
        self.assertEqual(cnx.execute("SELECT count(*) FROM comptes_plateformes").fetchone()[0], 0)
        cnx.close()
        self.assert_sans_secret(str(self.brut()))
        self.cfg.cle_coffre = "pas-une-cle"
        self.app = creer_app(self.cfg, self.orch)
        c = self.client("admin-a@test.invalid")
        html = c.get("/compte/plateformes").text
        self.assertIn("Coffre indisponible", html)
        self.assertNotIn("pas-une-cle", html)


# =============================================================================================================
class TestRechercheAvecCoffre(Base):
    def test_bouton_utilise_le_coffre_de_l_entreprise(self):
        """Depuis le branchement (19/09/2026) : [LANCER LA RECHERCHE] → contexte explicite de l'entreprise de la session (coffre)."""
        c = self.client("admin-a@test.invalid")
        self.enregistrer(c, "aws", *AWS_A)
        self.enregistrer(c, "emp", *EMP_A)
        r = c.get("/")
        r = c.post("/campagnes", data={"profil": PROFIL, "csrf": csrf_de(r.text)}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.orch.attendre(10)
        cnx = sqlite3.connect(self.cfg.db)
        try:
            messages = [m[0] for m in cnx.execute("SELECT message FROM evenements")]
            dump = "\n".join(str(tuple(x)) for x in cnx.execute("SELECT progression_json, message FROM campagnes")) + "\n".join(messages)
        finally:
            cnx.close()
        self.assertTrue(any("contexte explicite, comptes fournis : aws (coffre), emp (coffre)" in m for m in messages))
        self.assertFalse(any("mode par défaut" in m for m in messages))
        self.assert_sans_secret(dump)
        self.assertIn("coffre entreprise", dump)                                    # progression_json : libellé seulement


if __name__ == "__main__":
    unittest.main()
