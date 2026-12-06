"""Branchement des campagnes Web sur le coffre de l'entreprise connectée (19/09/2026) — HORS LIGNE.

Chemin testé : session revalidée → entreprise_id → ``contexte_depuis_config`` (coffre serveur) → ``Orchestrateur.lancer(contexte=…)`` →
descripteurs. Plateformes « à compte » : descripteurs simulés qui appellent la fermeture reçue (AWS / EMP), plus, pour AWS, le **vrai**
descripteur (``client_aws`` + ``collecter_aws``) qui s'arrête à l'authentification avant toute requête quand le compte est absent.
Clé Fernet temporaire, identifiants fictifs, fonctions ``.env`` des connecteurs patchées pour lever si elles étaient appelées."""
from __future__ import annotations

import os
import re
import sqlite3
import unittest
from pathlib import Path
from unittest import mock

try:
    from fastapi.testclient import TestClient
    from cryptography.fernet import Fernet
except ImportError:                      # pragma: no cover
    TestClient = None

from ao_app.services import connecteurs as svc_connecteurs
from ao_app.services.coffre import Coffre, generer_cle
from ao_app.services.connecteurs import Descripteur, Execution
from ao_app.services.contexte_entreprise import CoffreIndisponible, contexte_depuis_config
from ao_app.services.entreprises import Central
from ao_app.services.orchestrateur import Orchestrateur
from ao_app.services.redaction import nombre_valeurs_injectees, oublier_valeurs
from ao_collecte.aws import auth as auth_mod
from ao_collecte.aws.auth import ErreurAuthentification
from ao_collecte.emp import prive as prive_mod
from ao_collecte.emp.prive import IdentifiantsAbsents

from .util_app import ClientSimule, compte_test, config_temporaire, consultation, descripteur_simule, jeu_standard, resultat

RACINE = Path(__file__).resolve().parents[1]
PROFIL = "carrelage-faiences-sols-chapes"
MDP_APP = "motdepasse-test"
AWS_A = ("aws-entreprise-a@test.invalid", "mot-de-passe-aws-A-fictif")
EMP_A = ("emp-entreprise-a@test.invalid", "mot-de-passe-emp-A-fictif")
AWS_B = ("aws-b@test.invalid", "mot-de-passe-aws-B-fictif")
ENV_AWS = ("env-aws@test.invalid", "mot-de-passe-env-aws-fictif")
ENV_EMP = ("env-emp@test.invalid", "mot-de-passe-env-emp-fictif")
SECRETS = AWS_A + EMP_A + AWS_B + ENV_AWS + ENV_EMP


def csrf_de(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


@unittest.skipIf(TestClient is None, "fastapi / httpx / cryptography non installés")
class Base(unittest.TestCase):
    VARS = (auth_mod.VAR_LOGIN, auth_mod.VAR_MDP, prive_mod.VAR_LOGIN, prive_mod.VAR_MDP)

    def setUp(self):
        from ao_app.web.app import creer_app
        # environnement : sentinelles .env (ne doivent JAMAIS être utilisées quand le coffre existe), vrai .env jamais lu
        self._env = {k: os.environ.get(k) for k in self.VARS}
        os.environ[auth_mod.VAR_LOGIN], os.environ[auth_mod.VAR_MDP] = ENV_AWS
        os.environ[prive_mod.VAR_LOGIN], os.environ[prive_mod.VAR_MDP] = ENV_EMP
        self._racines = (auth_mod.RACINE_PROJET, prive_mod.RACINE_PROJET)
        auth_mod.RACINE_PROJET = prive_mod.RACINE_PROJET = RACINE / "tests" / "aucun-dossier"
        self.environ_avant = dict(os.environ)
        oublier_valeurs()
        self.cfg = config_temporaire()
        self.cfg.cle_coffre = generer_cle()
        self.central = Central(self.cfg.central)
        self.ent_a, self.uid_a = compte_test(self.cfg, "gerant-a@test.invalid", MDP_APP, "gerant", "Entreprise pilote (test)")
        self.ent_b, self.uid_b = compte_test(self.cfg, "admin-b@test.invalid", MDP_APP, "admin_site", "Entreprise B (test)")
        self.coffre = Coffre(self.cfg.central, self.cfg.cle_coffre)
        self.vus: dict[str, list] = {"aws": [], "emp": []}
        jeu = jeu_standard()

        def a_compte(code):
            def executer(profil, client, suivi, contexte):
                fn = contexte.fermeture(code)
                ident = None
                if fn is not None:
                    try:
                        ident = fn()
                    except (ErreurAuthentification, IdentifiantsAbsents) as exc:
                        ident = type(exc).__name__
                self.vus[code].append(ident)
                stats = {"authentification": "OK" if isinstance(ident, tuple) else "KO"} if code == "aws" else \
                        {"compte": {"etat": "connecte" if isinstance(ident, tuple) else "desactive"}}
                return Execution(resultat(code, [consultation(code, 1, f"Carrelage {code}", lots=["Carrelage"])], stats=stats))
            return Descripteur(code, code.upper(), {"code": code, "nom": code, "base_url": "https://exemple.invalid"}, lambda contexte: ClientSimule(), executer)
        self.desc = {"ain": descripteur_simule("ain", lambda p, c, s: resultat("ain", jeu["ain"])), "aws": a_compte("aws"), "emp": a_compte("emp")}
        self.cfg.ordre_plateformes = ["ain", "aws", "emp"]
        self.orch = Orchestrateur(self.cfg, self.desc)
        self.app = creer_app(self.cfg, self.orch)

    def tearDown(self):
        self.assertEqual(dict(os.environ), self.environ_avant)
        auth_mod.RACINE_PROJET, prive_mod.RACINE_PROJET = self._racines
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        oublier_valeurs()

    def client(self, email: str) -> "TestClient":
        c = TestClient(self.app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        r = c.get("/connexion")
        r = c.post("/connexion", data={"email": email, "mot_de_passe": MDP_APP, "csrf": csrf_de(r.text), "suivant": "/"}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        return c

    def lancer(self, c, extra: dict | None = None) -> str:
        r = c.get("/")
        r = c.post("/campagnes", data={"profil": PROFIL, "csrf": csrf_de(r.text), **(extra or {})}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.orch.attendre(15)
        return r.text

    def base(self) -> tuple[int, list[str], str, int | None]:
        cnx = sqlite3.connect(self.cfg.db)
        try:
            cid = cnx.execute("SELECT max(id) FROM campagnes").fetchone()[0]
            messages = [m[0] for m in cnx.execute("SELECT message FROM evenements WHERE campagne_id=?", (cid,))]
            prog, uid = cnx.execute("SELECT progression_json, utilisateur_id FROM campagnes WHERE id=?", (cid,)).fetchone()
            return cid, messages, prog, uid
        finally:
            cnx.close()

    def assert_sans_secret(self, *textes: str):
        for t in textes:
            for v in SECRETS:
                self.assertNotIn(v, t)


# =============================================================================================================
class TestBranchement(Base):
    def test_entreprise_avec_coffre_aws_et_emp(self):
        self.coffre.definir(self.ent_a, "aws", *AWS_A)
        self.coffre.definir(self.ent_a, "emp", *EMP_A)
        c = self.client("gerant-a@test.invalid")
        with mock.patch.object(auth_mod, "identifiants", side_effect=AssertionError(".env AWS lu")), \
             mock.patch.object(prive_mod, "identifiants", side_effect=AssertionError(".env EMP lu")), \
             mock.patch.object(prive_mod, "identifiants_disponibles", side_effect=AssertionError(".env EMP consulté")):
            html = self.lancer(c, extra={"entreprise_id": str(self.ent_b), "utilisateur_id": "999"})      # champs falsifiés ignorés
        self.assertEqual(self.vus, {"aws": [AWS_A], "emp": [EMP_A]})
        cid, messages, prog, uid = self.base()
        self.assertEqual(uid, self.uid_a)                                                                  # compte central de la session
        self.assertTrue(any("comptes fournis : aws (coffre), emp (coffre)" in m for m in messages))
        self.assertIn('"compte": "coffre entreprise"', prog)
        self.assertIn('"connexion": "connecté"', prog)
        self.assertIn('"compte": "aucun compte nécessaire"', prog)                                   # Ain
        self.assertIn("AWS Solutions = coffre, e-marchespublics = coffre", html)
        page = c.get(f"/campagnes/{cid}").text
        self.assertIn("coffre entreprise", page)
        self.assertIn("Comptes plateformes", page)
        self.assert_sans_secret(html, page, prog, "\n".join(messages))
        self.assertEqual(nombre_valeurs_injectees(), 0)
        # les 5 plateformes / la base métier : comportement inchangé (scan enregistré, AO retenus)
        cnx = sqlite3.connect(self.cfg.db)
        self.assertEqual(cnx.execute("SELECT count(*) FROM scans WHERE campagne_id=?", (cid,)).fetchone()[0], 3)
        self.assertGreater(cnx.execute("SELECT count(*) FROM consultations WHERE profil_correspond=1").fetchone()[0], 0)
        cnx.close()

    def test_entreprise_a_puis_b_sans_fuite(self):
        self.coffre.definir(self.ent_a, "aws", *AWS_A)
        self.coffre.definir(self.ent_a, "emp", *EMP_A)
        self.coffre.definir(self.ent_b, "aws", *AWS_B)                # B : AWS seul
        ca = self.client("gerant-a@test.invalid")
        self.lancer(ca)
        cb = self.client("admin-b@test.invalid")
        with mock.patch.object(prive_mod, "identifiants", side_effect=AssertionError(".env EMP lu")):
            html_b = self.lancer(cb)
        self.assertEqual(self.vus["aws"], [AWS_A, AWS_B])
        self.assertEqual(self.vus["emp"], [EMP_A, None])              # B sans compte EMP : public, ni EMP_A ni .env
        _, messages, prog, uid = self.base()
        self.assertEqual(uid, self.uid_b)
        self.assertTrue(any("comptes fournis : aws (coffre) ; sans compte : emp (public)" in m for m in messages))
        self.assertIn('"compte": "public (sans compte)"', prog)
        self.assertIn("e-marchespublics = public", html_b)
        self.assert_sans_secret(html_b, prog, "\n".join(messages))

    def test_entreprise_b_sans_aws_erreur_claire_avec_vrai_descripteur(self):
        """Vrai descripteur AWS (``client_aws`` + ``collecter_aws``) : sans compte, l'authentification est refusée AVANT toute requête
        réseau (``CompteAbsent``), l'erreur est lisible et la campagne continue."""
        self.desc["aws"] = svc_connecteurs.DESCRIPTEURS["aws"]
        self.orch = Orchestrateur(self.cfg, self.desc)
        from ao_app.web.app import creer_app
        self.app = creer_app(self.cfg, self.orch)
        cb = self.client("admin-b@test.invalid")
        with mock.patch.object(auth_mod, "identifiants", side_effect=AssertionError(".env AWS lu")):
            html = self.lancer(cb)
        cid, messages, prog, _ = self.base()
        self.assertTrue(any("Compte AWS Solutions non configuré pour cette entreprise" in m for m in messages))
        self.assertIn('"compte": "compte absent"', prog)
        self.assertIn('"connexion": "échec d' + "'" + 'authentification"', prog)
        self.assertIn("AWS Solutions = absent", html)
        self.assertEqual(self.orch.etat(cid)["etat"], "terminee_avec_erreurs")
        self.assert_sans_secret(html, prog, "\n".join(messages))

    def test_coffre_indisponible_avec_compte_chiffre_refuse_la_campagne(self):
        self.coffre.definir(self.ent_a, "aws", *AWS_A)
        self.cfg.cle_coffre = ""                                      # clé absente côté serveur
        from ao_app.web.app import creer_app
        self.app = creer_app(self.cfg, self.orch)
        c = self.client("gerant-a@test.invalid")
        html = self.lancer(c)
        self.assertIn("coffre est indisponible", html)
        self.assertIn("AO_CREDENTIALS_KEY", html)
        self.assertEqual(self.vus, {"aws": [], "emp": []})
        cnx = sqlite3.connect(self.cfg.db)
        self.assertEqual(cnx.execute("SELECT count(*) FROM campagnes").fetchone()[0], 0)      # aucune campagne créée
        cnx.close()
        with self.assertRaises(CoffreIndisponible):
            contexte_depuis_config(self.ent_a, self.cfg)
        # clé invalide : même refus ; sans aucun compte chiffré (entreprise B) : campagne possible en absent / public
        self.cfg.cle_coffre = "pas-une-cle"
        with self.assertRaises(CoffreIndisponible):
            contexte_depuis_config(self.ent_a, self.cfg)
        cx = contexte_depuis_config(self.ent_b, self.cfg)
        self.assertEqual(cx.origines, {"aws": "absent", "emp": "public"})
        self.assert_sans_secret(html, repr(cx))

    def test_fallback_historique_reste_borne(self):
        """Entreprise autorisée par AO_APP_ENV_FALLBACK_ENTREPRISE et sans compte : fonctions historiques ; autre entreprise : jamais."""
        self.cfg.env_fallback_entreprise = str(self.ent_a)
        self.coffre.definir(self.ent_a, "aws", *AWS_A)                # coffre gagne pour AWS ; EMP absent → fallback .env
        ca = self.client("gerant-a@test.invalid")
        self.lancer(ca)
        self.assertEqual(self.vus, {"aws": [AWS_A], "emp": [ENV_EMP]})
        _, messages, prog, _ = self.base()
        self.assertTrue(any("aws (coffre), emp (env_historique)" in m for m in messages))
        self.assertIn("environnement / .env (mode historique)", prog)
        cb = self.client("admin-b@test.invalid")
        self.lancer(cb)
        self.assertEqual(self.vus["aws"][-1], None)
        self.assertEqual(self.vus["emp"][-1], None)
        self.assert_sans_secret(prog)


if __name__ == "__main__":
    unittest.main()
