"""Phase 3 (19/09/2026) — contexte de connexion d'UNE entreprise : coffre → fallback .env strictement borné → absent / public.

Hors ligne : base centrale temporaire, entreprises synthétiques, clé Fernet en mémoire, identifiants fictifs. Les variables
``AWS_SOLUTIONS_*`` / ``EMP_*`` du processus sont remplacées par des sentinelles pendant chaque test et restaurées ensuite ; le vrai
``.env`` n'est jamais lu (``RACINE_PROJET`` des connecteurs déplacée vers un dossier inexistant) ; ``os.environ`` est comparé avant / après.
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from cryptography.fernet import Fernet
except ImportError:                       # pragma: no cover
    Fernet = None

from ao_app.config import Config
from ao_app.services import connecteurs as svc_connecteurs
from ao_app.services.coffre import Coffre, generer_cle
from ao_app.services.connecteurs import Descripteur, Execution, client_aws
from ao_app.services.contexte_connexion import CompteAbsent, ContexteConnexion
from ao_app.services.contexte_entreprise import (ORIGINE_ABSENT, ORIGINE_COFFRE, ORIGINE_ENV, ORIGINE_PUBLIC, ConfigurationInvalide,
                                                 EntrepriseInconnue, contexte_pour_entreprise, entreprise_fallback)
from ao_app.services.entreprises import Central
from ao_app.services.orchestrateur import Orchestrateur
from ao_app.services.redaction import nombre_valeurs_injectees, oublier_valeurs
from ao_collecte.aws import auth as auth_mod
from ao_collecte.aws.auth import ErreurAuthentification
from ao_collecte.emp import prive as prive_mod
from ao_collecte.emp.prive import IdentifiantsAbsents
from ao_collecte.mpe.collecte import ResultatCollecte

from .util_app import ClientSimule, config_temporaire, consultation, resultat

RACINE = Path(__file__).resolve().parents[1]
PROFIL = "carrelage-faiences-sols-chapes"

# identifiants FICTIFS
AWS_1 = ("aws-1@test.invalid", "mot-de-passe-aws-1-fictif")
EMP_1 = ("emp-1@test.invalid", "mot-de-passe-emp-1-fictif")
AWS_2 = ("aws-2@test.invalid", "mot-de-passe-aws-2-fictif")
EMP_2 = ("emp-2@test.invalid", "mot-de-passe-emp-2-fictif")
ENV_AWS = ("env-aws@test.invalid", "mot-de-passe-env-aws-fictif")
ENV_EMP = ("env-emp@test.invalid", "mot-de-passe-env-emp-fictif")
TOUS = AWS_1 + EMP_1 + AWS_2 + EMP_2 + ENV_AWS + ENV_EMP


class ClientPublicEmpSimule:
    def __init__(self):
        from ao_collecte.emp.client import CompteurQuota
        from ao_collecte.emp.plateforme import PLATEFORME_EMP
        self.quota = CompteurQuota(PLATEFORME_EMP.quota_avis_par_scan)
        self.nb_requetes = 0


@unittest.skipIf(Fernet is None, "cryptography non installé (pip install -r requirements-web.txt)")
class Base(unittest.TestCase):
    VARS = (auth_mod.VAR_LOGIN, auth_mod.VAR_MDP, prive_mod.VAR_LOGIN, prive_mod.VAR_MDP)

    def setUp(self):
        self._env = {k: os.environ.get(k) for k in self.VARS}
        os.environ[auth_mod.VAR_LOGIN], os.environ[auth_mod.VAR_MDP] = ENV_AWS
        os.environ[prive_mod.VAR_LOGIN], os.environ[prive_mod.VAR_MDP] = ENV_EMP
        self._racines = (auth_mod.RACINE_PROJET, prive_mod.RACINE_PROJET)
        auth_mod.RACINE_PROJET = prive_mod.RACINE_PROJET = RACINE / "tests" / "aucun-dossier"
        self.environ_avant = dict(os.environ)
        self.racine = Path(tempfile.mkdtemp(prefix="ao_ctx_ent_"))
        self.central = Central(self.racine / "central.sqlite")
        self.coffre = Coffre(self.central.chemin, generer_cle())
        self.e1 = self.central.creer_entreprise("Entreprise 1")
        self.e2 = self.central.creer_entreprise("Entreprise 2")
        self.assertEqual((self.e1, self.e2), (1, 2))
        oublier_valeurs()

    def tearDown(self):
        self.assertEqual(dict(os.environ), self.environ_avant)          # K : os.environ identique avant / après chaque scénario
        auth_mod.RACINE_PROJET, prive_mod.RACINE_PROJET = self._racines
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        oublier_valeurs()

    def config(self, fallback: str = "1") -> Config:
        return Config.charger(env={"AO_APP_SECRET": "x" * 40, "AO_APP_ENV_FALLBACK_ENTREPRISE": fallback}, racine=self.racine)

    def ctx(self, entreprise_id: int, fallback: str = "1") -> ContexteConnexion:
        return contexte_pour_entreprise(entreprise_id, self.coffre, self.config(fallback))

    def assert_sans_secret(self, texte: str):
        for v in TOUS:
            self.assertNotIn(v, texte)

    def emp_options(self, contexte) -> dict:
        """Passe le contexte au descripteur EMP réel avec ``collecter_emp`` remplacé : renvoie les options et le client privé transmis."""
        appels = []

        def faux_collecter_emp(profil, options=None, client=None, etat_precedent=None, client_prive=None):
            appels.append({"options": options, "client_prive": client_prive})
            return ResultatCollecte(plateforme="emp", collecte_le="x", consultations=[])
        with mock.patch.object(svc_connecteurs.emp, "collecter_emp", faux_collecter_emp):
            svc_connecteurs.DESCRIPTEURS["emp"].executer(svc_connecteurs.emp.charger_profil_pilote(), ClientPublicEmpSimule(), None, contexte)
        return appels[0]


# =============================================================================================================
class TestMatrice(Base):
    def test_A_entreprise_1_aws_et_emp_dans_le_coffre(self):
        self.coffre.definir(1, "aws", *AWS_1)
        self.coffre.definir(1, "emp", *EMP_1)
        c = self.ctx(1)
        self.assertEqual(c.origines, {"aws": ORIGINE_COFFRE, "emp": ORIGINE_COFFRE})
        self.assertEqual(c.fermeture("aws")(), AWS_1)
        self.assertEqual(c.fermeture("emp")(), EMP_1)
        # même si le fallback est autorisé, le coffre gagne : les fonctions .env ne sont jamais appelées
        with mock.patch.object(auth_mod, "identifiants", side_effect=AssertionError(".env AWS lu")), \
             mock.patch.object(prive_mod, "identifiants", side_effect=AssertionError(".env EMP lu")):
            self.assertEqual(c.fermeture("aws")(), AWS_1)
            self.assertEqual(c.fermeture("emp")(), EMP_1)

    def test_B_entreprise_1_fallback_coffre_vide(self):
        c = self.ctx(1)
        self.assertEqual(c.origines, {"aws": ORIGINE_ENV, "emp": ORIGINE_ENV})
        self.assertEqual(c.fermeture("aws")(), ENV_AWS)                 # = fonctions historiques des connecteurs (sentinelles d'environnement)
        self.assertEqual(c.fermeture("emp")(), ENV_EMP)
        with mock.patch.object(auth_mod, "identifiants", return_value=("patch-aws", "patch-mdp")), \
             mock.patch.object(prive_mod, "identifiants", return_value=("patch-emp", "patch-mdp")):
            self.assertEqual(c.fermeture("aws")(), ("patch-aws", "patch-mdp"))     # résolution à l'appel : c'est bien le connecteur
            self.assertEqual(c.fermeture("emp")(), ("patch-emp", "patch-mdp"))
        # environnement vidé : même comportement qu'en mode historique (AWS : ErreurAuthentification ; EMP : IdentifiantsAbsents → public)
        for k in self.VARS:
            os.environ.pop(k)
        try:
            with self.assertRaises(ErreurAuthentification):
                c.fermeture("aws")()
            with self.assertRaises(IdentifiantsAbsents):
                c.fermeture("emp")()
        finally:
            os.environ[auth_mod.VAR_LOGIN], os.environ[auth_mod.VAR_MDP] = ENV_AWS
            os.environ[prive_mod.VAR_LOGIN], os.environ[prive_mod.VAR_MDP] = ENV_EMP

    def test_C_entreprise_1_aws_coffre_emp_fallback(self):
        self.coffre.definir(1, "aws", *AWS_1)
        c = self.ctx(1)
        self.assertEqual(c.origines, {"aws": ORIGINE_COFFRE, "emp": ORIGINE_ENV})
        self.assertEqual(c.fermeture("aws")(), AWS_1)
        self.assertEqual(c.fermeture("emp")(), ENV_EMP)
        self.assertEqual(self.emp_options(c)["client_prive"]._identifiants(), ENV_EMP)

    def test_D_entreprise_2_sans_compte_jamais_env(self):
        c = self.ctx(2)                                                  # fallback = 1, pas 2
        self.assertEqual(c.origines, {"aws": ORIGINE_ABSENT, "emp": ORIGINE_PUBLIC})
        self.assertIsNone(c.fermeture("aws"))
        self.assertIsNone(c.fermeture("emp"))
        self.assertEqual(c.plateformes_avec_compte, [])
        with mock.patch.object(auth_mod, "identifiants", side_effect=AssertionError(".env AWS lu")), \
             mock.patch.object(prive_mod, "identifiants", side_effect=AssertionError(".env EMP lu")), \
             mock.patch.object(prive_mod, "identifiants_disponibles", side_effect=AssertionError(".env EMP consulté")):
            cl = client_aws(c)
            with self.assertRaises(CompteAbsent):
                cl.auth.jeton()
            cl.fermer()
            o = self.emp_options(c)
            self.assertIs(o["options"].utiliser_compte, False)
            self.assertIsNone(o["client_prive"])

    def test_E_entreprise_2_avec_ses_comptes(self):
        self.coffre.definir(1, "aws", *AWS_1)
        self.coffre.definir(1, "emp", *EMP_1)
        self.coffre.definir(2, "aws", *AWS_2)
        self.coffre.definir(2, "emp", *EMP_2)
        c = self.ctx(2)
        self.assertEqual(c.origines, {"aws": ORIGINE_COFFRE, "emp": ORIGINE_COFFRE})
        self.assertEqual((c.fermeture("aws")(), c.fermeture("emp")()), (AWS_2, EMP_2))
        self.assertEqual((self.ctx(1).fermeture("aws")(), self.ctx(1).fermeture("emp")()), (AWS_1, EMP_1))

    def test_G_fallback_vide_personne(self):
        for e in (1, 2):
            c = self.ctx(e, fallback="")
            self.assertEqual(c.origines, {"aws": ORIGINE_ABSENT, "emp": ORIGINE_PUBLIC})
            self.assertEqual(c.plateformes_avec_compte, [])
        self.assertIsNone(entreprise_fallback(self.config("")))
        self.assertIsNone(entreprise_fallback(self.config("   ")))

    def test_H_fallback_invalide(self):
        for mauvais in ("xyz", "0", "-1", "1.5", "1,2", "1e0"):
            with self.assertRaises(ConfigurationInvalide) as cm:
                self.ctx(1, fallback=mauvais)
            self.assertNotIn(mauvais, str(cm.exception))                # valeur non reproduite
            self.assertIn("AO_APP_ENV_FALLBACK_ENTREPRISE", str(cm.exception))
        with self.assertRaises(ConfigurationInvalide):
            self.ctx(2, fallback="abc")                                   # validée même pour une entreprise non concernée
        self.assertEqual(entreprise_fallback(self.config("2")), 2)

    def test_I_coffre_emp_seulement(self):
        self.coffre.definir(2, "emp", *EMP_2)
        c = self.ctx(2)
        self.assertEqual(c.origines, {"aws": ORIGINE_ABSENT, "emp": ORIGINE_COFFRE})
        self.assertIsNone(c.fermeture("aws"))
        self.assertEqual(c.fermeture("emp")(), EMP_2)
        with self.assertRaises(CompteAbsent):
            client_aws(c).auth.jeton()                                   # AWS ne récupère jamais le compte EMP
        self.coffre.definir(1, "emp", *EMP_1)
        c1 = self.ctx(1)
        self.assertEqual(c1.origines, {"aws": ORIGINE_ENV, "emp": ORIGINE_COFFRE})
        self.assertEqual((c1.fermeture("aws")(), c1.fermeture("emp")()), (ENV_AWS, EMP_1))

    def test_J_coffre_aws_seulement(self):
        self.coffre.definir(2, "aws", *AWS_2)
        c = self.ctx(2)
        self.assertEqual(c.origines, {"aws": ORIGINE_COFFRE, "emp": ORIGINE_PUBLIC})
        self.assertEqual(c.fermeture("aws")(), AWS_2)
        self.assertIsNone(c.fermeture("emp"))
        o = self.emp_options(c)
        self.assertIs(o["options"].utiliser_compte, False)               # EMP ne récupère jamais le compte AWS
        self.assertIsNone(o["client_prive"])

    def test_entreprise_inconnue_inactive_ou_invalide(self):
        with self.assertRaises(EntrepriseInconnue):
            self.ctx(3)
        self.central.definir_entreprise_active(2, False)
        with self.assertRaises(EntrepriseInconnue):
            self.ctx(2)
        for mauvais in (0, -1, "1", True, None, 1.0):
            with self.assertRaises(ValueError):
                contexte_pour_entreprise(mauvais, self.coffre, self.config())

    def test_L_aucun_secret_dans_repr_description_exceptions(self):
        self.coffre.definir(1, "aws", *AWS_1)
        c = self.ctx(1)
        textes = [repr(c), str(c), c.description(), repr(self.coffre), repr(self.config())]
        with self.assertRaises(EntrepriseInconnue) as cm:
            self.ctx(9)
        textes.append(str(cm.exception))
        for t in textes:
            self.assert_sans_secret(t)
        self.assertEqual(c.description(), "contexte explicite, comptes fournis : aws (coffre), emp (env_historique)")
        self.assertEqual(self.ctx(2).description(), "contexte explicite, comptes fournis : aucun ; sans compte : aws (absent), emp (public)")
        self.assertEqual(ContexteConnexion.par_defaut().description(), "mode par défaut (environnement / .env lus par les connecteurs)")


# =============================================================================================================
class TestCampagnesEntreprises(Base):
    """F : campagne entreprise 1 puis entreprise 2 avec les contextes construits par le service — aucune fuite, aucun secret persisté."""

    def setUp(self):
        super().setUp()
        self.cfg = config_temporaire(self.racine)
        self.vus: dict[str, list] = {"aws": [], "emp": []}
        self.echouer = False

        def fabrique(code):
            def executer(profil, client, suivi, contexte):
                fn = contexte.fermeture(code)
                ident = None
                if fn is not None:
                    try:
                        ident = fn()
                    except (ErreurAuthentification, IdentifiantsAbsents) as exc:
                        ident = type(exc).__name__
                self.vus[code].append(ident)
                if self.echouer and isinstance(ident, tuple):
                    raise RuntimeError(f"refus {code} pour {ident[0]} / {ident[1]} (origine {contexte.origines.get(code)})")
                return Execution(resultat(code, [consultation(code, 1, f"Carrelage {code}", lots=["Carrelage"])]))
            return Descripteur(code, code.upper(), {"code": code, "nom": code, "base_url": "https://exemple.invalid"}, lambda contexte: ClientSimule(), executer)
        self.cfg.ordre_plateformes = ["aws", "emp"]
        self.orch = Orchestrateur(self.cfg, {"aws": fabrique("aws"), "emp": fabrique("emp")})

    def dump(self) -> str:
        cnx = sqlite3.connect(self.cfg.db)
        try:
            return "\n".join(str(tuple(r)) for r in cnx.execute("SELECT message FROM evenements")) + "\n" + \
                   "\n".join(str(tuple(r)) for r in cnx.execute("SELECT progression_json, message, bilan_json FROM campagnes"))
        finally:
            cnx.close()

    def test_F_entreprise_1_puis_2_sans_fuite(self):
        self.coffre.definir(1, "aws", *AWS_1)                          # entreprise 1 : AWS coffre, EMP fallback .env
        self.coffre.definir(2, "emp", *EMP_2)                          # entreprise 2 : AWS absent, EMP coffre
        c1 = self.orch.lancer(PROFIL, contexte=self.ctx(1), attendre=True)
        c2 = self.orch.lancer(PROFIL, contexte=self.ctx(2), attendre=True)
        self.assertEqual(self.orch.etat(c1)["etat"], "terminee")
        self.assertEqual(self.orch.etat(c2)["etat"], "terminee")
        self.assertEqual(self.vus["aws"], [AWS_1, None])                # 2 : jamais AWS_1, jamais ENV_AWS
        self.assertEqual(self.vus["emp"], [ENV_EMP, EMP_2])             # 2 : jamais ENV_EMP
        self.assertEqual(nombre_valeurs_injectees(), 0)
        d = self.dump()
        self.assert_sans_secret(d)
        self.assertIn("comptes fournis : aws (coffre), emp (env_historique)", d)
        self.assertIn("sans compte : aws (absent)", d)

    def test_F_bis_secrets_masques_en_cas_d_erreur(self):
        self.coffre.definir(2, "aws", *AWS_2)
        self.coffre.definir(2, "emp", *EMP_2)
        self.echouer = True
        c1 = self.orch.lancer(PROFIL, contexte=self.ctx(1), attendre=True)      # fallback .env (valeurs d'environnement masquées)
        c2 = self.orch.lancer(PROFIL, contexte=self.ctx(2), attendre=True)      # coffre (valeurs injectées masquées)
        self.assertEqual((self.orch.etat(c1)["etat"], self.orch.etat(c2)["etat"]), ("echouee", "echouee"))
        d = self.dump()
        self.assert_sans_secret(d)
        self.assertIn("***", d)
        self.assertEqual(nombre_valeurs_injectees(), 0)


if __name__ == "__main__":
    unittest.main()
