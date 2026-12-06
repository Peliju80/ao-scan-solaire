"""Connecteur AWS Solutions — hors ligne. Fixtures = échantillons masqués de l'audit du 19/09/2026 (``tests/fixtures/aws/`` : réponses
réelles des deux recherches temporaires AURA × Travaux (63 + 34 éléments, traces de compte retirées), 5 pages d'avis (DMOSP rectifiée,
26A004, DL-77191, CG42 rectificatif seul + consolidé), réponse de jeton SYNTHÉTIQUE). Aucun accès réseau, aucun identifiant réel :
les variables d'environnement sont remplacées par des valeurs factices pendant les tests.

Le client simulé hérite de ``ClientAws`` : garde-fous (listes blanche / noire d'URL, un seul type de POST) réels ; seul l'envoi HTTP
est remplacé. Le point ``token`` est simulé par une fausse session.
"""
import copy
import json
import os
import re
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from ao_collecte.aws import auth as auth_mod
from ao_collecte.aws.auth import AuthKeycloak, ErreurAuthentification, masquer
from ao_collecte.aws.client import CaptchaRencontre, ClientAws, UrlInterdite
from ao_collecte.aws.collecte import CPV_MESURE, CollecteurAws, OptionsAws
from ao_collecte.aws.dates import date_seule, depuis_texte, depuis_utc
from ao_collecte.aws.lieux import codes_depuis_adresse, codes_depuis_principal
from ao_collecte.aws.parse_avis import parser_avis, url_versions
from ao_collecte.aws.parse_liste import parser_element
from ao_collecte.aws.plateforme import PLATEFORME_AWS, PlateformeAws
from ao_collecte.aws.recherche import CriteresAws, corps, criteres_cpv, criteres_depuis_profil, criteres_mots, mots_serveur
from ao_collecte.connecteurs.aws import charger_profil_pilote, cles_actives_depuis_suivi, collecter_aws, etat_precedent_depuis_suivi, options_aws
from ao_collecte.mpe.modele import Consultation, Lot
from ao_collecte.suivi import Suivi

FX = Path(__file__).parent / "fixtures" / "aws"
DMOSP = "aws:MPI-1859852"
CPV5 = ["45430000", "45431000", "45262321", "44112200", "45432100"]


def fx(nom: str) -> str:
    return (FX / nom).read_text(encoding="utf-8")


def fxj(nom: str) -> dict:
    return json.loads(fx(nom))


# ---------------------------------------------------------------------------------------------------------------
class FausseReponse:
    def __init__(self, texte="", json_=None, ctype="text/html; charset=UTF-8", status=200, url=""):
        self._json = json_
        self.text = texte if json_ is None else json.dumps(json_, ensure_ascii=False)
        self.content = self.text.encode("utf-8")
        self.headers = {"content-type": "application/json" if json_ is not None else ctype}
        self.status_code = status
        self.encoding = "utf-8"
        self.url = url

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        if self._json is None:
            raise ValueError("pas de JSON")
        return self._json


class FausseSession:
    """Session pour AuthKeycloak : ne sert que le point token (jeton synthétique)."""

    def __init__(self, refus=False, refresh_refus=False):
        self.headers = {}
        self.journal = []
        self.refus, self.refresh_refus = refus, refresh_refus
        self.n = 0

    def post(self, url, data=None, timeout=None):
        self.n += 1
        self.journal.append((url, {k: ("***" if k in ("password", "refresh_token") else v) for k, v in (data or {}).items()}))
        assert url == PLATEFORME_AWS.url_token()
        if self.refus or (data.get("grant_type") == "refresh_token" and self.refresh_refus):
            return FausseReponse(json_={"error": "invalid_grant", "error_description": "Invalid user credentials"}, status=401)
        j = fxj("token_synthetique.json")
        j["access_token"] = f"FIXTURE-ACCES-{self.n}"
        return FausseReponse(json_=j)

    def close(self):
        pass


def avis_synthetique(e: dict) -> str:
    """Page d'avis AAPC minimale mais fidèle (mêmes classes/rubriques) construite depuis un élément de liste : lots avec CPV
    plausibles (45431000 si carrelage, 45432100 si chape/faïence, 45432111 si sols souples, 45262321 si chape flottante…)."""
    def cpv_lot(lib):
        l = lib.lower()
        if "carrelage" in l:
            return "45431000"
        if "chape" in l or "faïence" in l or "faience" in l:
            return "45432100"
        if "souple" in l or re.search(r"\bsols?\b", l):
            return "45432111"
        return "45000000"
    lots = "".join(
        f'<tr><td class="AW_TableM_Bloc1_Clair" valign="top">N° {l.get("numero")}</td><td class="AW_TableM_Bloc1_Clair" valign="top"> {l.get("libelle")} '
        f'<br />Description : {l.get("libelle")} <br />Lieu d\'exécution : 1 rue Test 69001 LYON </td><td class="AW_TableM_Bloc1_Clair" align="right">&nbsp;</td>'
        f'<td class="AW_TableM_Bloc1_Clair" align="center"><b> {cpv_lot(l.get("libelle") or "")} </b><br /></td></tr>' for l in (e.get("lots") or []))
    forme = "Oui" if e.get("lots") else "Non"
    return f'''<html><body><div id="AAPCGenere"><table><tr><td class="AW_Titre">AVIS D'APPEL PUBLIC A LA CONCURRENCE</td></tr></table>
    <table width="95%"><tr><td valign="top"><b>{e.get("acheteurNom") or "ACHETEUR"}</b><br /> M. [CONTACT MASQUÉ] <br /> 1 rue Test<br /> 69001 LYON <br /></td></tr></table>
    <table class="AW_TableM"><tr class="AW_TableM_Entete"><td class="AW_TableM_Entete"><b>Objet</b></td><td class="AW_TableM_Entete"><b> {e.get("objet")} </b></td></tr>
    <tr><td class="AW_TableM_Bloc1_Clair"><b>Référence</b></td><td class="AW_TableM_Bloc1_Clair">{e.get("refAcheteur") or ""}</td></tr>
    <tr><td class="AW_TableM_Bloc1_Clair"><b>Type de marché</b></td><td class="AW_TableM_Bloc1_Clair"> Travaux </td></tr>
    <tr><td class="AW_TableM_Bloc1_Clair"><b>Mode</b></td><td class="AW_TableM_Bloc1_Clair"> Procédure adaptée ouverte </td></tr>
    <tr><td class="AW_TableM_Bloc1_Clair"><b>Lieu d'exécution principal</b></td><td class="AW_TableM_Bloc1_Clair">FRK26 - Rhône</td></tr>
    <tr><td class="AW_TableM_Bloc1_Clair"><b>Description</b></td><td class="AW_TableM_Bloc1_Clair">{e.get("objet")}</td></tr>
    <tr><td class="AW_TableM_Bloc1_Clair"><b>Code CPV principal</b></td><td class="AW_TableM_Bloc1_Clair"><strong>45210000</strong> - Travaux de construction de bâtiments</td></tr>
    <tr><td class="AW_TableM_Bloc1_Clair"><b>Forme</b></td><td class="AW_TableM_Bloc1_Clair"> Prestation divisée en lots : {forme} <br /></td></tr>
    <tr><td colspan="2" class="AW_TableM_Bloc1_Clair"><table><tr><td class="AW_TableM_Entete"><b>Lots</b></td><td class="AW_TableM_Entete">Libellé</td>
    <td class="AW_TableM_Entete">Estimé &euro; HT</td><td class="AW_TableM_Entete">CPV</td></tr>{lots}</table></td></tr>
    <tr><td class="AW_TableM_Bloc3_Clair"><b>Offres</b></td><td class="AW_TableM_Bloc3_Clair"> Remise des offres le <b>30/10/26 à 12h00</b> au plus tard.<br /></td></tr>
    <tr><td class="AW_TableM_Bloc1_Clair">&nbsp;</td><td class="AW_TableM_Bloc1_Clair"> Envoi le 01/09/26 à la publication <br /></td></tr></table></div>
    <div id='footer'></div></body></html>'''


AVIS_REELS = {
    "https://www.marches-publics.info/Annonces/MPI-pub-20262181602.htm": "avis_MPI-1859852_DMOSP.html",
    "https://www.marches-publics.info/Annonces/MPI-pub-20262441803.htm": "avis_MPI-1859890_26A004.html",
    "https://ledauphine.marchespublics-eurolegales.com/Annonces/DL-pub-2026247009.htm": "avis_DL-77191.html",
    "https://loire.marches-publics.info/Annonces/CG42-pub-2026257001.htm": "avis_CG42-62473_rectificatif_seul.html",
    "https://loire.marches-publics.info/avis/index.cfm?fuseaction=pub.affPublication&IDM=62473&refPub=CG42-pub-2026250004&serveur=CG42": "avis_CG42-62473_consolide.html",
}


class ClientSimule(ClientAws):
    """Sert les fixtures : recherches (par page), lecture unitaire, avis réels ou synthétiques. ``pages_mots`` / ``pages_cpv`` modifiables."""

    def __init__(self, pages_mots=None, pages_cpv=None, avis_captcha=False, session=None):
        session = session or FausseSession()
        super().__init__(PLATEFORME_AWS, AuthKeycloak(PLATEFORME_AWS, session), session)
        self.pages_mots = copy.deepcopy(pages_mots if pages_mots is not None else fxj("liste_mots_aura_travaux.json")["pages"])
        self.pages_cpv = copy.deepcopy(pages_cpv if pages_cpv is not None else fxj("liste_cpv_aura_travaux.json")["pages"])
        self.journal: list = []
        self.avis_servis: list[str] = []
        self.avis_captcha = avis_captcha
        self.avis_html: dict[str, str] = {}      # remplacements ciblés
        self.hors_liste: dict[str, dict] = {}   # éléments connus du serveur mais hors recherches (lecture unitaire)
        self.jeton_expire_une_fois = False

    def _politesse(self):
        pass

    def tous_elements(self):
        return [e for p in self.pages_mots + self.pages_cpv for e in p["content"]]

    def _envoyer(self, methode, url, **kw):
        self._verifier_url(url, methode)
        self.nb_requetes += 1
        if methode == "POST":
            b = json.loads(kw["data"].decode("utf-8"))
            self.journal.append(("POST", url, b))
            assert kw["headers"]["Authorization"].startswith("Bearer FIXTURE-ACCES-"), "jeton attendu"
            if self.jeton_expire_une_fois:
                self.jeton_expire_une_fois = False
                return FausseReponse(json_={"status": 401, "error": "Unauthorized"}, status=401)
            cr, page = b["criteres"], b["page"]
            if cr.get("must_CPV"):
                assert not cr.get("objet") and not cr.get("detailsLots"), "mots + CPV dans la même requête : interdit"
                pages = self.pages_cpv
            elif cr.get("objet"):
                assert not cr.get("must_CPV")
                pages = self.pages_mots
            elif cr.get("referenceAWS") and len(cr) == 1:            # lecture unitaire
                ref = cr["referenceAWS"][0]
                found = [e for e in self.tous_elements() if e["referenceAWS"] == ref] + ([self.hors_liste[ref]] if ref in self.hors_liste else [])
                return FausseReponse(json_={"content": found[:1], "totalElements": len(found[:1]), "totalPages": 1, "number": 0, "size": 50, "first": True, "last": True})
            else:
                raise AssertionError("corps de recherche inattendu")
            assert cr.get("domaine") == ["Travaux"] and cr.get("localisation_region") == ["84"] and cr.get("localisation_pays") == ["FR"]
            assert cr.get("minDateExp") and cr.get("maxDatePub")
            if page >= len(pages):
                return FausseReponse(json_={"content": [], "totalElements": 0, "totalPages": len(pages), "number": page, "last": True})
            return FausseReponse(json_=pages[page])
        self.journal.append(("GET", url, None))
        if self.avis_captcha:
            return FausseReponse('<html><body><div class="g-recaptcha"></div></body></html>', url=url)
        self.avis_servis.append(url)
        if url in self.avis_html:
            return FausseReponse(self.avis_html[url], url=url)
        if url in AVIS_REELS:
            return FausseReponse(fx(AVIS_REELS[url]), url=url)
        if url.endswith("/Annonces/MPI-pub-TEST.htm"):                                   # rectificatif seul SANS liste des versions (hôte www)
            return FausseReponse(re.sub(r"<select.*?</select>", "", fx("avis_CG42-62473_rectificatif_seul.html"), flags=re.S), url=url)
        if "refPub=MPI-pub-TEST" in url:                                                  # même publication via /avis/index.cfm : liste des versions
            return FausseReponse(fx("avis_CG42-62473_rectificatif_seul.html"), url=url)
        if "refPub=CG42-pub-2026250004" in url:
            return FausseReponse(fx("avis_CG42-62473_consolide.html"), url=url)
        for e in self.tous_elements() + list(self.hors_liste.values()):
            if e.get("urlAnnonce") == url:
                return FausseReponse(avis_synthetique(e), url=url)
        return FausseReponse("<html><body>inconnu</body></html>", status=404, url=url)


JOURS_OUVERTE = 60              # échéance encore ouverte, loin devant (élément construit par défaut)
JOURS_BIENTOT = 20              # échéance ouverte mais proche (premier scan du scénario de clôture)


def utc_dans(jours: int, heure: int = 10) -> str:
    """``dateExp`` AWS (**UTC sans suffixe**) située à ``jours`` jours de la date d'exécution du test.

    Jamais de date absolue dans un scénario de suivi : une fois l'échéance dépassée, le collecteur marque la
    consultation ``cloturee`` et le scénario ne teste plus ce qu'il annonce (constaté le 08/10/2026). 10:00 UTC
    reste le même jour de calendrier à Paris, été comme hiver.
    """
    return (datetime.now(timezone.utc) + timedelta(days=jours)).replace(hour=heure, minute=0, second=0,
                                                                        microsecond=0).strftime("%Y-%m-%dT%H:%M:%S")


def prochain_15_decembre() -> tuple[str, str]:
    """``dateExp`` UTC et ``date_limite`` attendue du 15 décembre à venir : 11:00 UTC → 12h00 Paris, **+01:00**.

    Conserve la vérification du changement d'heure (offset d'hiver) sans figer l'année.
    """
    aujourd_hui = datetime.now().astimezone().date()
    annee = aujourd_hui.year if aujourd_hui < date(aujourd_hui.year, 12, 15) else aujourd_hui.year + 1
    return f"{annee}-12-15T11:00:00", f"{annee}-12-15T12:00:00+01:00"


def element(ref="MPI-9990001", objet="Construction d'une école", lots=None, rectifie=None, annule=None, date_exp=None, url="https://www.marches-publics.info/Annonces/MPI-pub-9990001.htm"):
    return {"referenceAWS": ref, "uuid": f"uuid-{ref}", "refAcheteur": f"REF-{ref}", "objet": objet, "acheteurNom": "VILLE TEST", "datePub": "2026-09-01",
            "dateExp": date_exp or utc_dans(JOURS_OUVERTE), "rectifie": rectifie, "annule": annule, "diffusion": "publique", "urlAnnonce": url,
            "urlRC": f"https://www.marches-publics.info/mpiaws/index.cfm?fuseaction=dce.dRC&IDM={ref.split('-')[1]}",
            "urlDCE": f"https://www.marches-publics.info/mpiaws/index.cfm?fuseaction=dematEnt.login&type=DCE&IDM={ref.split('-')[1]}",
            "urlCorres": None, "urlDemat": None, "urlDematSource": "interne",
            "lots": [{"uuid": f"l{i}", "numero": str(i + 1), "libelle": l, "uuidOrigine": None} for i, l in enumerate(lots or [])]}


def page(elements):
    return {"content": elements, "totalElements": len(elements), "totalPages": 1, "number": 0, "size": 50, "first": True, "last": True, "numberOfElements": len(elements)}


def scan(client, profil=None, etat_precedent=None, cles_a_verifier=None, **opts):
    profil = profil or charger_profil_pilote()
    return collecter_aws(profil, options_aws(profil, **opts), client, etat_precedent=etat_precedent, cles_a_verifier=cles_a_verifier)


class Base(unittest.TestCase):
    def setUp(self):
        self._env = {k: os.environ.get(k) for k in (auth_mod.VAR_LOGIN, auth_mod.VAR_MDP)}
        os.environ[auth_mod.VAR_LOGIN] = "utilisateur-fictif@test.invalid"
        os.environ[auth_mod.VAR_MDP] = "mot-de-passe-fictif"
        self._racine = auth_mod.RACINE_PROJET
        auth_mod.RACINE_PROJET = FX / "aucun-dossier"          # le vrai .env n'est jamais lu pendant les tests

    def tearDown(self):
        auth_mod.RACINE_PROJET = self._racine
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# =============================================================================================================
class TestAuthentification(Base):
    def test_connexion_simulee_et_jeton_en_memoire(self):
        s = FausseSession()
        a = AuthKeycloak(PLATEFORME_AWS, s)
        j = a.jeton()
        self.assertTrue(j.startswith("FIXTURE-ACCES-"))
        self.assertEqual(a.nb_connexions, 1)
        self.assertEqual(s.journal[0][1]["grant_type"], "password")
        self.assertEqual(s.journal[0][1]["client_id"], "selenee-web")
        self.assertEqual(s.journal[0][1]["password"], "***")
        self.assertNotIn("FIXTURE", repr(a))
        self.assertEqual(a.jeton(), j)                     # réutilisé tant qu'il est valide
        self.assertEqual(s.n, 1)
        a.oublier()
        self.assertFalse(a.connecte)

    def test_refresh_puis_reconnexion(self):
        s = FausseSession()
        a = AuthKeycloak(PLATEFORME_AWS, s)
        j1 = a.jeton()
        a._expire_acces = time.monotonic() - 1              # jeton d'accès expiré, refresh valide
        j2 = a.jeton()
        self.assertNotEqual(j1, j2)
        self.assertEqual(a.nb_refresh, 1)
        self.assertEqual(s.journal[-1][1]["grant_type"], "refresh_token")
        a._expire_acces = time.monotonic() - 1
        a._expire_refresh = time.monotonic() - 1            # refresh expiré → reconnexion par mot de passe
        a.jeton()
        self.assertEqual(a.nb_connexions, 2)
        self.assertEqual(s.journal[-1][1]["grant_type"], "password")

    def test_refresh_refuse_reconnecte(self):
        s = FausseSession(refresh_refus=True)
        a = AuthKeycloak(PLATEFORME_AWS, s)
        a.jeton()
        a._expire_acces = time.monotonic() - 1
        a.jeton()
        self.assertEqual((a.nb_refresh, a.nb_connexions), (0, 2))

    def test_identifiants_absents_erreur_explicite(self):
        os.environ.pop(auth_mod.VAR_LOGIN)
        os.environ.pop(auth_mod.VAR_MDP)
        a = AuthKeycloak(PLATEFORME_AWS, FausseSession())
        with self.assertRaises(ErreurAuthentification) as cm:
            a.connecter()
        self.assertIn("AWS_SOLUTIONS_LOGIN", str(cm.exception))

    def test_refus_serveur_sans_secret_dans_le_message(self):
        a = AuthKeycloak(PLATEFORME_AWS, FausseSession(refus=True))
        with self.assertRaises(ErreurAuthentification) as cm:
            a.connecter()
        self.assertIn("401", str(cm.exception))
        self.assertNotIn("mot-de-passe-fictif", str(cm.exception))

    def test_masquage(self):
        faux_jwt = "eyJ" + "a" * 12 + "." + "b" * 12 + "." + "c" * 12          # construit ici pour ne pas figurer dans le fichier
        t = masquer(f'Authorization: Bearer {faux_jwt} refresh_token=AAAA.BBBB password=x')
        self.assertNotIn("eyJ", t)
        self.assertIn("refresh_token=***", t)
        self.assertIn("password=***", t)

    def test_charger_env_sans_ecraser(self):
        p = FX / "env_test.tmp"
        p.write_text("# commentaire\nAWS_SOLUTIONS_LOGIN=depuis_fichier\nVAR_TEST_AWS_XYZ='valeur'\n", encoding="utf-8")
        try:
            auth_mod.charger_env(p)
            self.assertEqual(os.environ[auth_mod.VAR_LOGIN], "utilisateur-fictif@test.invalid")   # non écrasé
            self.assertEqual(os.environ.pop("VAR_TEST_AWS_XYZ"), "valeur")
        finally:
            p.unlink()

    def test_scan_sans_identifiants_erreur_propre(self):
        os.environ.pop(auth_mod.VAR_LOGIN)
        res = scan(ClientSimule())
        self.assertEqual(res.stats["authentification"], "KO")
        self.assertTrue(any(e.startswith("liste authentification") for e in res.erreurs))
        self.assertEqual(res.consultations, [])

    def test_401_en_cours_de_scan_renouvelle_le_jeton(self):
        cl = ClientSimule()
        cl.jeton_expire_une_fois = True
        res = scan(cl, ouvrir_avis=False)
        self.assertEqual(res.stats["liste_lignes"], 65)
        self.assertGreaterEqual(cl.auth.nb_connexions + cl.auth.nb_refresh, 2)


class TestAbsenceDeSecrets(unittest.TestCase):
    """Aucune valeur du ``.env`` local (toutes les variables sensibles, pas seulement AWS) ni aucun jeton dans le code, les tests,
    les fixtures, la documentation, les profils et les fichiers de configuration versionnables. Les valeurs sont lues en mémoire
    et ne sont jamais affichées : un échec ne nomme que la variable et le fichier. Étendu le 19/09/2026 (pré-GitHub)."""
    SUFFIXES = ("_LOGIN", "_PASSWORD", "_EMAIL", "_SECRET", "_TOKEN", "_KEY", "_MDP")

    def test_aucun_secret_dans_le_code_les_fixtures_et_la_doc(self):
        racine = Path(__file__).resolve().parents[1]
        env = {}
        p = racine / ".env"
        if p.exists():
            for l in p.read_text(encoding="utf-8").splitlines():
                l = l.strip()
                if not l or l.startswith("#") or "=" not in l:
                    continue
                k, v = l.split("=", 1)
                k, v = k.strip(), v.strip().strip('"').strip("'")
                if v and len(v) >= 6 and k.upper().endswith(self.SUFFIXES):
                    env[k] = v
        suspects = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}|Bearer [A-Za-z0-9._-]{40,}")
        dossiers = [racine / "src", racine / "tests", racine / "scripts", racine / "profils", racine / "DOCUMENTATION" / "audit",
                    racine / "DOCUMENTATION" / "connecteurs", racine / "DOCUMENTATION" / "interface", racine / "DOCUMENTATION" / "plateformes",
                    racine / "DOCUMENTATION" / "ETAT-DU-PROJET.md", racine / "DOCUMENTATION" / "README.md", racine / "DOCUMENTATION" / "analyse-globale.md",
                    racine / ".env.example", racine / ".gitignore", racine / "README.md", racine / "CLAUDE.md",
                    racine / "requirements.txt", racine / "requirements-web.txt"]
        ignores = (".png", ".pyc", ".jpg", ".mp4", ".wav")
        for d in dossiers:
            if not d.exists():
                continue
            for f in ([d] if d.is_file() else d.rglob("*")):
                if f.is_dir() or f.suffix in ignores or "__pycache__" in f.parts:
                    continue
                t = f.read_text(encoding="utf-8", errors="ignore")
                self.assertFalse(suspects.search(t), f"jeton dans {f}")
                for k, v in env.items():
                    self.assertNotIn(v, t, f"valeur de {k} présente dans {f}")
        # .env.example : uniquement des noms de variables, jamais une valeur
        for l in (racine / ".env.example").read_text(encoding="utf-8").splitlines():
            if l and not l.startswith("#") and "=" in l:
                self.assertEqual(l.split("=", 1)[1].strip(), "", f"{l.split('=')[0]} a une valeur dans .env.example")


# =============================================================================================================
class TestRecherche(unittest.TestCase):
    def test_mots_serveur_depuis_profil(self):
        self.assertEqual(sorted(mots_serveur(charger_profil_pilote())), ["carrelage", "chape", "faience", "sols"])   # ordre du profil, OU serveur
        self.assertNotIn("sol", mots_serveur(charger_profil_pilote()))

    def test_criteres_mots_multi_mots_ou_serveur(self):
        cr = criteres_depuis_profil(charger_profil_pilote())
        c = criteres_mots(cr, "2026-09-19T08:00:00.000Z")
        for champ in ("objet", "detailsLots", "refAcheteur", "referenceAWS"):
            self.assertEqual(sorted(c[champ]), ["carrelage", "chape", "faience", "sols"])
        self.assertEqual(c["domaine"], ["Travaux"])
        self.assertEqual(c["localisation_region"], ["84"])
        self.assertEqual(c["localisation_pays"], ["FR"])
        self.assertEqual(c["minDateExp"], ["2026-09-19T08:00:00.000Z"])
        self.assertEqual(c["maxDatePub"], ["2026-09-19T08:00:00.000Z"])
        self.assertNotIn("must_CPV", c)
        self.assertNotIn("cpv", c)

    def test_criteres_cpv_separes(self):
        cr = criteres_depuis_profil(charger_profil_pilote())
        c = criteres_cpv(cr)
        self.assertEqual(c["must_CPV"], CPV5)
        self.assertNotIn("objet", c)
        self.assertEqual(c["localisation_region"], ["84"])

    def test_mots_et_cpv_jamais_dans_la_meme_requete(self):
        with self.assertRaises(ValueError):
            corps({"objet": ["carrelage"], "detailsLots": ["carrelage"], "must_CPV": ["45431000"]})
        with self.assertRaises(ValueError):
            criteres_mots(CriteresAws(mots=["45432100"]))
        with self.assertRaises(ValueError):
            criteres_mots(CriteresAws(mots=["chape"], region="84", departements=["69"]))

    def test_corps_pagination_et_tri(self):
        b = corps({"objet": ["chape"]}, 3)
        self.assertEqual((b["page"], b["isSchoolMode"]), (3, False))
        self.assertNotIn("sortBy", b)
        self.assertEqual(corps({"must_CPV": ["45431000"]})["sortBy"], {"datePub": True})

    def test_departements_alternative(self):
        c = criteres_mots(CriteresAws(mots=["chape"], region=None, departements=["01", "69"]))
        self.assertEqual(c["localisation_departement"], ["01", "69"])
        self.assertNotIn("localisation_region", c)


# =============================================================================================================
class TestParsing(unittest.TestCase):
    def test_element_liste_dmosp(self):
        e = next(e for p in fxj("liste_mots_aura_travaux.json")["pages"] for e in p["content"] if e["referenceAWS"] == "MPI-1859852")
        el = parser_element(e)
        self.assertEqual((el.reference_aws, el.ref_acheteur, el.acheteur), ("MPI-1859852", "DMOSP_IS_Villefranche_LP", "RHONE HABITAT"))
        self.assertTrue(el.uuid)
        self.assertEqual(el.date_publication, "2026-08-06")
        self.assertEqual(el.date_limite, "2026-09-29T16:00:00+02:00")      # 14:00 UTC → 16h00 Paris (capture AWS-2 : « 29/09/2026 à 16h00 »)
        self.assertEqual(el.rectifie, "2026-09-16")
        self.assertIsNone(el.annule)
        self.assertEqual(len(el.lots), 13)
        self.assertEqual((el.lots[10].numero, el.lots[10].libelle), (11, "Chapes - Carrelages - faïences"))
        self.assertEqual(el.url_avis, "https://www.marches-publics.info/Annonces/MPI-pub-20262181602.htm")
        self.assertIn("dce.dRC", el.url_rc)
        sig = el.signature_liste()
        self.assertEqual(sig["rectifie"], "2026-09-16")
        self.assertIn(["11", "Chapes - Carrelages - faïences"], sig["lots"])

    def test_dates(self):
        self.assertEqual(depuis_utc("2026-09-29T14:00:00"), "2026-09-29T16:00:00+02:00")
        self.assertEqual(depuis_utc("2026-12-01T15:00:00"), "2026-12-01T16:00:00+01:00")
        self.assertEqual(depuis_utc("2026-08-06"), "2026-08-06")
        self.assertEqual(date_seule("2026-09-16T00:00:00"), "2026-09-16")
        self.assertEqual(depuis_texte("29/09/26 à 16h00"), "2026-09-29T16:00:00+02:00")
        self.assertEqual(depuis_texte("06/08/26"), "2026-08-06")
        self.assertIsNone(depuis_utc("n/a"))

    def test_url_versions(self):
        self.assertEqual(url_versions("https://www.marches-publics.info/Annonces/MPI-pub-2026250951.htm"),
                         "https://www.marches-publics.info/avis/index.cfm?fuseaction=pub.affPublication&refPub=MPI-pub-2026250951")
        self.assertIsNone(url_versions("https://loire.marches-publics.info/avis/index.cfm?fuseaction=pub.affPublication&refPub=x"))
        self.assertIsNone(url_versions(None))

    def test_lieux(self):
        self.assertEqual(codes_depuis_principal("450 rue champs blancs 69420 LES HAIES"), ["69"])       # adresse sans NUTS (observé)
        self.assertEqual(codes_depuis_principal("FRK26 - Rhône"), ["69"])
        self.assertEqual(codes_depuis_principal("FRK28 - Haute-Savoie"), ["74"])
        self.assertEqual(codes_depuis_principal("FRXX - Ardèche"), ["07"])
        self.assertEqual(codes_depuis_principal("FR101 - Paris"), [])
        self.assertEqual(codes_depuis_adresse("55 rue Louis Plasse 69400 VILLEFRANCHE-SUR-SAONE"), ["69"])
        self.assertEqual(codes_depuis_adresse("9 Rue de l'Eglise"), [])

    def test_avis_dmosp_lots_cpv_rectificatif(self):
        a = parser_avis(fx("avis_MPI-1859852_DMOSP.html"), "https://www.marches-publics.info/Annonces/MPI-pub-20262181602.htm")
        self.assertEqual(a.format, "complet")
        self.assertTrue(a.mention_rectifie)
        self.assertEqual((a.acheteur, a.reference, a.type_marche), ("RHONE HABITAT", "DMOSP_IS_Villefranche_LP", "Travaux"))
        self.assertEqual(a.procedure_libelle, "Procédure adaptée ouverte")
        self.assertEqual(a.cpv, ["45211000"])
        self.assertEqual(a.lieu_principal, "FRK26 - Rhône")
        self.assertEqual(a.lieux_execution, ["69"])
        self.assertEqual(a.date_limite, "2026-09-29T16:00:00+02:00")
        self.assertEqual(a.date_publication, "2026-08-06")
        self.assertIn("13 lots", a.description)
        self.assertEqual(len(a.lots), 13)
        l11 = next(l for l in a.lots if l.numero == 11)
        self.assertEqual(l11.intitule, "Chapes - Carrelages - faïences")
        self.assertEqual(l11.cpv, [CPV_MESURE])
        self.assertEqual(l11.description, "Minimum requis : cf règlement de consultation")
        self.assertEqual(l11.lieu, "55 rue Louis Plasse 69400 VILLEFRANCHE-SUR-SAONE")
        self.assertEqual(next(l for l in a.lots if l.numero == 10).cpv, ["45430000"])
        self.assertEqual(len(a.rectificatifs), 1)
        self.assertEqual(a.rectificatifs[0].date, "2026-09-16")
        self.assertEqual(a.rectificatifs[0].rubriques[0]["rubrique"], "Conditions de participation")
        self.assertIn("Visite obligatoire : Oui", a.rectificatifs[0].rubriques[0]["au_lieu_de"])
        self.assertEqual(a.rectificatifs[0].rubriques[0]["lire"], "Visite obligatoire : Non")
        self.assertEqual(set(a.liens_rc_dce), {"rc", "dce", "question"})     # relevés, jamais suivis

    def test_avis_rectificatif_seul_puis_consolide(self):
        a = parser_avis(fx("avis_CG42-62473_rectificatif_seul.html"), "https://loire.marches-publics.info/Annonces/CG42-pub-2026257001.htm")
        self.assertEqual(a.format, "rectificatif_seul")
        self.assertEqual(a.lots, [])
        self.assertEqual(a.url_consolide, "https://loire.marches-publics.info/avis/index.cfm?fuseaction=pub.affPublication&IDM=62473&refPub=CG42-pub-2026250004&serveur=CG42")
        self.assertIn("typeAff=origine", a.url_origine)
        self.assertEqual(a.rectificatifs[0].rubriques[0]["lire"], "durée des travaux : 12 mois")
        b = parser_avis(fx("avis_CG42-62473_consolide.html"))
        self.assertEqual((b.format, len(b.lots), b.lieux_execution, b.cpv), ("complet", 12, ["42"], ["45262700"]))

    def test_avis_autres_hotes(self):
        a = parser_avis(fx("avis_DL-77191.html"))
        self.assertEqual((a.reference, a.lieux_execution, len(a.lots), a.date_limite), ("T-PA-2026-02", ["74"], 11, "2026-10-16T12:00:00+02:00"))
        b = parser_avis(fx("avis_MPI-1859890_26A004.html"))
        self.assertEqual((b.reference, b.cpv, len(b.lots)), ("26A004", ["45210000"], 8))
        l3 = next(l for l in b.lots if l.numero == 3)
        self.assertEqual((l3.intitule, l3.cpv), ("Carrelage - Chapes - Faïences", ["45431000"]))

    def test_avis_vide(self):
        self.assertEqual(parser_avis("<html><body>rien</body></html>").format, "vide")


# =============================================================================================================
class TestGardeFous(Base):
    def test_urls(self):
        cl = ClientSimule()
        ok = [("POST", PLATEFORME_AWS.url_recherche()), ("GET", "https://www.marches-publics.info/Annonces/MPI-pub-20262181602.htm"),
              ("GET", "https://loire.marches-publics.info/avis/index.cfm?fuseaction=pub.affPublication&IDM=62473&refPub=CG42-pub-2026250004&serveur=CG42"),
              ("GET", "https://ledauphine.marchespublics-eurolegales.com/Annonces/DL-pub-2026247009.htm")]
        for m, u in ok:
            cl._verifier_url(u, m)
        ko = [("POST", PLATEFORME_AWS.url_api("apiNotification/notificationVisite")), ("POST", PLATEFORME_AWS.url_api("apiNotification/notificationsLue")),
              ("POST", PLATEFORME_AWS.url_api("apiContact/updateContact")), ("POST", PLATEFORME_AWS.url_api("apiTiers/miseAjourFournisseur")),
              ("POST", PLATEFORME_AWS.url_api("apiSearch/preparerDepot/1")), ("POST", PLATEFORME_AWS.url_api("apiChannel/inviter")),
              ("GET", PLATEFORME_AWS.url_api("apiSearch/searchConsultations")), ("GET", PLATEFORME_AWS.url_api("apiAuthentication/me")),
              ("GET", "https://awsolutions.fr/auth/realms/selenee/protocol/openid-connect/logout"),
              ("GET", "https://www.marches-publics.info/mpiaws/index.cfm?fuseaction=dce.dRC&IDM=1859852"),
              ("GET", "https://www.marches-publics.info/mpiaws/index.cfm?fuseaction=dematEnt.login&type=DCE&IDM=1859852"),
              ("GET", "https://www.marches-publics.info/mpiaws/index.cfm?fuseaction=entCom.poserQuestion&type=Quest&IDM=1859852"),
              ("GET", "https://www.marches-publics.info/mpiaws/index.cfm?fuseaction=demat.termes&IDM=1859852"),
              ("POST", "https://www.marches-publics.info/Annonces/MPI-pub-1.htm"), ("GET", "https://autre-site.fr/Annonces/x.htm"),
              ("GET", "http://www.marches-publics.info/Annonces/MPI-pub-1.htm"), ("GET", "https://www.marches-publics.info/kiosque/x.pdf"),
              ("DELETE", PLATEFORME_AWS.url_api("apiFileStore/delete?id=1"))]
        for m, u in ko:
            with self.assertRaises(UrlInterdite, msg=f"{m} {u}"):
                cl._verifier_url(u, m)

    def test_captcha_arrete_les_avis(self):
        cl = ClientSimule(avis_captcha=True)
        with self.assertRaises(CaptchaRencontre):
            cl.ouvrir_avis("https://www.marches-publics.info/Annonces/MPI-pub-20262181602.htm")
        res = scan(cl)
        self.assertTrue(res.stats["captcha_rencontre"])
        self.assertEqual(res.stats["avis_ouverts"], 0)
        self.assertEqual(res.stats["liste_lignes"], 65)         # les candidats sont conservés (candidat_incomplet)
        self.assertEqual(res.stats["niveau_candidat_incomplet"] + res.stats["niveau_confirme"] + res.stats["niveau_non_confirme"], 65)   # non_confirme = « revêtement de sol » à confirmer (v3)


# =============================================================================================================
class TestCollecteReelle(Base):
    """Rejeu des deux recherches réelles du 19/09/2026 (63 + 34 éléments) avec avis réels (5) et synthétiques."""

    @classmethod
    def setUpClass(cls):
        os.environ[auth_mod.VAR_LOGIN] = "utilisateur-fictif@test.invalid"
        os.environ[auth_mod.VAR_MDP] = "mot-de-passe-fictif"
        cls.client = ClientSimule()
        cls.res = scan(cls.client)
        cls.par_cle = {c.cle: c for c in cls.res.consultations}

    def test_union_pagination_dedoublonnage(self):
        st = self.res.stats
        self.assertEqual(st["authentification"], "OK")
        self.assertEqual(st["recherches"]["mots"], {"total": 63, "pages": 2, "elements": 63})
        self.assertEqual(st["recherches"]["cpv"], {"total": 34, "pages": 1, "elements": 34})
        self.assertEqual(st["resultats_bruts"], 97)
        self.assertEqual(st["liste_lignes"], 65)
        self.assertEqual(st["doublons_mots_cpv"], 32)
        self.assertEqual(st["decouverte"], {"mots": 31, "cpv": 2, "les_deux": 32})
        self.assertEqual(st["requetes_recherche"], 3)
        posts = [j for j in self.client.journal if j[0] == "POST"]
        self.assertEqual([b["page"] for _, _, b in posts], [0, 1, 0])
        self.assertTrue(all(("must_CPV" in b["criteres"]) != ("objet" in b["criteres"]) for _, _, b in posts))
        self.assertEqual(len({c.cle for c in self.res.consultations}), 65)
        self.assertTrue(all(c.cle.startswith("aws:") and c.org == "" for c in self.res.consultations))
        self.assertTrue(all("uuid" in c.complement for c in self.res.consultations))
        self.assertTrue(self.par_cle[DMOSP].complement["uuid"])
        self.assertLessEqual(sum(1 for c in self.res.consultations if not c.complement["uuid"]), 10)   # 10 éléments réels sans uuid

    def test_cas_dmosp(self):
        c = self.par_cle[DMOSP]
        self.assertEqual(c.id, "MPI-1859852")
        self.assertEqual(c.reference, "DMOSP_IS_Villefranche_LP")
        self.assertEqual(c.complement["decouverte"], "les_deux")
        self.assertNotIn("carrelage", (c.intitule or "").lower())        # titre général sans mot métier
        self.assertEqual(c.date_limite, "2026-09-29T16:00:00+02:00")
        self.assertEqual(c.date_publication, "2026-08-06")
        self.assertEqual(c.categorie, "Travaux")
        self.assertEqual(c.procedure_libelle, "Procédure adaptée ouverte")
        self.assertEqual(c.cpv, ["45211000"])
        self.assertEqual(c.lieux_execution, ["69"])
        self.assertEqual(len(c.lots), 13)
        l11 = next(l for l in c.lots if l.numero == 11)
        self.assertEqual((l11.intitule, l11.cpv), ("Chapes - Carrelages - faïences", [CPV_MESURE]))
        self.assertTrue(c.profil["correspond"])
        self.assertEqual(c.profil["niveau"], "confirme")
        self.assertEqual(c.profil["zone"], "certaine")
        self.assertIn("mots_cles", c.profil["criteres"])
        self.assertNotIn("cpv", c.profil["criteres"])                   # v3 : 45432100 (présélection AWS) = CPV générique, jamais un critère fort
        self.assertIn(CPV_MESURE, [x["code"] for x in c.profil["cpv_trouves"]])   # mais toujours tracé
        self.assertIn("Chapes - Carrelages - faïences", c.profil["lots_correspondants"])
        self.assertTrue(c.profil["decision"].startswith("Retenu : lot 11 — Chapes - Carrelages - faïences"))
        self.assertEqual(c.profil["match_source"][0], "les_deux")
        self.assertIn("lot", c.profil["match_source"])
        self.assertIn("cpv_lot", c.profil["match_source"])
        self.assertTrue(c.profil["cpv_45432100"])
        self.assertFalse(c.profil["uniquement_cpv_45432100"])
        self.assertTrue(c.rectificatif)
        self.assertEqual(c.avis[0], {"numero": "RECT-2026-09-16", "type": "Rectificatif", "date": "2026-09-16", "rectificatif": True})
        self.assertEqual(c.complement["rectificatifs"][0]["rubriques"][0]["lire"], "Visite obligatoire : Non")
        self.assertEqual(c.complement["motif_lecture"], "jamais_lu")
        self.assertIn("fiche", c.sources)
        self.assertEqual(c.champs_certains, ["avis"])

    def test_avis_ouverts_et_rectificatif_seul(self):
        st = self.res.stats
        self.assertEqual(st["avis_a_lire"], {"jamais_lu": 65, "liste_modifiee": 0})
        self.assertEqual(st["avis_ouverts"], 65)
        self.assertEqual(st["requetes_avis"], 66)              # + 1 : CG42-62473 (rectificatif seul → version consolidée)
        c = self.par_cle["aws:CG42-62473"]
        self.assertEqual(len(c.lots), 12)
        self.assertEqual(c.lieux_execution, ["42"])
        self.assertEqual(c.avis[0]["date"], "2026-09-14")
        self.assertIn("serveur=CG42", c.complement["enrichissement"]["url_lue"])
        self.assertEqual(st["avis_non_lus"], 0)
        self.assertGreaterEqual(st["lots_avec_cpv"], 400)

    def test_qualification_et_provenance(self):
        st = self.res.stats
        self.assertEqual(st["niveau_confirme"] + st["niveau_non_confirme"] + st["niveau_candidat_incomplet"], 65)
        # profil v3 (arbitrages du 21/09/2026) : 39 confirmés (lot répondable) ; 18 candidats serveur rejetés sur l'analyse complète des lots
        # (sol hors cible seul, lot indivisible carrelage + plâtrerie/peinture, « sols » seul, 1 accord-cadre) ; 5 retenus « à confirmer »
        # (« revêtement de sol » sans qualificatif) ; 3 conservés « serveur seul » (aucun signal local)
        self.assertGreaterEqual(st["niveau_confirme"], 35)
        rejetes = [c for c in self.res.consultations if not c.profil["correspond"]]
        self.assertEqual(len(rejetes), 18)
        self.assertTrue(all((c.profil["rejet_metier"] in ("lot_non_repondable", "sol_hors_cible_seul", "signal_conditionnel_seul") or c.profil["exclusions"])
                            and c.profil["analyse_complete"] for c in rejetes))
        a_confirmer = [c for c in self.res.consultations if c.profil["correspond"] and c.profil.get("niveau_metier") == "a_confirmer"]
        self.assertEqual(len(a_confirmer), 5)
        self.assertTrue(all(c.profil["niveau"] == "non_confirme" and c.profil["criteres"][0] == "a_confirmer" for c in a_confirmer))
        self.assertEqual(self.par_cle["aws:MPI-1855349"].profil["decision"], "À confirmer : lot 8 — REVETEMENT DE SOLS (type de revêtement non précisé)")
        self.assertTrue(all(c.profil["correspond"] for c in self.res.consultations if c.profil["niveau"] == "confirme"))
        self.assertFalse(self.par_cle["aws:MPI-1864693"].profil["correspond"])          # « Sols souples » (45432111) seul → rejeté
        self.assertEqual(self.par_cle["aws:MPI-1864693"].profil["decision"], "Non retenu : seul signal métier = sol hors cible (souple) — lot 10 — Sols souples")
        self.assertFalse(self.par_cle["aws:MPI-1858694"].profil["correspond"])          # « Cloisons - Plafonds - Peinture - Carrelage » → non répondable
        self.assertTrue(self.par_cle["aws:MPI-1867686"].profil["correspond"])           # aucun signal local : conservé par le serveur, « À confirmer »
        self.assertEqual(self.par_cle["aws:MPI-1867686"].profil["niveau"], "non_confirme")
        for c in self.res.consultations:
            self.assertIn(c.profil["match_source"][0], ("recherche_mot", "recherche_cpv", "les_deux"))
            self.assertIn("recherche_serveur", c.profil["criteres"])
        m = st["mesure_45432100"]
        self.assertGreaterEqual(m["resultats_contenant"], 1)
        self.assertEqual(m["uniquement_cpv"], len(m["uniquement_cpv_pertinents"]) + len(m["uniquement_cpv_bruit_probable"]))
        seuls = [c for c in self.res.consultations if c.profil["uniquement_cpv_45432100"]]
        self.assertTrue(all(c.complement["decouverte"] == "cpv" for c in seuls))

    def test_urls_jamais_suivies(self):
        gets = [u for m, u, _ in self.client.journal if m == "GET"]
        self.assertTrue(gets)
        for u in gets:
            self.assertFalse(re.search(r"dRC|dematEnt|entCom|demat\.termes|mpiaws", u), u)
        self.assertTrue(all(c.url_rc and "dce.dRC" in c.url_rc for c in self.res.consultations if c.url_rc))

    def test_empreintes(self):
        c = self.par_cle[DMOSP]
        self.assertTrue(c.empreinte and c.empreinte_fiche)
        d = c.champs_empreinte()
        self.assertIn("11:45432100", d["lots_cpv"])
        self.assertEqual(d["date_limite"], "2026-09-29T16:00:00+02:00")


# =============================================================================================================
class TestScenariosSuivi(Base):
    """Scénarios synthétiques : un élément DMOSP réel + éléments construits ; suivi SQLite en mémoire."""

    def _dmosp(self):
        """Élément réel de la capture, avec son échéance ramenée dans le futur.

        La capture date du 19/09/2026 (``dateExp`` au 29/09/2026) : telle quelle, la consultation est désormais
        clôturée et les scénarios « nouveau puis identique » ne peuvent plus se jouer. Seule la date est remplacée,
        tout le reste de l'élément réel est conservé (``test_elements`` et ``test_empreintes`` vérifient, eux, la
        date d'origine de la capture).
        """
        e = copy.deepcopy(next(e for p in fxj("liste_mots_aura_travaux.json")["pages"] for e in p["content"] if e["referenceAWS"] == "MPI-1859852"))
        e["dateExp"] = utc_dans(JOURS_OUVERTE)
        return e

    def _client(self, mots, cpv=None):
        return ClientSimule(pages_mots=[page(mots)], pages_cpv=[page(cpv or [])])

    def _scan(self, suivi, client, etat=None):
        etat = etat_precedent_depuis_suivi(suivi)
        cles = cles_actives_depuis_suivi(suivi)
        res = scan(client, etat_precedent=etat, cles_a_verifier=cles)
        suivi.declarer_plateforme({"code": "aws", "nom": "AWS", "base_url": "https://awsolutions.fr"})
        return res, suivi.enregistrer_scan(res, "carrelage-faiences-sols-chapes")

    def test_nouveau_puis_identique_sans_reouverture(self):
        s = Suivi(":memory:")
        e1 = element("MPI-9990001", "Construction d'une école", ["Gros œuvre", "Carrelage - Faïence"])
        res1, b1 = self._scan(s, self._client([self._dmosp(), e1]))
        self.assertEqual(sorted(b1.nouveaux), sorted([DMOSP, "aws:MPI-9990001"]))
        self.assertEqual(res1.stats["avis_ouverts"], 2)
        cl2 = self._client([self._dmosp(), e1])
        res2, b2 = self._scan(s, cl2)
        self.assertEqual(sorted(b2.identiques), sorted([DMOSP, "aws:MPI-9990001"]))
        self.assertEqual(res2.stats["avis_ouverts"], 0)                 # signature de liste inchangée → aucun avis rouvert
        self.assertEqual(res2.stats["requetes_avis"], 0)
        c = next(c for c in res2.consultations if c.cle == DMOSP)
        self.assertEqual(len(c.lots), 13)                                 # détail repris du suivi
        self.assertEqual(next(l for l in c.lots if l.numero == 11).cpv, [CPV_MESURE])
        self.assertTrue(c.profil["correspond"])
        self.assertEqual(c.profil["niveau"], "confirme")
        self.assertEqual(s.consultation(DMOSP)["version_courante"], 1)
        self.assertEqual(res2.stats["requetes_recherche"], 2)             # rien à vérifier unitairement

    def test_modification_date_limite_rouvre_l_avis(self):
        s = Suivi(":memory:")
        e1 = element("MPI-9990001", "Construction d'une école", ["Gros œuvre", "Carrelage - Faïence"])
        self._scan(s, self._client([e1]))
        exp, attendue = prochain_15_decembre()          # hiver : vérifie la conversion UTC → Paris en +01:00
        e2 = dict(e1, dateExp=exp)
        cl = self._client([e2])
        res, b = self._scan(s, cl)
        self.assertIn("aws:MPI-9990001", b.modifies)
        self.assertEqual([ch.champ for ch in b.modifies["aws:MPI-9990001"]], ["date_limite"])
        self.assertEqual(res.stats["avis_ouverts"], 1)
        self.assertEqual(res.consultations[0].complement["motif_lecture"], "liste_modifiee")
        self.assertEqual(res.consultations[0].date_limite, attendue)

    def test_modification_de_lot(self):
        s = Suivi(":memory:")
        e1 = element("MPI-9990001", "Construction d'une école", ["Gros œuvre", "Peinture"])
        res1, b1 = self._scan(s, self._client([e1]))
        self.assertEqual(res1.consultations[0].profil["niveau"], "non_confirme")     # candidat serveur sans mot local
        e2 = element("MPI-9990001", "Construction d'une école", ["Gros œuvre", "Peinture", "Carrelage - Faïence"])
        res2, b2 = self._scan(s, self._client([e2]))
        chs = {ch.champ: ch for ch in b2.modifies["aws:MPI-9990001"]}
        self.assertIn("lots", chs)
        self.assertEqual(chs["lots"].detail["ajoutes"], ["Carrelage - Faïence"])
        self.assertIn("nb_lots", chs)
        self.assertIn("lots_cpv", chs)
        self.assertEqual(res2.consultations[0].profil["niveau"], "confirme")
        self.assertIn("lot", res2.consultations[0].profil["match_source"])

    def test_rectificatif_simule(self):
        s = Suivi(":memory:")
        e1 = element("MPI-9990001", "Construction d'une école", ["Carrelage"])
        self._scan(s, self._client([e1]))
        e2 = dict(e1, rectifie="2026-09-25T00:00:00")
        res, b = self._scan(s, self._client([e2]))
        chs = b.modifies["aws:MPI-9990001"]
        self.assertEqual([ch.champ for ch in chs], ["avis"])
        self.assertEqual(chs[0].detail["ajoutes"], [("RECT-2026-09-25", "2026-09-25", "Rectificatif")])
        self.assertTrue(res.consultations[0].rectificatif)
        res3, b3 = self._scan(s, self._client([e2]))                       # même rectificatif → identique
        self.assertIn("aws:MPI-9990001", b3.identiques)

    def test_annulation(self):
        s = Suivi(":memory:")
        e1 = element("MPI-9990001", "Construction d'une école", ["Carrelage"])
        self._scan(s, self._client([e1]))
        cl = self._client([])                                              # plus dans les recherches
        cl.hors_liste["MPI-9990001"] = dict(e1, annule="2026-09-22T00:00:00")   # mais connue du serveur, annulée
        res, b = self._scan(s, cl)
        self.assertEqual(res.stats["verifiees_unitairement"], 1)
        c = res.consultations[0]
        self.assertEqual(c.statut, "cloturee")
        self.assertEqual(res.stats["annulees"], 1)
        self.assertEqual(c.avis[-1]["type"], "Annulation")
        self.assertEqual(b.clotures, ["aws:MPI-9990001"])
        h = s.historique("aws:MPI-9990001")
        self.assertTrue(any(ch["champ"] == "avis" and "ANNUL-2026-09-22" in ch["apres_json"] for ch in h["changements"]))
        self.assertEqual(s.consultation("aws:MPI-9990001")["etat"], "cloturee")

    def test_cloture_et_disparition(self):
        s = Suivi(":memory:")
        e1 = element("MPI-9990001", "École", ["Carrelage"], date_exp=utc_dans(JOURS_BIENTOT))       # ouverte au 1er scan
        e2 = element("MPI-9990002", "Gymnase", ["Chape"], date_exp=utc_dans(200), url="https://www.marches-publics.info/Annonces/MPI-pub-9990002.htm")
        self._scan(s, self._client([e1, e2]))
        cl = self._client([])
        cl.hors_liste["MPI-9990001"] = dict(e1, dateExp=utc_dans(-JOURS_BIENTOT))   # close (échéance désormais passée)
        res, b = self._scan(s, cl)                                                 # 9990002 inconnue du serveur → DISPARU
        self.assertEqual(b.clotures, ["aws:MPI-9990001"])
        self.assertEqual(b.disparus, ["aws:MPI-9990002"])
        self.assertEqual(res.stats["verifiees_unitairement"], 2)
        res3, b3 = self._scan(s, self._client([e2]))                              # réapparition
        self.assertIn("aws:MPI-9990002", b3.reapparus)

    def test_toujours_en_ligne_mais_hors_recherches(self):
        s = Suivi(":memory:")
        e1 = element("MPI-9990001", "École", ["Carrelage"])
        self._scan(s, self._client([e1]))
        cl = self._client([])
        cl.hors_liste["MPI-9990001"] = e1                                         # en ligne, mais ne sort plus des recherches
        res, b = self._scan(s, cl)
        self.assertIn("aws:MPI-9990001", b.identiques)
        self.assertEqual(res.consultations[0].sources, ["verification", "fiche"])
        self.assertEqual(res.stats["avis_ouverts"], 0)

    def test_liste_incomplete_ne_cloture_pas(self):
        s = Suivi(":memory:")
        self._scan(s, self._client([element("MPI-9990001", "École", ["Carrelage"])]))
        os.environ.pop(auth_mod.VAR_MDP)
        res, b = self._scan(s, self._client([]))
        self.assertFalse(b.liste_complete)
        self.assertEqual((b.clotures, b.disparus), ([], []))

    def test_fuzzy_local_et_sol_strict(self):
        e1 = element("MPI-9990001", "Réhabilitation", ["Gros œuvre", "Carelage - faïence"])          # faute → fuzzy local (le serveur n'en fait pas)
        e2 = element("MPI-9990002", "Isolation thermique", ["Isolation", "Solution acoustique"], url="https://www.marches-publics.info/Annonces/MPI-pub-9990002.htm")
        res = scan(self._client([e1, e2]))
        c1, c2 = (next(c for c in res.consultations if c.id == r) for r in ("MPI-9990001", "MPI-9990002"))
        self.assertIn("carrelage≈carelage", c1.profil["mots_trouves"])
        self.assertIn("fuzzy", c1.profil["match_source"])
        self.assertEqual(c2.profil["mots_trouves"], [])                                 # « sol » strict : ni isolation ni solution
        self.assertEqual(c2.profil["niveau"], "non_confirme")
        self.assertTrue(c2.profil["correspond"])                                          # candidat serveur conservé, signalé
        e3 = element("MPI-9990003", "Sols", ["Revêtement de sols"], url="https://www.marches-publics.info/Annonces/MPI-pub-9990003.htm")
        res3 = scan(self._client([e3]))
        self.assertTrue(res3.consultations[0].profil["sols_seulement"] or "cpv" in res3.consultations[0].profil["criteres"])
        self.assertEqual(res3.stats["mesure_45432100"]["uniquement_cpv"], 0)

    def test_mesure_45432100_bruit_et_pertinent(self):
        # découverts par CPV seulement : un lot « Chape - faïence » (pertinent) et un lot « Sols souples » (bruit probable) portant 45432100
        e1 = element("MPI-9990001", "Restructuration", ["Gros œuvre", "Chapes et faïences"])          # avis synthétique : chape → 45432100
        e2 = element("MPI-9990002", "Bureaux", ["Sols souples"], url="https://www.marches-publics.info/Annonces/MPI-pub-9990002.htm")
        res = scan(ClientSimule(pages_mots=[page([])], pages_cpv=[page([e1, e2])]))
        m = res.stats["mesure_45432100"]
        self.assertEqual(m["resultats_contenant"], 1)             # e2 : 45432111 (sols souples) ≠ 45432100
        self.assertEqual(m["deja_par_mots"], 0)
        self.assertEqual([x["cle"] for x in m["uniquement_cpv_pertinents"]], ["aws:MPI-9990001"])
        self.assertEqual(m["uniquement_cpv_bruit_probable"], [])
        c1 = res.consultations[0]
        self.assertTrue(c1.profil["uniquement_cpv_45432100"])
        self.assertEqual(c1.profil["match_source"][0], "recherche_cpv")

    def test_rectificatif_seul_sans_liste_des_versions(self):
        e = element("MPI-9990001", "Réhabilitation", ["Carrelage"], rectifie="2026-09-14T00:00:00", url="https://www.marches-publics.info/Annonces/MPI-pub-TEST.htm")
        cl = self._client([e])
        res = scan(cl)
        c = res.consultations[0]
        self.assertEqual(res.stats["requetes_avis"], 3)          # rectificatif seul → liste des versions → avis consolidé
        self.assertTrue(c.complement["detail_connu"])
        self.assertEqual(len(c.lots), 12)
        self.assertIn("refPub=CG42-pub-2026250004", c.complement["enrichissement"]["url_lue"])
        self.assertEqual(c.avis[0]["date"], "2026-09-14")
        self.assertEqual(c.complement["rectificatifs"][0]["rubriques"][0]["lire"], "durée des travaux : 12 mois")

    def test_tirets_typographiques_et_rectificatifs_multiples_stables(self):
        """Libellé « – » dans la liste et « - » dans l'avis, plusieurs blocs rectificatifs lus dans l'avis : second scan IDENTIQUE."""
        s = Suivi(":memory:")
        e1 = element("MPI-9990001", "Réhabilitation", ["Serrurerie – Menuiseries extérieures", "Carrelage"], rectifie="2026-09-10T00:00:00")
        cl = self._client([e1])
        html = avis_synthetique(dict(e1, lots=[{"numero": "1", "libelle": "Serrurerie - Menuiseries extérieures"}, {"numero": "2", "libelle": "Carrelage"}]))
        html = html.replace('<div id="AAPCGenere">', '<div id="RectifGenere"><table><tr><td class="AW_Titre">AVIS RECTIFICATIF DU 10/09/26</td></tr></table>'
                            '<table class="AW_TableM"><tr><td class="AW_TableM_Bloc1_Clair"><b>Offres</b></td><td class="AW_TableM_Bloc1_Clair"><p><b>Au lieu de : </b><br />14/09/26<br /><b>Lire : </b><br />21/09/26</p></td></tr></table></div>'
                            '<div id="RectifGenere"><table><tr><td class="AW_Titre">AVIS RECTIFICATIF DU 09/07/26</td></tr></table>'
                            '<table class="AW_TableM"><tr><td class="AW_TableM_Bloc1_Clair"><b>Durée</b></td><td class="AW_TableM_Bloc1_Clair"><p><b>Au lieu de : </b><br />4 mois<br /><b>Lire : </b><br />12 mois</p></td></tr></table></div><div id="AAPCGenere">')
        cl.avis_html[e1["urlAnnonce"]] = html
        res1, b1 = self._scan(s, cl)
        c = res1.consultations[0]
        self.assertEqual([l.intitule for l in c.lots][0], "Serrurerie - Menuiseries extérieures")
        self.assertEqual(sorted(x["date"] for x in c.avis), ["2026-07-09", "2026-09-10"])
        self.assertEqual(len(c.complement["rectificatifs"]), 2)
        res2, b2 = self._scan(s, self._client([e1]))
        self.assertIn("aws:MPI-9990001", b2.identiques)
        self.assertEqual(res2.stats["avis_ouverts"], 0)
        self.assertEqual(sorted(x["date"] for x in res2.consultations[0].avis), ["2026-07-09", "2026-09-10"])

    def test_domaine_travaux_et_region_dans_chaque_requete(self):
        cl = self._client([element()])
        scan(cl, ouvrir_avis=False)
        for _, _, b in [j for j in cl.journal if j[0] == "POST"]:
            self.assertEqual(b["criteres"]["domaine"], ["Travaux"])
            self.assertEqual(b["criteres"]["localisation_region"], ["84"])

    def test_max_avis_et_sans_avis(self):
        cl = self._client([element("MPI-9990001", "A", ["Carrelage"]), element("MPI-9990002", "B", ["Chape"], url="https://www.marches-publics.info/Annonces/MPI-pub-9990002.htm")])
        res = scan(cl, max_avis=1)
        self.assertEqual(res.stats["avis_ouverts"], 1)
        self.assertEqual(res.stats["avis_non_lus"], 1)
        res2 = scan(self._client([element("MPI-9990001", "A", ["Carrelage"])]), ouvrir_avis=False)
        self.assertEqual(res2.stats["avis_ouverts"], 0)
        self.assertEqual(res2.consultations[0].profil["niveau"], "confirme")       # le libellé de lot de la liste suffit


class TestPlateforme(unittest.TestCase):
    def test_cle_et_idm(self):
        pf = PlateformeAws()
        self.assertEqual(pf.cle("MPI-1859852"), "aws:MPI-1859852")
        self.assertEqual(pf.id_depuis_cle("aws:MPI-1859852"), "MPI-1859852")
        self.assertEqual(pf.idm("MPI-1859852"), "1859852")
        self.assertEqual(pf.idm("CG42-62473"), "62473")
        self.assertEqual(pf.url_token(), "https://awsolutions.fr/auth/realms/selenee/protocol/openid-connect/token")
        self.assertEqual(pf.url_recherche(), "https://awsolutions.fr/apiSelenee/apiSearch/searchConsultations")
        self.assertEqual(pf.cpv_serveur, tuple(CPV5))
        self.assertNotIn(CPV_MESURE, charger_profil_pilote().cpv)          # profil global inchangé


if __name__ == "__main__":
    unittest.main()
