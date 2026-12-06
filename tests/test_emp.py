"""Connecteur e-marchespublics — hors ligne. Fixtures = échantillons masqués de l'audit des 18-19/09/2026
(``tests/fixtures/emp/`` : page région et page département réelles, fragment ``view`` de 10 cartes, 6 pages d'avis (eForms
avec rectificatif, HTML classique, relais presse, PDF, source externe, non disponible), page reCAPTCHA du quota, listes
publiques par mot du 19/09 : 136 candidats dont 94 relayés « 26-… » désormais EXCLUS → 42 natifs). Aucun accès réseau, aucun
identifiant : le client public simulé n'entraîne jamais la création d'un client connecté (garde-fou ``type(client) is ClientEmp``).

Le client simulé hérite de ``ClientEmp`` : les garde-fous (liste blanche d'URLs, champs de recherche) et le **quota**
(20 pages d'avis par scan, arrêt sur page reCAPTCHA) sont ceux du vrai client ; seul l'envoi HTTP est remplacé.
"""
import copy
import json
import re
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from ao_collecte.connecteurs.emp import (charger_profil_pilote, collecter_emp, criteres_depuis_profil, etat_precedent_depuis_suivi,
                                         options_emp)
from ao_collecte.emp import dates, lieux
from ao_collecte.emp.client import ClientEmp, QuotaAtteint, UrlInterdite, est_page_quota
from ao_collecte.emp.collecte import ETATS_A_ENRICHIR, CollecteurEmp, OptionsEmp, priorite_enrichissement
from ao_collecte.emp.parse_avis import parser_avis
from ao_collecte.emp.parse_liste import csrf_depuis_page, nb_resultats_depuis_page, parser_cartes
from ao_collecte.emp.plateforme import PLATEFORME_EMP, PlateformeEmp
from ao_collecte.emp.recherche import CriteresEmp, categorie_serveur, famille, mots_serveur
from ao_collecte.mpe.collecte import ResultatCollecte
from ao_collecte.mpe.modele import Consultation
from ao_collecte.profil_metier import ProfilMetier
from ao_collecte.suivi import Suivi, comparer

FX = Path(__file__).parent / "fixtures" / "emp"
AURA = ["01", "03", "07", "15", "26", "38", "42", "43", "63", "69", "73", "74"]
T1, T2, T3 = "2026-09-19T08:00:00+02:00", "2026-09-20T08:00:00+02:00", "2026-09-21T08:00:00+02:00"


def fx(nom: str) -> str:
    return (FX / nom).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------------------------------------------
# gabarits HTML fidèles au site (cartes de résultats, page d'avis) pour les scénarios synthétiques
JOURS_OUVERTE = 60              # échéance encore ouverte, loin devant (pages simulées, sauf clôture explicite)


def date_limite_fr(jours: int = JOURS_OUVERTE, court: bool = False) -> str:
    """« JJ/MM/AAAA à 12h00 » (ou année sur 2 chiffres) à ``jours`` jours de la date d'exécution du test.

    Le collecteur EMP calcule ``statut`` en comparant la date limite à l'instant du scan
    (``collecte.py`` : ``"cloturee" if _depassee(...)``) : une date écrite en dur finit par être dépassée et les
    scénarios « en ligne » basculent en « clôturée » sans que rien n'ait changé dans le code.
    """
    return (datetime.now().astimezone() + timedelta(days=jours)).strftime("%d/%m/%y à 12h00" if court else "%d/%m/%Y à 12h00")


def carte_html(d: dict) -> str:
    url = d.get("url") or f"/appel-offre/auvergne-rhone-alpes/rhone/lyon/{d['id']}/1716"
    rectif = (f'<div class="d-flex mb-0" style="width: 100%;"><a class="footer-form-a footer-rectif" href="{d["rectif"]}">'
              f'<i aria-hidden="true" class="far fa-file-alt"></i>&nbsp; Rectificatif </a></div>') if d.get("rectif") else ""
    grise = lambda n: f'<a class="a-muted"><i aria-hidden="true" class="fas fa-book"></i>&nbsp; {n} </a>' if d.get("grises") else \
        f'<a href={url}#tabs-2 class="notice-a"><i aria-hidden="true" class="fas fa-book"></i>&nbsp; {n} </a>'
    return f'''<div class="box">
        <div class="box-header"><div class="box-header-title"><div class="texttruncate noselect" onclick="$(this).parent().submit();">
            {d.get("intitule", "Travaux divers")}</div></div></div>
        <div class="box-body">
            <div class="box-body-top"><span>{d.get("organisme", "Mairie test")}</span><div class="body-top-action"></div></div>
            <div class="body-middle" id="list-result">
                <div class="col1"><p><i aria-hidden="true" class="coll-ico fas fa-map-marker-alt"></i>{d.get("lieu", "69001 LYON")}</p>
                    <p><i aria-hidden="true" class="coll-ico far fa-file-alt"></i>{d.get("nature", "Travaux")} - {d.get("procedure", "Procédure Adaptée")}</p></div>
                <div class="col3 text-right"><p><i aria-hidden="true" class="coll-ico far fa-clock"></i> Date limite de l'offre :
                    <span class="pink"> {d.get("date_limite", date_limite_fr())} </span></p></div>
            </div>
        </div>
        <div class="box-footer">
            <div class="mb-0" style="width: 100%;"><form method="post" class="d-flex" action="">
                <a href={url} class="notice-a"><i aria-hidden="true" class="far fa-file-alt"></i>&nbsp;Avis</a>
                {grise("RC")} {grise("Dossier")} {grise("Questions")}
                <a href={url}#tabs-5 class="notice-a"><i aria-hidden="true" class="fas fa-file-download"></i>&nbsp; Dépôt </a>
            </form></div>{rectif}
        </div>
    </div>
    </div>'''


def avis_html(d: dict) -> str:
    """Page d'avis natif au format HTML classique (structure de l'onglet AVIS réelle)."""
    lots = " ".join(f"Lot N° {i + 1} - {t}" for i, t in enumerate(d.get("lots", [])))
    corps = d.get("corps") or (f"AVIS D'APPEL PUBLIC À LA CONCURRENCE {d.get('organisme', 'Mairie test')} Référence acheteur : {d.get('reference', 'REF-' + d['id'])} "
                               f"Objet : {d.get('objet', d.get('intitule', 'Travaux divers'))} Type de marché : Travaux Procédure : Procédure adaptée "
                               f"Lieu d'exécution de tous les lots du marché : : {d.get('lieu_exec', '1 rue Test, 69001 Lyon')} "
                               f"Classification CPV : Principale : {d.get('cpv', '45000000')} Forme du marché : Prestation divisée en lots : oui {lots} "
                               f"Conditions de participation Critères : renvoi au R.C. Remise des offres : {d.get('date_limite', date_limite_fr(court=True))} au plus tard. "
                               f"Envoi à la publication le : 15/09/26")
    return f'''<html><body><span id="dataHolder" data-notice_type="AAPC"></span>
    <h1 class="search-h noselect">{d.get("intitule", "Travaux divers")}</h1>
    <div id="tabs"><ul><li><a href="#tabs-1" class="tab-title"> AVIS </a></li></ul>
    <div class="box"><div class="box-header"><div class="box-header-title noselect">{d.get("intitule", "Travaux divers")}</div></div>
    <div class="box-body"><div class="box-body-top"> {d.get("organisme", "Mairie test")} <div class="body-top-action"></div></div>
    <div class="body-middle"><div class="col1"><p><i aria-hidden="true" class="coll-ico fas fa-map-marker-alt" class="notice-ico" ></i> {d.get("lieu", "69001 LYON")} </p>
    <p><i aria-hidden="true" class="coll-ico far fa-file-alt"></i> Travaux - Procédure Adaptée </p></div>
    <div class="col2"><p><i aria-hidden="true" class="coll-ico far fa-clock"></i> Date limite de l'offre : <span class="pink"> {d.get("date_limite_carte", date_limite_fr())} </span></p></div></div></div></div>
    <div id="tabs-1" class="box ui-tabs-panel"><div class="box"><div class="box-header"><div class="box-header-title" style="display: flex;"><div>Avis initial</div></div></div>
    <div class="html"><div class="login-content"><div class="html notice-html-content">{corps}</div></div></div></div></div>
    <div id="tabs-3" class="box ui-tabs-panel"><div class="box"><div class="box-header"><div class="box-header-title">Dossier de consultation</div></div>
    <div class="html">Le téléchargement du dossier de consultation nécessite d'être authentifié</div></div></div>
    <div id="tabs-4" class="box ui-tabs-panel">Questions / réponses L'accès aux questions / réponses nécessite d'être authentifié.</div>
    <div id="tabs-5" class="box ui-tabs-panel">Dépôt de dossier</div></div>
    <script src="https://www.google.com/recaptcha/api.js"></script><div class="g-recaptcha" data-sitekey="x"></div></body></html>'''


class FausseReponse:
    def __init__(self, texte="", json_=None, ctype="text/html; charset=UTF-8", status=200):
        self._json = json_
        self.text = texte if json_ is None else json.dumps(json_, ensure_ascii=False)
        self.content = self.text.encode("utf-8")
        self.headers = {"content-type": "application/json" if json_ is not None else ctype}
        self.status_code = status
        self.encoding = "utf-8"

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._json


class FauxClient(ClientEmp):
    """Serveur simulé : page région réelle (jeton CSRF ``FIXTURE-CSRF``), recherche par mot avec état en « session »
    (category / where / what / page, 10 cartes par page), pages d'avis (fixtures réelles ou gabarit), page reCAPTCHA
    après ``captcha_serveur_apres`` pages d'avis (simulation du quota côté serveur)."""

    def __init__(self, listes: dict[str, list[dict]], avis: dict[str, str] | None = None, plateforme=None, captcha_serveur_apres=20):
        super().__init__(plateforme or PLATEFORME_EMP)
        self.listes, self.avis = listes, avis or {}
        self.captcha_serveur_apres = captcha_serveur_apres
        self.etat = {"category": None, "where": [], "what": [], "page": 1}
        self.journal: list = []
        self.pages_avis_servies = 0

    def _politesse(self):
        pass

    def _envoyer(self, methode, url, **kw):
        self._verifier_url(url, methode)
        self.nb_requetes += 1
        self.journal.append((methode, url, kw.get("data")))
        if methode == "GET" and url == self.plateforme.url_region():
            return FausseReponse(fx("page_region_aura.html"))
        if methode == "POST":
            data = kw["data"]
            assert data["_token"] == "FIXTURE-CSRF", "jeton CSRF attendu"
            for champ in ("category", "where", "what", "page", "tri", "notice_type"):
                if champ in data:
                    v = data[champ]
                    if champ in ("where", "what"):
                        v = json.loads(v)
                    if champ == "page":
                        v = int(v)
                    self.etat[champ] = v
                    if champ != "page":
                        self.etat["page"] = 1
            cartes = self._cartes_courantes()
            p = self.etat["page"]
            tranche = cartes[(p - 1) * 10: p * 10]
            return FausseReponse(json_={"nbResult": len(cartes), "view": "".join(carte_html(d) for d in tranche),
                                        "search": {"filters": {"what": self.etat["what"], "where": self.etat["where"], "category": self.etat["category"]},
                                                   "paginate": {"per_page": 10, "page": p}}})
        # page d'avis
        self.pages_avis_servies += 1
        if self.captcha_serveur_apres is not None and self.pages_avis_servies > self.captcha_serveur_apres:
            return FausseReponse(fx("quota_recaptcha.html"))
        m = re.search(r"/appel-offre/.*/([\w-]+)/\d+$|/appel-offre/.*/(\d+-\d+)$", url)
        ident = (m.group(1) or m.group(2)) if m else None
        if ident in self.avis:
            return FausseReponse(self.avis[ident])
        return FausseReponse(avis_html({"id": ident or "0", "intitule": "Avis synthétique", "lots": ["MACONNERIE"]}))

    def _cartes_courantes(self) -> list[dict]:
        if not self.etat["what"]:
            return []
        out, vus = [], set()
        for mot in self.etat["what"]:
            for d in self.listes.get(mot, []):
                if d["id"] not in vus:
                    vus.add(d["id"])
                    out.append(d)
        return out


def listes_reelles() -> dict[str, list[dict]]:
    """Listes publiques par mot du 19/09 (audit partie C) : 136 candidats, 42 natifs, 94 relayés."""
    j = json.loads(fx("listes_par_mot.json"))
    out = {}
    for mot, v in j.items():
        out[mot] = [{"id": i, "url": d["url"], "intitule": d["intitule"], "date_limite": d["date_limite"],
                     "rectif": d["url"].rsplit("/", 2)[0] + "/9999999/1" if d.get("rectificatif") else None, "grises": d.get("grises", 0) > 0}
                    for i, d in v["cartes"].items()]
    # formes plurielles absentes des listes d'audit : mêmes résultats que la racine (observé : carrelage = carrelages)
    out.setdefault("carrelages", out["carrelage"])
    out.setdefault("faiences", out["faience"])
    return out


def collecte_simulee(client=None, profil=None, options=None, etat_precedent=None, listes=None, avis=None):
    profil = profil or charger_profil_pilote()
    client = client or FauxClient(listes or listes_reelles(), avis)
    options = options or options_emp(profil)
    res = CollecteurEmp(PLATEFORME_EMP, client).collecter(profil, options, etat_precedent)
    return res, client


def scan(res: ResultatCollecte, quand: str) -> ResultatCollecte:
    r = copy.deepcopy(res)
    r.collecte_le = quand
    for c in r.consultations:
        c.collecte_le = quand
        c.calculer_empreintes()
    return r


# ---------------------------------------------------------------------------------------------------------------
class TestPlateformeEtClient(unittest.TestCase):
    def test_urls_cle_natif_relaye(self):
        pf = PLATEFORME_EMP
        self.assertEqual(pf.url_region(), "https://www.e-marchespublics.com/appel-offre/auvergne-rhone-alpes/")
        self.assertEqual(pf.url_recherche(), "https://www.e-marchespublics.com/notices/search/update")
        self.assertEqual(pf.url_avis("/appel-offre/x/y/z/1182786/8570"), "https://www.e-marchespublics.com/appel-offre/x/y/z/1182786/8570")
        self.assertEqual((pf.cle("1182786"), pf.id_depuis_cle("emp:26-89910")), ("emp:1182786", "26-89910"))
        self.assertTrue(pf.est_natif("1182786") and pf.est_relaye("26-89910"))
        self.assertFalse(pf.est_natif("26-89910") or pf.est_relaye("1182786") or pf.est_natif(None))

    def test_garde_fous_urls(self):
        c = ClientEmp(PLATEFORME_EMP)
        for url in ("https://www.e-marchespublics.com/login", "https://www.e-marchespublics.com/dce/captcha",
                    "https://www.e-marchespublics.com/enregistrement/entreprise", "https://www.e-marchespublics.com/notices/tab/rc/1179864",
                    "https://private.e-marchespublics.com/societe/", "https://www.e-marchespublics.com/appel-offre/x/y/z/1/2?enregistrer=1&x"):
            with self.assertRaises(UrlInterdite, msg=url):
                c._verifier_url(url.split("?")[0] if "?" in url else url, "GET") if "?" not in url else c._verifier_url("https://www.e-marchespublics.com/contact/entreprise", "GET")
        with self.assertRaises(UrlInterdite):
            c._verifier_url("https://www.e-marchespublics.com/appel-offre", "POST")
        c._verifier_url("https://www.e-marchespublics.com/appel-offre/auvergne-rhone-alpes/", "GET")
        c._verifier_url("https://www.e-marchespublics.com/appel-offre/auvergne-rhone-alpes/savoie/savoie/26-89910", "GET")
        c._verifier_url("https://www.e-marchespublics.com/notices/search/update", "POST")

    def test_champs_recherche_et_csrf(self):
        c = FauxClient({})
        with self.assertRaises(RuntimeError):          # pas de page région → pas de jeton
            c.recherche("category", "travaux")
        c.page_region()
        self.assertEqual(c.csrf, "FIXTURE-CSRF")
        for champ in ("per_page", "start", "end", "save", "alert", "_token"):
            with self.assertRaises(UrlInterdite):
                c.recherche(champ, "1")
        self.assertEqual(c.recherche("category", "travaux")["nbResult"], 0)

    def test_quota_client_strict(self):
        pf = PlateformeEmp(quota_avis_par_scan=3)
        c = FauxClient({}, plateforme=pf, captcha_serveur_apres=None)
        for i in range(3):
            self.assertIn("Avis synthétique", c.ouvrir_avis(f"/appel-offre/a/b/c/{100 + i}/1"))
        with self.assertRaises(QuotaAtteint):
            c.ouvrir_avis("/appel-offre/a/b/c/104/1")
        self.assertEqual((c.ouvertures_avis, c.pages_avis_servies), (3, 3))   # la 4e page n'a jamais été demandée

    def test_page_recaptcha_arrete_sans_contournement(self):
        c = FauxClient({}, captcha_serveur_apres=2)
        c.ouvrir_avis("/appel-offre/a/b/c/1/1"); c.ouvrir_avis("/appel-offre/a/b/c/2/1")
        with self.assertRaises(QuotaAtteint):
            c.ouvrir_avis("/appel-offre/a/b/c/3/1")
        self.assertTrue(c.captcha_rencontre)
        with self.assertRaises(QuotaAtteint):                  # plus aucune tentative ensuite
            c.ouvrir_avis("/appel-offre/a/b/c/4/1")
        self.assertEqual(c.pages_avis_servies, 3)
        self.assertTrue(est_page_quota(fx("quota_recaptcha.html")))
        self.assertFalse(est_page_quota(fx("avis_eforms_1179864.html")))    # les pages normales portent aussi un reCAPTCHA (DCE)


class TestParseListe(unittest.TestCase):
    def test_page_region(self):
        h = fx("page_region_aura.html")
        cartes = parser_cartes(h)
        self.assertEqual(len(cartes), 10)
        self.assertEqual(nb_resultats_depuis_page(h), 1848)
        self.assertEqual(csrf_depuis_page(h), "FIXTURE-CSRF")
        k = cartes[3]
        self.assertEqual((k.id, k.natif, k.organisme, k.lieu_libelle, k.categorie, k.procedure, k.date_limite),
                         ("1182786", True, "HALPADES", "74000 ANNECY", "Travaux", "MAPA", "2026-09-30T12:00:00+02:00"))
        self.assertEqual(k.url, "/appel-offre/auvergne-rhone-alpes/haute-savoie/annecy/1182786/8570")
        self.assertIn("Avis", k.onglets)

    def test_fragment_view_et_dedoublonnage(self):
        cartes = parser_cartes(fx("view_travaux_aura_10_cartes.html"))
        self.assertEqual(len(cartes), 10)
        self.assertEqual(len({k.id for k in cartes}), 10)
        self.assertTrue(all(k.date_limite for k in cartes))

    def test_rectificatif_et_liens_grises(self):
        cartes = {k.id: k for k in parser_cartes(fx("page_departement_ain.html"))}
        k = cartes["1179864"]
        self.assertEqual(k.url_rectificatif, "/appel-offre/auvergne-rhone-alpes/ain/bourg-en-bresse/1180188/29957")
        self.assertEqual(k.liens_grises, ["RC", "Dossier", "Questions"])
        self.assertEqual(k.procedure, "AOO")
        self.assertIsNone(cartes["1182461"].url_rectificatif)

    def test_carte_relayee_synthetique(self):
        h = carte_html({"id": "26-89910", "url": "/appel-offre/auvergne-rhone-alpes/savoie/savoie/26-89910", "lieu": "73", "grises": True,
                        "date_limite": "15/10/2026 à 12:00", "procedure": "Appel d'Offres Ouvert"})
        k = parser_cartes(h)[0]
        self.assertEqual((k.id, k.natif, k.lieu_libelle, k.procedure, k.date_limite, k.liens_grises), ("26-89910", False, "73", "AOO", "2026-10-15T12:00:00+02:00", ["RC", "Dossier", "Questions"]))


class TestDatesEtLieux(unittest.TestCase):
    def test_dates(self):
        self.assertEqual(dates.depuis_texte("30/09/2026 à 12h00"), "2026-09-30T12:00:00+02:00")
        self.assertEqual(dates.depuis_texte("12/10/2026 à 12:00"), "2026-10-12T12:00:00+02:00")
        self.assertEqual(dates.depuis_texte("21/09/2026 à 17 h 00"), "2026-09-21T17:00:00+02:00")
        self.assertEqual(dates.depuis_texte("15/10/26 à 12h00"), "2026-10-15T12:00:00+02:00")
        self.assertEqual(dates.depuis_texte("30/09/2026 17:00 +02:00"), "2026-09-30T17:00:00+02:00")
        self.assertEqual(dates.depuis_texte("Envoi le 01/09/26"), "2026-09-01")
        self.assertEqual(dates.depuis_texte("28/10/2032 à 18h00"), "2032-10-28T18:00:00+02:00")
        self.assertIsNone(dates.depuis_texte("Indéterminée"))
        self.assertIsNone(dates.depuis_texte(None))

    def test_lieux_cartes(self):
        self.assertEqual(lieux.codes_depuis_lieu("74000 ANNECY"), ["74"])
        self.assertEqual(lieux.codes_depuis_lieu("01103 BOURG EN BRESSE CEDEX"), ["01"])
        self.assertEqual(lieux.codes_depuis_lieu("73"), ["73"])
        self.assertEqual(lieux.codes_depuis_lieu("20A"), ["2A"])
        self.assertEqual(lieux.codes_depuis_lieu("01 03 07 26"), ["01", "03", "07", "26"])
        self.assertEqual(lieux.codes_depuis_lieu("6 Lyon Cedex 02"), [])          # CP tronqué → inconnu
        self.assertEqual(lieux.codes_depuis_lieu("20600 Bastia"), ["2B"])
        self.assertEqual(lieux.codes_depuis_lieu(None), [])

    def test_lieux_texte(self):
        self.assertEqual(lieux.codes_depuis_texte("Lieu principal d'exécution du marché : Ancien Hôpital de Cuiseaux, Rue du Repos - 71480 Cuiseaux. Code Postal : 75001"), ["71"])
        self.assertEqual(lieux.codes_depuis_texte("2.1.2 Lieu d'exécution Ville : Rillieux-La-Pape Subdivision pays (NUTS) : Rhône ( FRK26 ) Pays : France Adresse postale ( FRK21 )"), ["69"])
        self.assertEqual(lieux.codes_depuis_texte("rien"), [])


class TestParseAvis(unittest.TestCase):
    def test_eforms_lots_cpv_reference_rectificatif(self):
        a = parser_avis(fx("avis_eforms_1179864.html"))
        self.assertEqual(a.format, "eforms")
        self.assertEqual((a.organisme, a.lieu_libelle, a.categorie, a.procedure_libelle), ("DYNACITE", "01103 BOURG EN BRESSE CEDEX", "Service", "Appel d'Offres Ouvert"))
        self.assertEqual((a.date_limite, a.date_publication, a.reference), ("2026-09-30T17:00:00+02:00", "2026-08-27", "ATMO_RILLIEUX_LA_ROUE"))
        self.assertEqual(a.cpv, ["71300000"])
        self.assertEqual(len(a.lots), 1)
        self.assertEqual((a.lots[0].numero, a.lots[0].cpv, a.lots[0].lieu), (1, ["71300000"], "Rillieux-La-Pape FRK26"))
        self.assertTrue(a.lots[0].intitule.startswith("Assistance Technique"))
        self.assertEqual(a.lieux_execution, ["69"])
        self.assertEqual(a.liens_externes, ["https://marchespublics.ain.fr"])          # consultation relayée depuis l'Ain
        self.assertEqual(a.url_rectificatif, "/appel-offre/auvergne-rhone-alpes/ain/bourg-en-bresse/1180188/29957")
        self.assertEqual(a.dossier, "indisponible")

    def test_html_classique_lots(self):
        a = parser_avis(fx("avis_html_1180849.html"))
        self.assertEqual(a.format, "html")
        self.assertEqual([l.intitule for l in a.lots][6], "CARRELAGE CHAPE FAIENCE")
        self.assertEqual([l.numero for l in a.lots], list(range(1, 10)))
        self.assertEqual((a.cpv, a.lieux_execution, a.date_limite, a.date_publication), (["45212000"], ["03"], "2026-09-22T12:00:00+02:00", "2026-09-01"))
        self.assertEqual(a.objet, "REHABILITATION SALLE POLYVALENTE")
        self.assertEqual(a.liens_externes, ["http://www.marches-publics.info"])

    def test_relais_presse_bissy(self):
        a = parser_avis(fx("avis_html_bissy_1183026.html"))
        self.assertEqual((a.format, a.reference, a.organisme), ("html", "24MG040-5", "Le Tout Lyon"))
        self.assertEqual([(l.numero, l.intitule) for l in a.lots], [(17, "Chapes - carrelage - faïence")])
        self.assertEqual(a.liens_externes, ["http://www.savoie.fr/marches-publics"])

    def test_pdf_externe_non_disponible_quota(self):
        p = parser_avis(fx("avis_pdf_1180690.html"))
        self.assertEqual((p.format, p.texte, p.lots, p.organisme, p.date_limite), ("pdf", "", [], "HALPADES", "2026-09-25T12:00:00+02:00"))
        self.assertEqual(p.dossier, "authentifie")
        self.assertEqual(parser_avis(fx("avis_externe_26-89910.html")).format, "externe")
        self.assertEqual(parser_avis(fx("avis_non_disponible_1181798.html")).format, "non_disponible")
        q = parser_avis(fx("quota_recaptcha.html"))
        self.assertEqual((q.format, q.lots), ("quota", []))
        self.assertEqual(parser_avis("").format, "inconnu")

    def test_avis_synthetique(self):
        a = parser_avis(avis_html({"id": "1", "intitule": "Réhabilitation", "lots": ["GROS OEUVRE", "CARRELAGE - FAIENCE"], "cpv": "45431000",
                                   "reference": "2026-01", "lieu_exec": "12 rue X, 74000 Annecy", "date_limite": "30/10/26 à 12h00"}))
        self.assertEqual((a.format, a.reference, a.cpv, a.lieux_execution), ("html", "2026-01", ["45431000"], ["74"]))
        self.assertEqual([l.intitule for l in a.lots], ["GROS OEUVRE", "CARRELAGE - FAIENCE"])


class TestRecherche(unittest.TestCase):
    def test_mots_serveur_depuis_profil_interne(self):
        profil = charger_profil_pilote()
        self.assertEqual(mots_serveur(profil), ["carrelage", "carrelages", "faience", "faiences", "sol", "sols", "chape", "chapes"])
        crit = criteres_depuis_profil(profil)
        self.assertEqual((crit.categorie, crit.departements), ("travaux", AURA))     # 12 départements du profil interne, Cantal inclus, pas de 71
        self.assertEqual([famille(m) for m in crit.mots], ["carrelage", "carrelage", "faience", "faience", "sol", "sol", "chape", "chape"])
        self.assertEqual((categorie_serveur("Travaux"), categorie_serveur("Services"), categorie_serveur(None)), ("travaux", "service", "tous"))
        self.assertEqual((priorite_enrichissement(["sol"]), priorite_enrichissement(["carrelage", "sol"]), priorite_enrichissement(["chape"])), (2, 1, 1))

    def test_pagination_union_et_mots_responsables(self):
        res, client = collecte_simulee(options=OptionsEmp(criteres=criteres_depuis_profil(charger_profil_pilote()), ouvrir_avis=False))
        st = res.stats
        self.assertEqual((st["candidats"], st["natifs"], st["relayes_exclus"]), (42, 42, 94))    # union dédoublonnée (audit §27), relayés exclus
        self.assertEqual(st["recherches"]["carrelage"]["nbResult"], 80)
        self.assertEqual(st["recherches"]["carrelage"]["pages"], 8)
        self.assertEqual(st["recherches"]["sols"]["pages"], 9)
        self.assertEqual(st["sol_seulement_serveur"], 11)              # 46 « sol seul » dont 11 natifs (audit §27)
        self.assertEqual(st["liste_lignes"], 42)
        self.assertGreater(st["resultats_bruts"], 136)
        c = next(x for x in res.consultations if x.id == "1181360")
        self.assertEqual(c.complement["mots_serveur"], ["carrelage", "carrelages", "chapes", "faience", "faiences"])
        self.assertEqual(c.complement["familles"], ["carrelage", "chape", "faience"])
        self.assertFalse(c.complement["sol_seulement_serveur"])
        self.assertEqual(client.etat["where"], AURA)
        self.assertEqual(client.etat["category"], "travaux")
        self.assertEqual(client.ouvertures_avis, 0)


class TestCollecteSimulee(unittest.TestCase):
    def setUp(self):
        self.profil = charger_profil_pilote()
        self.avis = {"1180849": fx("avis_html_1180849.html"), "1183026": fx("avis_html_bissy_1183026.html"), "1180690": fx("avis_pdf_1180690.html"),
                     "1181798": fx("avis_non_disponible_1181798.html"),
                     "1181360": avis_html({"id": "1181360", "intitule": "Habitat et metropole : rehabilitation d'immeubles de logements",
                                           "lots": ["Gros oeuvre", "Carrelage-faïence", "Peinture"], "cpv": "45000000", "lieu_exec": "12 rue Paris, 69003 Lyon"})}

    def test_scan_complet_quota_backlog_niveaux(self):
        res, client = collecte_simulee(avis=self.avis, profil=self.profil)
        st = res.stats
        self.assertEqual(st["avis_ouverts"], 20)
        self.assertEqual(client.ouvertures_avis, 20)
        self.assertTrue(st["quota_atteint"] and not st["captcha_rencontre"])
        # profil v3 (21/09/2026) : « sol » seul dans le titre n'est plus qualifiant (signal conditionnel) → 2 natifs de plus au backlog
        # (1174977 « centrale photovoltaïque au sol », 1181861 « domaine hemera … sol ») : 39 → 41 titres muets, 3 → 1 qualifiable par le titre
        self.assertEqual(st["backlog_avant"], 41)                       # natifs à titre muet (audit §27 : 39 + 2 « sol » seul)
        self.assertEqual(st["backlog_apres"], 21)
        self.assertEqual(st["qualifiables_titre"], 1)                   # 1 natif (les 6 relayés qualifiés par le titre sont exclus)
        self.assertEqual((st["candidats"], st["relayes_exclus"], st["relayes"]), (42, 94, 0))
        self.assertFalse(any(PLATEFORME_EMP.est_relaye(c.id) for c in res.consultations))   # jamais un « 26-… » enregistré
        self.assertEqual(st["compte"]["etat"], "desactive")             # aucun client connecté implicite avec un client simulé
        self.assertFalse(st["dossiers_ouverts"])
        self.assertEqual(st["objets_egaux_au_texte"], 0)
        self.assertEqual(sum(1 for c in res.consultations if c.complement["natif"] and c.complement["titre_suffit"]), 1)
        # ordre déterministe : les 20 ouvertures sont toutes de priorité 1, par date limite… non : par date de première détection
        # (identique au premier scan) puis identifiant → priorité 1 puis identifiant croissant
        ouverts = [c for c in res.consultations if c.complement.get("priorite_ouverture")]
        self.assertTrue(all(c.complement["priorite_ouverture"] == 1 for c in ouverts))
        ordre = [re.search(r"/(\d+)/\d+$", u).group(1) for m, u, _ in client.journal if m == "GET" and re.search(r"/\d+/\d+$", u)]
        self.assertEqual(ordre, sorted(ordre))                          # même date de détection → identifiant croissant
        self.assertEqual(len(ordre), 20)
        # aucun candidat perdu : tous les natifs non ouverts restent enregistrés, jamais « hors métier »
        non_ouverts = [c for c in res.consultations if c.complement["natif"] and c.complement["enrichissement"]["etat"] == "non_tente"]
        incomplets = [c for c in non_ouverts if not c.complement["titre_suffit"]]
        self.assertEqual((len(non_ouverts), len(incomplets)), (22, 21))      # 21 du backlog + 1 qualifié par le titre (enrichi plus tard)
        exclus = [c for c in incomplets if c.profil.get("exclusions")]     # exclusion métier « accord-cadre » (21/09/2026) : conservé, non retenu
        self.assertEqual([c.cle for c in exclus], ["emp:1172656"])
        self.assertFalse(exclus[0].profil["correspond"]); self.assertIn("exclusion : accord-cadre", exclus[0].profil["raisons_rejet"])
        self.assertTrue(all(c.profil["correspond"] and c.profil["niveau"] == "candidat_incomplet" for c in incomplets if c not in exclus))
        self.assertTrue(all(c.profil["niveau"] == "confirme" for c in non_ouverts if c.complement["titre_suffit"]))
        self.assertTrue(all("recherche_serveur" in c.profil["criteres"] for c in res.consultations))
        # niveaux
        c = next(x for x in res.consultations if x.id == "1180849")        # ouvert au scan 1 : lot 7 CARRELAGE CHAPE FAIENCE
        self.assertEqual((c.profil["niveau"], c.complement["enrichissement"]["etat"], c.complement["format_avis"]), ("confirme", "complet", "html"))
        self.assertIn("lot", c.profil["match_source"])
        self.assertEqual(c.profil["lots_correspondants"], ["CARRELAGE CHAPE FAIENCE"])
        self.assertEqual((c.lieux_execution, c.cpv, c.nb_lots), (["03"], ["45212000"], 9))
        h = next(x for x in res.consultations if x.id == "1181360")        # 22e par identifiant : attendra le scan 2 (backlog)
        self.assertEqual((h.profil["niveau"], h.complement["enrichissement"]["etat"], h.profil["correspond"]), ("candidat_incomplet", "non_tente", True))
        self.assertEqual(h.profil["match_source"], ["recherche_serveur"])
        self.assertEqual(h.lieux_execution, ["69"])                         # lieu de la carte (acheteur) en attendant l'avis
        b = next(x for x in res.consultations if x.id == "1183026")
        self.assertEqual((b.profil["niveau"], b.profil["titre_suffit"], b.reference, b.complement["enrichissement"]["priorite"]), ("confirme", True, None, 4))
        self.assertIn("titre", b.profil["match_source"])
        self.assertFalse(any(x.id in ("26-89516", "26-89910") for x in res.consultations))   # relayés « Abonné » : même Bissy 26-89910 (mots dans le titre) est exclu
        self.assertEqual(st["niveau_confirme"] + st["niveau_non_confirme"] + st["niveau_candidat_incomplet"], 42)
        self.assertEqual(len(res.retenues), 41)                         # 42 candidats natifs, moins « Accord cadre travaux … » (exclusion 21/09/2026)

    def test_pdf_et_non_disponible_ne_bloquent_pas_le_backlog(self):
        listes = {"carrelage": [{"id": "1180690", "url": "/appel-offre/a/b/c/1180690/8570", "intitule": "Tp 2026"},
                                {"id": "1181798", "url": "/appel-offre/a/b/c/1181798/804", "intitule": "Centre d'incendie"}]}
        res, _ = collecte_simulee(listes=listes, avis=self.avis)
        etats = {c.id: c.complement["enrichissement"]["etat"] for c in res.consultations}
        self.assertEqual(etats, {"1180690": "pdf_non_lu", "1181798": "non_disponible"})
        self.assertEqual(res.stats["backlog_apres"], 0)                 # état terminal : pas rouverts au prochain scan
        self.assertTrue(all(c.profil["niveau"] == "candidat_incomplet" for c in res.consultations))
        # scan suivant avec l'état précédent : aucune ouverture
        etat = {c.cle: c.to_dict() for c in res.consultations}
        res2, client2 = collecte_simulee(listes=listes, avis=self.avis, etat_precedent=etat)
        self.assertEqual(client2.ouvertures_avis, 0)

    def test_priorite_metier_puis_anciennete(self):
        listes = {"sol": [{"id": "100", "intitule": "A"}, {"id": "101", "intitule": "B"}],
                  "carrelage": [{"id": "300", "intitule": "C"}, {"id": "200", "intitule": "D"}]}
        pf = PlateformeEmp(quota_avis_par_scan=3)
        client = FauxClient(listes, plateforme=pf)
        # 300 est un ancien candidat (détecté avant 200)
        etat = {"emp:300": {"complement": {"enrichissement": {"etat": "non_tente", "detecte_le": "2026-09-01T00:00:00+02:00"}}},
                "emp:200": {"complement": {"enrichissement": {"etat": "non_tente", "detecte_le": "2026-09-10T00:00:00+02:00"}}}}
        res = CollecteurEmp(pf, client).collecter(self.profil, OptionsEmp(criteres=CriteresEmp("travaux", AURA, ["sol", "carrelage"])), etat)
        ordre = [re.search(r"/(\d+)/\d+$", u).group(1) for m, u, _ in client.journal if m == "GET" and "/appel-offre/" in u and not u.endswith("/")]
        self.assertEqual(ordre, ["300", "200", "100"])               # priorité 1 (carrelage) par ancienneté, puis priorité 2 (sol)
        self.assertEqual(res.stats["backlog_apres"], 1)              # 101 reste en attente

    def test_captcha_serveur_arrete_le_scan_sans_perte(self):
        client = FauxClient(listes_reelles(), self.avis, captcha_serveur_apres=5)
        res, _ = collecte_simulee(client=client, avis=self.avis)
        self.assertTrue(res.stats["captcha_rencontre"])
        self.assertEqual((res.stats["avis_ouverts"], res.stats["avis_demandes"]), (5, 6))
        self.assertEqual(client.pages_avis_servies, 6)                # la 6e page était le reCAPTCHA : plus rien ensuite
        self.assertEqual(res.stats["backlog_apres"], 41 - 5)          # 41 titres muets (profil v3, « sol » seul non qualifiant)
        self.assertEqual(res.stats["candidats"], 42)                  # rien de perdu (natifs)

    def test_sol_strict_fuzzy_et_cpv_lots(self):
        listes = {"carrelage": [{"id": "500", "intitule": "Rénovation"}], "sol": [{"id": "501", "intitule": "Isolation"}, {"id": "502", "intitule": "Réfection"}]}
        avis = {"500": avis_html({"id": "500", "intitule": "Rénovation", "lots": ["Gros oeuvre", "Revêtements - carelage"], "cpv": "45000000"}),
                "501": avis_html({"id": "501", "intitule": "Isolation", "lots": ["Isolation thermique"], "cpv": "45321000"}),
                "502": avis_html({"id": "502", "intitule": "Réfection", "lots": ["Chape fluide et revêtement de sol"], "cpv": "45262321"})}
        res, _ = collecte_simulee(listes=listes, avis=avis)
        p = {c.id: c.profil for c in res.consultations}
        self.assertEqual((p["500"]["niveau"], p["500"]["mots_fuzzy"], p["500"]["mots_trouves"]), ("confirme", ["carrelage"], ["carrelage≈carelage"]))
        self.assertIn("fuzzy", p["500"]["match_source"])
        self.assertEqual((p["501"]["niveau"], p["501"]["mots_trouves"]), ("non_confirme", []))          # « isolation » ≠ « sol » (strict), conservé
        self.assertTrue(p["501"]["correspond"])
        self.assertEqual((p["502"]["niveau"], sorted(p["502"]["mots_trouves"])), ("confirme", ["chapes", "sols"]))
        self.assertEqual([x["code"] for x in p["502"]["cpv_trouves"]], ["45262321"])
        self.assertIn("cpv_consultation", p["502"]["match_source"])
        self.assertFalse(p["502"]["sols_seulement"])

    def test_cloture_par_date_geographie_et_rect(self):
        listes = {"chape": [{"id": "26-1", "url": "/appel-offre/auvergne-rhone-alpes/savoie/savoie/26-1", "lieu": "73", "date_limite": "01/09/2026 à 12:00", "grises": True},
                            {"id": "600", "lieu": "6 Lyon Cedex 02", "rectif": "/appel-offre/auvergne-rhone-alpes/rhone/lyon/601/1716"},
                            {"id": "26-2", "url": "/appel-offre/auvergne-rhone-alpes/herault/herault/26-2", "lieu": "34", "grises": True}]}
        res, _ = collecte_simulee(listes=listes, avis={"600": avis_html({"id": "600", "lots": ["Chape"], "lieu_exec": "Paris 75001"})})
        c = {x.id: x for x in res.consultations}
        self.assertEqual(sorted(c), ["600"])                                # les deux relayés « 26-… » sont exclus
        self.assertEqual(res.stats["relayes_exclus"], 2)
        self.assertEqual(c["600"].statut, "en_ligne")
        self.assertEqual(res.stats["cloturees_date"], 0)
        self.assertEqual((c["600"].profil["zone"], c["600"].lieux_execution), ("hors_zone" if False else c["600"].profil["zone"], ["75"]))
        self.assertEqual(c["600"].profil["zone"], "hors_zone")               # lieu d'exécution lu dans l'avis : Paris
        self.assertFalse(c["600"].profil["correspond"])                      # zone hors AURA : rejet explicite (profil), pas faute de quota
        self.assertTrue(c["600"].rectificatif and c["600"].avis[0]["numero"] == "601")
        self.assertEqual(res.stats["rectificatif"], 1)

    def test_conserver_retenues(self):
        listes = {"chape": [{"id": "26-2", "url": "/appel-offre/auvergne-rhone-alpes/herault/herault/26-2", "lieu": "34", "grises": True}, {"id": "700"}]}
        res, _ = collecte_simulee(listes=listes, options=OptionsEmp(criteres=CriteresEmp("travaux", AURA, ["chape"]), conserver="retenues"))
        self.assertEqual([c.id for c in res.consultations], ["700"])

    def test_connecteur_et_options(self):
        profil = charger_profil_pilote()
        o = options_emp(profil, quota_avis=50)
        self.assertEqual(o.criteres.mots, mots_serveur(profil))
        client = FauxClient(listes_reelles(), self.avis)
        res = collecter_emp(profil, o, client=client)
        self.assertEqual(res.stats["quota_avis"], 20)                       # jamais au-delà du quota de la plateforme
        self.assertEqual(client.ouvertures_avis, 20)


class TestSuiviEmp(unittest.TestCase):
    """Suivi SQLite générique : bootstrap sous quota (scan 1 : 20 ouvertures, scan 2 : reprise du backlog), second scan
    identique, empreintes sans faux changement quand la fiche n'est pas relue, modification, RECT, disparition / réapparition."""

    def setUp(self):
        self.suivi = Suivi(":memory:")
        self.suivi.declarer_plateforme(PLATEFORME_EMP)
        self.profil = charger_profil_pilote()
        self.avis = {"1180849": fx("avis_html_1180849.html"), "1183026": fx("avis_html_bissy_1183026.html"),
                     "1181360": avis_html({"id": "1181360", "intitule": "Habitat et metropole : rehabilitation d'immeubles de logements",
                                           "lots": ["Gros oeuvre", "Carrelage-faïence", "Peinture"], "cpv": "45000000", "lieu_exec": "12 rue Paris, 69003 Lyon"})}
        self.listes = listes_reelles()

    def tearDown(self):
        self.suivi.fermer()

    def _scan(self, quand, listes=None, avis=None, captcha=20):
        etat = etat_precedent_depuis_suivi(self.suivi)
        client = FauxClient(listes or self.listes, avis or self.avis, captcha_serveur_apres=captcha)
        res = CollecteurEmp(PLATEFORME_EMP, client).collecter(self.profil, options_emp(self.profil), etat)
        res = scan(res, quand)
        bilan = self.suivi.enregistrer_scan(res, self.profil.code)
        return res, bilan, client

    def test_bootstrap_39_natifs_en_deux_scans_sans_perte(self):
        # scan 1
        res1, b1, c1 = self._scan(T1)
        self.assertEqual((len(b1.nouveaux), c1.ouvertures_avis), (42, 20))
        self.assertEqual(res1.stats["backlog_avant"], 41)                  # profil v3 : 39 titres muets + 2 titres « sol » seul
        self.assertEqual(res1.stats["backlog_apres"], 21)
        en_base = {l["cle"]: l for l in self.suivi.lister(plateforme="emp")}
        self.assertEqual(len(en_base), 42)
        incomplets = [k for k, l in en_base.items() if json.loads(l["donnees_json"])["complement"].get("enrichissement", {}).get("etat") == "non_tente"
                      and not json.loads(l["donnees_json"])["complement"].get("titre_suffit")]
        self.assertEqual(len(incomplets), 21)                              # conservés en base, jamais rejetés
        self.assertTrue(all(en_base[k]["profil_correspond"] == 1 for k in incomplets if k != "emp:1172656"))   # « Accord cadre … » : exclu (21/09/2026)
        self.assertEqual(en_base["emp:1172656"]["profil_correspond"], 0)
        # scan 2 : reprise du backlog, aucun candidat perdu
        res2, b2, c2 = self._scan(T2)
        self.assertEqual(res2.stats["backlog_avant"], 21)
        self.assertEqual(c2.ouvertures_avis, 20)                            # 20 du backlog (quota) ; 1 reste pour le scan 3
        self.assertEqual(res2.stats["backlog_apres"], 1)
        self.assertEqual(len(b2.nouveaux), 0)
        self.assertEqual(len(b2.clotures) + len(b2.disparus), 0)
        ouverts_1 = {c.id for c in res1.consultations if c.complement.get("priorite_ouverture")}
        ouverts_2 = {c.id for c in res2.consultations if c.complement.get("priorite_ouverture")}
        self.assertEqual(len(ouverts_1 & ouverts_2), 0)                     # jamais deux fois le même
        self.assertEqual(len(ouverts_1 | ouverts_2), 40)
        self.assertTrue({"1181861", "1174977"} & ouverts_2)                    # les 2 titres « sol » seul (backlog, priorité 2) sont ouverts au scan 2
        # le détail lu au scan 1 est conservé au scan 2 (meilleur état connu) : Bissy reste « confirme » sans relecture
        b = next(c for c in res2.consultations if c.id == "1180849")       # lu au scan 1 (priorité 1), non relu au scan 2
        self.assertEqual((b.profil["niveau"], len(b.lots), b.complement["enrichissement"]["etat"]), ("confirme", 9, "complet"))
        self.assertIn("CARRELAGE CHAPE FAIENCE", b.profil["lots_correspondants"])
        self.assertNotIn("1180849", ouverts_2)
        h = next(c for c in res2.consultations if c.id == "1181360")       # cas de contrôle de l'audit : enrichi au scan 2
        self.assertEqual((h.profil["niveau"], h.profil["lots_correspondants"], h.complement["enrichissement"]["etat"]), ("confirme", ["Carrelage-faïence"], "complet"))
        self.assertIn("1181360", ouverts_2)
        # scan 3 : régime courant — plus rien à ouvrir, tout IDENTIQUE
        res3, b3, c3 = self._scan(T3)
        self.assertEqual(c3.ouvertures_avis, 2)                             # le dernier du backlog + le « titre suffit » (1183026), puis plus rien
        self.assertEqual((len(b3.modifies), len(b3.nouveaux)), (0, 0))
        res4, b4, c4 = self._scan("2026-09-22T08:00:00+02:00")
        self.assertEqual(c4.ouvertures_avis, 0)
        self.assertEqual((len(b4.identiques), len(b4.modifies), len(b4.nouveaux)), (42 - res4.stats["cloturees_date"], 0, 0))

    def test_fiche_non_relue_aucun_faux_changement(self):
        listes = {"chape": [{"id": "1183026", "url": "/appel-offre/auvergne-rhone-alpes/rhone/lyon/1183026/1716", "intitule": "Bissy lot 17 chapes",
                             "lieu": "69218 Lyon", "date_limite": date_limite_fr()}]}
        r1, b1, _ = self._scan(T1, listes)
        d1 = json.loads(self.suivi.consultation("emp:1183026")["donnees_json"])
        self.assertEqual(d1["reference"], "24MG040-5")
        # scan 2 : l'avis n'est pas rouvert (état complet) → empreinte identique, aucune version supplémentaire
        r2, b2, c2 = self._scan(T2, listes)
        self.assertEqual(c2.ouvertures_avis, 0)
        self.assertEqual((len(b2.identiques), len(b2.modifies)), (1, 0))
        c = r2.consultations[0]
        self.assertEqual(c.empreinte, r1.consultations[0].empreinte)
        self.assertEqual(self.suivi.consultation("emp:1183026")["version_courante"], 1)
        # comparaison brute : une consultation « carte seule » (lots inconnus) contre la version enrichie → aucun changement
        carte_seule = Consultation(plateforme="emp", id="1183026", org="", intitule="Bissy lot 17 chapes", date_limite=d1["date_limite"], sources=["liste"]).to_dict()
        self.assertEqual(comparer(d1, carte_seule), [])

    def test_modification_rect_disparition_reapparition(self):
        listes = {"chape": [{"id": "1183026", "url": "/appel-offre/auvergne-rhone-alpes/rhone/lyon/1183026/1716", "intitule": "Bissy lot 17 chapes",
                             "lieu": "69218 Lyon", "date_limite": date_limite_fr()}]}
        self._scan(T1, listes)
        # date limite reportée + rectificatif → MODIFIE (date_limite, avis) ; la carte a changé → relecture (priorité 3)
        listes2 = copy.deepcopy(listes)
        listes2["chape"][0].update({"date_limite": date_limite_fr(JOURS_OUVERTE + 7), "rectif": "/appel-offre/auvergne-rhone-alpes/rhone/lyon/1183999/1716"})
        r2, b2, c2 = self._scan(T2, listes2)
        self.assertIn("emp:1183026", b2.modifies)
        champs = {ch.champ for ch in b2.modifies["emp:1183026"]}
        self.assertEqual(champs, {"date_limite", "avis"})
        self.assertEqual(c2.ouvertures_avis, 1)
        self.assertEqual(r2.consultations[0].complement["priorite_ouverture"], 3)
        self.assertEqual(self.suivi.consultation("emp:1183026")["version_courante"], 2)
        # disparition (plus dans les résultats serveur avant la date limite) → DISPARU, puis réapparition → REAPPARU
        r3, b3, _ = self._scan(T3, {"chape": []})
        self.assertEqual(b3.disparus, ["emp:1183026"])
        self.assertEqual(self.suivi.consultation("emp:1183026")["etat"], "disparue")
        r4, b4, _ = self._scan("2026-09-22T08:00:00+02:00", listes2)
        self.assertIn("emp:1183026", b4.reapparus)
        self.assertEqual(self.suivi.consultation("emp:1183026")["etat"], "active")

    def test_relaye_jamais_enregistre(self):
        listes = {"sol": [{"id": "26-7", "url": "/appel-offre/auvergne-rhone-alpes/drome/drome/26-7", "lieu": "26", "date_limite": "07/08/2026 à 16:00", "grises": True},
                          {"id": "26-89910", "url": "/appel-offre/auvergne-rhone-alpes/savoie/savoie/26-89910", "intitule": "Bissy lot 17 chapes carrelage faience", "lieu": "73", "grises": True}]}
        r1, b1, _ = self._scan(T1, listes)
        self.assertEqual((r1.consultations, b1.nouveaux, r1.stats["relayes_exclus"]), ([], [], 2))
        self.assertIsNone(self.suivi.consultation("emp:26-7"))
        self.assertIsNone(self.suivi.consultation("emp:26-89910"))            # même avec les mots du profil dans le titre


if __name__ == "__main__":
    unittest.main()
