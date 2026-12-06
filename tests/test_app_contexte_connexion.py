"""Phase 0 + Phase 1 (19/09/2026, préparation multi-entreprise) — tests hors ligne, aucun accès réseau, aucun identifiant réel.

- ``ContexteConnexion`` : mode par défaut / explicite, aucune valeur exposée ;
- AWS : ``AuthKeycloak(identifiants_fn=…)`` utilise la fermeture et jamais l'environnement ni ``.env`` ; défaut inchangé ;
- EMP : contexte explicite → ``client_prive`` injecté par le point existant de ``collecter_emp``, ou ``utiliser_compte=False``
  (aucun fallback ``.env`` involontaire) ; défaut inchangé ;
- orchestrateur : campagne A puis campagne B → chaque campagne ne voit que ses identifiants, ``os.environ`` jamais modifié,
  valeurs injectées masquées dans les diagnostics puis oubliées ;
- redaction : valeurs injectées masquées ;
- Web : un compte désactivé perd sa session à la requête suivante ;
- ``.gitignore`` : plus de motif générique susceptible d'ignorer un module source.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import sqlite3
import unittest
from pathlib import Path
from unittest import mock

try:
    from fastapi.testclient import TestClient
except ImportError:
    TestClient = None

from ao_app.services import connecteurs as svc_connecteurs
from ao_app.services.entreprises import Central
from ao_app.services.connecteurs import Descripteur, Execution, client_aws
from ao_app.services.contexte_connexion import CompteAbsent, ContexteConnexion, refus_compte_absent
from ao_app.services.orchestrateur import Orchestrateur
from ao_app.services.redaction import enregistrer_valeurs, nettoyer, nombre_valeurs_injectees, oublier_valeurs
from ao_collecte.aws import auth as auth_mod
from ao_collecte.aws.auth import AuthKeycloak, ErreurAuthentification
from ao_collecte.aws.plateforme import PLATEFORME_AWS
from ao_collecte.emp import collecte as emp_collecte
from ao_collecte.emp.collecte import CollecteurEmp, OptionsEmp
from ao_collecte.emp.plateforme import PLATEFORME_EMP
from ao_collecte.emp import prive as prive_mod
from ao_collecte.emp.prive import ClientEmpPrive
from ao_collecte.mpe.collecte import ResultatCollecte

from .util_app import ClientSimule, compte_test, config_temporaire, consultation, descripteur_simule, resultat

RACINE = Path(__file__).resolve().parents[1]
PROFIL = "carrelage-faiences-sols-chapes"

# identifiants FICTIFS (aucun compte réel) — suffisamment longs pour le masquage (≥ 4 caractères)
A = ("entreprise-a@test.invalid", "mot-de-passe-fictif-A")
B = ("entreprise-b@test.invalid", "mot-de-passe-fictif-B")
ENV = ("depuis-env@test.invalid", "mot-de-passe-env-fictif")


class SessionToken:
    """Session minimale pour ``AuthKeycloak`` : enregistre les données POST du point token (test uniquement)."""

    def __init__(self):
        self.headers = {}
        self.posts: list[dict] = []

    def post(self, url, data=None, timeout=None):
        assert url == PLATEFORME_AWS.url_token()
        self.posts.append(dict(data or {}))

        class R:
            status_code = 200

            def json(self_):
                return {"access_token": "FIXTURE-ACCES-NON-REEL", "refresh_token": "FIXTURE-REFRESH-NON-REEL", "expires_in": 300, "refresh_expires_in": 1800}
        return R()

    def close(self):
        pass


class EnvFictif(unittest.TestCase):
    """Variables d'environnement AWS fictives + ``.env`` jamais lu (RACINE_PROJET déplacée vers un dossier inexistant)."""

    def setUp(self):
        self._env = {k: os.environ.get(k) for k in (auth_mod.VAR_LOGIN, auth_mod.VAR_MDP, "EMP_LOGIN", "EMP_PASSWORD")}
        os.environ[auth_mod.VAR_LOGIN], os.environ[auth_mod.VAR_MDP] = ENV
        os.environ.pop("EMP_LOGIN", None)
        os.environ.pop("EMP_PASSWORD", None)
        self._racine_aws, self._racine_emp = auth_mod.RACINE_PROJET, prive_mod.RACINE_PROJET
        auth_mod.RACINE_PROJET = prive_mod.RACINE_PROJET = RACINE / "tests" / "aucun-dossier"
        oublier_valeurs()

    def tearDown(self):
        auth_mod.RACINE_PROJET, prive_mod.RACINE_PROJET = self._racine_aws, self._racine_emp
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        oublier_valeurs()


# =============================================================================================================
class TestContexte(unittest.TestCase):
    def test_defaut_et_explicite(self):
        d = ContexteConnexion.par_defaut()
        self.assertFalse(d.explicite)
        self.assertIsNone(d.fermeture("aws"))
        self.assertEqual(d.plateformes_avec_compte, [])
        e = ContexteConnexion.explicite_avec(aws=lambda: A, emp=None)
        self.assertTrue(e.explicite)
        self.assertTrue(e.a_compte("aws"))
        self.assertFalse(e.a_compte("emp"))
        self.assertIsNone(e.fermeture("emp"))
        self.assertEqual(e.fermeture("aws")(), A)
        with self.assertRaises(ValueError):
            ContexteConnexion.explicite_avec(place=lambda: A)

    def test_repr_sans_valeur(self):
        e = ContexteConnexion.explicite_avec(aws=lambda: A, emp=lambda: B)
        for texte in (repr(e), str(e)):
            self.assertIn("explicite", texte)
            for v in A + B:
                self.assertNotIn(v, texte)

    def test_enregistrement_au_moment_de_l_appel(self):
        vues: list[str] = []
        e = ContexteConnexion.explicite_avec(aws=lambda: A).avec_enregistrement(vues.extend)
        self.assertEqual(vues, [])                      # rien tant que la fermeture n'est pas appelée
        self.assertEqual(e.fermeture("aws")(), A)
        self.assertEqual(vues, list(A))
        self.assertIs(ContexteConnexion.par_defaut().avec_enregistrement(vues.extend).explicite, False)

    def test_refus_compte_absent(self):
        with self.assertRaises(CompteAbsent) as cm:
            refus_compte_absent("AWS Solutions")()
        self.assertIsInstance(cm.exception, ErreurAuthentification)
        self.assertIn(".env non consulté", str(cm.exception))


# =============================================================================================================
class TestInjectionAws(EnvFictif):
    def test_fermeture_utilisee_jamais_environnement(self):
        s = SessionToken()
        with mock.patch.object(auth_mod, "identifiants", side_effect=AssertionError("identifiants() module appelé")), \
             mock.patch.object(auth_mod, "charger_env", side_effect=AssertionError(".env lu")):
            a = AuthKeycloak(PLATEFORME_AWS, s, identifiants_fn=lambda: A)
            a.connecter()
        self.assertEqual((s.posts[-1]["username"], s.posts[-1]["password"]), A)
        self.assertNotIn(ENV[0], json.dumps(s.posts))
        self.assertNotIn(ENV[1], json.dumps(s.posts))
        self.assertTrue(a.connecte)
        self.assertNotIn(A[1], repr(a))
        self.assertEqual((os.environ[auth_mod.VAR_LOGIN], os.environ[auth_mod.VAR_MDP]), ENV)     # environnement intact

    def test_defaut_inchange(self):
        s = SessionToken()
        a = AuthKeycloak(PLATEFORME_AWS, s)
        self.assertIs(a._identifiants, auth_mod.identifiants)
        a.connecter()
        self.assertEqual((s.posts[-1]["username"], s.posts[-1]["password"]), ENV)

    def test_client_aws_par_contexte(self):
        c = client_aws(ContexteConnexion.par_defaut())
        self.assertIs(c.auth._identifiants, auth_mod.identifiants)               # défaut = .env par le connecteur
        c.fermer()
        c = client_aws(ContexteConnexion.explicite_avec(aws=lambda: B))
        self.assertEqual(c.auth._identifiants(), B)
        self.assertIs(c.auth.session, c.session)                                 # session partagée client / auth
        c.fermer()
        # explicite sans compte : refus explicite, le module identifiants() n'est jamais atteint
        c = client_aws(ContexteConnexion.explicite_avec(aws=None))
        with mock.patch.object(auth_mod, "identifiants", side_effect=AssertionError("identifiants() module appelé")):
            with self.assertRaises(ErreurAuthentification):
                c.auth.jeton()
        c.fermer()


# =============================================================================================================
class ClientPublicEmpSimule:
    """Client public EMP simulé (jamais ``type(...) is ClientEmp`` : le connecteur ne crée pas de client connecté implicite)."""

    def __init__(self):
        from ao_collecte.emp.client import CompteurQuota
        self.quota = CompteurQuota(PLATEFORME_EMP.quota_avis_par_scan)
        self.nb_requetes = 0


class TestInjectionEmp(EnvFictif):
    def _capturer(self, contexte):
        appels = []

        def faux_collecter_emp(profil, options=None, client=None, etat_precedent=None, client_prive=None):
            appels.append({"options": options, "client_prive": client_prive})
            return ResultatCollecte(plateforme="emp", collecte_le="2026-09-19T10:00:00+02:00", consultations=[])
        with mock.patch.object(svc_connecteurs.emp, "collecter_emp", faux_collecter_emp):
            svc_connecteurs.DESCRIPTEURS["emp"].executer(svc_connecteurs.emp.charger_profil_pilote(), ClientPublicEmpSimule(), None, contexte)
        return appels[0]

    def test_defaut_inchange(self):
        a = self._capturer(ContexteConnexion.par_defaut())
        self.assertIsNone(a["client_prive"])
        self.assertIsNone(a["options"].utiliser_compte)             # décidé par collecter_emp, comme avant

    def test_explicite_sans_compte_mode_public_sans_fallback(self):
        a = self._capturer(ContexteConnexion.explicite_avec(emp=None))
        self.assertIsNone(a["client_prive"])
        self.assertIs(a["options"].utiliser_compte, False)

    def test_explicite_avec_compte_client_prive_injecte(self):
        a = self._capturer(ContexteConnexion.explicite_avec(emp=lambda: B))
        self.assertIsInstance(a["client_prive"], ClientEmpPrive)
        self.assertEqual(a["client_prive"]._identifiants(), B)
        self.assertIsNone(a["options"].utiliser_compte)

    def test_collecteur_ne_lit_jamais_env_avec_contexte(self):
        """Au niveau du connecteur : ``utiliser_compte=False`` → aucun appel à ``identifiants_disponibles`` ; client privé injecté →
        idem (le point d'injection court-circuite la lecture .env)."""
        client = ClientPublicEmpSimule()
        with mock.patch.object(emp_collecte, "identifiants_disponibles", side_effect=AssertionError(".env consulté")):
            res = ResultatCollecte(plateforme="emp", collecte_le="x", consultations=[])
            self.assertIsNone(CollecteurEmp(PLATEFORME_EMP, client).\
                _preparer_compte(OptionsEmp(utiliser_compte=False), res))
            self.assertEqual(res.stats["compte"]["etat"], "desactive")

            class PriveSimule(ClientEmpPrive):
                def connecter(self_):
                    self_.connecte = True
                    self_.vus = self_._identifiants()
                    return True
            prive = PriveSimule(PLATEFORME_EMP, quota=client.quota, identifiants_fn=lambda: B)
            res = ResultatCollecte(plateforme="emp", collecte_le="x", consultations=[])
            out = CollecteurEmp(PLATEFORME_EMP, client, prive)._preparer_compte(OptionsEmp(utiliser_compte=True), res)
            self.assertIs(out, prive)
            self.assertEqual(prive.vus, B)
            self.assertEqual(res.stats["compte"]["etat"], "connecte")
        # et sans client privé ni utiliser_compte explicite, avec un client public simulé : jamais de client connecté implicite
        res = ResultatCollecte(plateforme="emp", collecte_le="x", consultations=[])
        self.assertIsNone(CollecteurEmp(PLATEFORME_EMP, client)._preparer_compte(OptionsEmp(utiliser_compte=True), res))
        self.assertEqual(res.stats["compte"]["etat"], "desactive_client_simule")


# =============================================================================================================
class TestRedactionInjectee(unittest.TestCase):
    def tearDown(self):
        oublier_valeurs()

    def test_masquage_puis_oubli(self):
        texte = f"échec connexion pour {A[0]} / {A[1]} sur https://exemple"
        enregistrer_valeurs(A)
        self.assertEqual(nombre_valeurs_injectees(), 2)
        t = nettoyer(texte)
        self.assertNotIn(A[0], t)
        self.assertNotIn(A[1], t)
        self.assertIn("https://exemple", t)
        oublier_valeurs()
        self.assertEqual(nombre_valeurs_injectees(), 0)
        self.assertIn(A[1], nettoyer(texte))          # plus masqué une fois oublié (le registre est bien temporaire)
        enregistrer_valeurs(("abc", None, 42))         # valeurs trop courtes / non textuelles ignorées
        self.assertEqual(nombre_valeurs_injectees(), 0)


# =============================================================================================================
class TestCampagnesAPuisB(EnvFictif):
    """Deux campagnes successives avec deux contextes : chaque plateforme « à compte » simulée appelle la fermeture reçue."""

    def setUp(self):
        super().setUp()
        self.cfg = config_temporaire()
        self.vus: dict[str, list] = {"aws": [], "emp": []}
        self.echouer_avec_secret = False
        compte_test(self.cfg, "proprietaire@test.invalid")

        def fabrique(code):
            def executer(profil, client, suivi, contexte):
                fn = contexte.fermeture(code)
                ident = fn() if fn else None
                self.vus[code].append(ident)
                if self.echouer_avec_secret and ident:
                    raise RuntimeError(f"refus pour {ident[0]} avec {ident[1]}")
                return Execution(resultat(code, [consultation(code, 1, f"Carrelage {code}", lots=["Carrelage"])]))
            return Descripteur(code, code.upper(), {"code": code, "nom": code, "base_url": "https://exemple.invalid"},
                               lambda contexte: ClientSimule(), executer)
        self.desc = {"aws": fabrique("aws"), "emp": fabrique("emp")}
        self.cfg.ordre_plateformes = ["aws", "emp"]
        self.orch = Orchestrateur(self.cfg, self.desc)

    def _campagne(self, contexte):
        cid = self.orch.lancer(PROFIL, contexte=contexte, attendre=True)
        return cid, self.orch.etat(cid)

    def _evenements(self, cid):
        cnx = sqlite3.connect(self.cfg.db)
        try:
            return [r[0] for r in cnx.execute("SELECT message FROM evenements WHERE campagne_id=? ORDER BY id", (cid,))]
        finally:
            cnx.close()

    def test_aucune_fuite_entre_a_et_b(self):
        env_avant = dict(os.environ)
        cid_a, etat_a = self._campagne(ContexteConnexion.explicite_avec(aws=lambda: A, emp=lambda: A))
        cid_b, etat_b = self._campagne(ContexteConnexion.explicite_avec(aws=lambda: B, emp=None))
        self.assertEqual(etat_a["etat"], "terminee")
        self.assertEqual(etat_b["etat"], "terminee")
        self.assertEqual(self.vus["aws"], [A, B])
        self.assertEqual(self.vus["emp"], [A, None])                 # B n'a pas de compte EMP : rien, et surtout pas A ni .env
        self.assertNotIn(ENV, self.vus["aws"])
        self.assertEqual(dict(os.environ), env_avant)                # os.environ jamais modifié
        self.assertEqual(nombre_valeurs_injectees(), 0)             # registre vidé après chaque campagne
        ev_a, ev_b = self._evenements(cid_a), self._evenements(cid_b)
        self.assertTrue(any("comptes fournis : aws, emp" in m for m in ev_a))
        self.assertTrue(any("comptes fournis : aws" in m and "emp" not in m.split("comptes fournis : ")[-1] for m in ev_b))
        for m in ev_a + ev_b:
            for v in A + B:
                self.assertNotIn(v, m)

    def test_defaut_ne_touche_a_rien(self):
        cid, etat = self._campagne(None)
        self.assertEqual(etat["etat"], "terminee")
        self.assertEqual(self.vus, {"aws": [None], "emp": [None]})  # aucune fermeture : les connecteurs (simulés ici) décident
        self.assertTrue(any("mode par défaut" in m for m in self._evenements(cid)))

    def test_secret_injecte_masque_dans_les_diagnostics(self):
        self.echouer_avec_secret = True
        cid, etat = self._campagne(ContexteConnexion.explicite_avec(aws=lambda: A, emp=lambda: B))
        self.assertEqual(etat["etat"], "echouee")
        cnx = sqlite3.connect(self.cfg.db)
        try:
            dump = "\n".join(str(r) for r in cnx.execute("SELECT message FROM evenements")) + \
                   "\n".join(str(r) for r in cnx.execute("SELECT progression_json, message, bilan_json FROM campagnes"))
        finally:
            cnx.close()
        self.assertIn("***", dump)
        for v in A + B:
            self.assertNotIn(v, dump)
        self.assertEqual(nombre_valeurs_injectees(), 0)


# =============================================================================================================
@unittest.skipIf(TestClient is None, "fastapi / httpx non installés (pip install -r requirements-web.txt)")
class TestRevalidationActif(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from ao_app.web.app import creer_app
        cls.cfg = config_temporaire()
        desc = {"ain": descripteur_simule("ain", lambda p, c, s: resultat("ain", []))}
        cls.cfg.ordre_plateformes = ["ain"]
        cls.orch = Orchestrateur(cls.cfg, desc)
        cls.central = Central(cls.cfg.central)
        _, cls.uid = compte_test(cls.cfg, "actif@test.invalid")
        cls.app = creer_app(cls.cfg, cls.orch)

    def _actif(self, valeur: int):
        self.central.definir_utilisateur_actif(self.uid, bool(valeur))

    def test_session_invalidee_des_la_desactivation(self):
        c = TestClient(self.app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        self.addCleanup(self._actif, 1)
        r = c.get("/connexion")
        csrf = re.search(r'name="csrf" value="([^"]+)"', r.text).group(1)
        r = c.post("/connexion", data={"email": "actif@test.invalid", "mot_de_passe": "motdepasse-test", "csrf": csrf, "suivant": "/"}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(c.get("/", follow_redirects=False).status_code, 200)
        self.assertEqual(c.get("/api/campagnes/en-cours").status_code, 200)
        self._actif(0)
        r = c.get("/", follow_redirects=False)
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/connexion?suivant=/"))
        self.assertEqual(c.get("/api/campagnes/en-cours").status_code, 401)
        self._actif(1)                                                   # réactivé : la session a été effacée, il faut se reconnecter
        self.assertEqual(c.get("/", follow_redirects=False).status_code, 303)
        self.assertIsNone(self.central.session_valide(None, 1))
        self.assertIsNone(self.central.session_valide(999999, 1))
        self.assertEqual(self.central.session_valide(self.uid, 1)["id"], self.uid)


# =============================================================================================================
class TestGitignore(unittest.TestCase):
    def test_motifs(self):
        lignes = [l.strip() for l in (RACINE / ".gitignore").read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
        for interdit in ("*credentials*", "*creds*", "*password*", "*identifiants*"):
            self.assertNotIn(interdit, lignes, f"motif générique {interdit} : ignorerait un module source ou un test")
        for requis in (".env", ".env.*", "!.env.example", "donnees/", "sorties/", "*.key", "*.session", "storage-state*", "secrets/"):
            self.assertIn(requis, lignes)
        motifs = [l for l in lignes if not l.startswith("!") and "/" not in l.rstrip("/")]

        def ignore(nom: str) -> bool:
            return any(fnmatch.fnmatch(nom, m) for m in motifs)
        for source in ("coffre.py", "comptes_plateformes.py", "identifiants_plateformes.py", "test_credentials.py", "contexte_connexion.py", "credentials_view.html"):
            self.assertFalse(ignore(source), f"{source} serait ignoré par Git")
        for donnee in (".env", ".env.local", "credentials.json", "identifiants.json", "cle.key", "session.session", "cookies.txt", "ao.sqlite"):
            self.assertTrue(ignore(donnee), f"{donnee} devrait être ignoré")
        self.assertIn("AO_CREDENTIALS_KEY=", (RACINE / ".env.example").read_text(encoding="utf-8"))
        self.assertIn("AO_APP_ENV_FALLBACK_ENTREPRISE=", (RACINE / ".env.example").read_text(encoding="utf-8"))
        for l in (RACINE / ".env.example").read_text(encoding="utf-8").splitlines():
            if "=" in l and not l.startswith("#"):
                self.assertEqual(l.split("=", 1)[1].strip(), "", f"{l.split('=')[0]} a une valeur dans .env.example")


if __name__ == "__main__":
    unittest.main()
