"""Connecteur e-marchespublics — espace connecté (lecture seule), objet propre, lots, fusion public + privé, purge ciblée.
Hors ligne : fixtures = pages « Mes alertes reçues » du 19/09/2026 (masquées), avis connectés FNS / relais presse de l'audit,
page de connexion (structure). Aucun accès réseau, aucun identifiant réel : les identifiants sont simulés (``identifiants_fn``)
et le client simulé refuse toute URL hors liste blanche exactement comme le vrai client (seul l'envoi HTTP est remplacé).

Garanties testées (décisions du propriétaire, 19/09/2026) : jamais ``objet = texte intégral`` ; exclusion des ``26-…`` et des lignes
Source = Abonné ; parsing des lignes Gratuit ; UUID Dossier lu **sans** ouvrir le Dossier ; lots pertinents = lots qui correspondent ;
client privé refusant toute écriture ; fonctionnement sans identifiants ; fusion public + privé ; quota commun ≤ 20.
"""
import json
import re
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))     # purger_emp_relayes (script, importé pour le test de purge)

from ao_collecte.connecteurs.emp import charger_profil_pilote, collecter_emp, options_emp
from ao_collecte.emp.client import ClientEmp, CompteurQuota, QuotaAtteint, UrlInterdite
from ao_collecte.emp import collecte as emp_collecte
from ao_collecte.emp.collecte import CollecteurEmp, OptionsEmp

# Horloge FIGÉE au moment de la capture des fixtures (19/09/2026) : les dates limites des alertes (ex. 21/09/2026 10h00) sont comparées
# à « maintenant » par le connecteur ; sans cela, les compteurs Gratuit « en cours » diminuent avec le temps (constaté le 21/09/2026).
HORLOGE_FIXTURES = "2026-09-19T12:00:00+02:00"
_horloge = mock.patch.object(emp_collecte, "_maintenant", return_value=HORLOGE_FIXTURES)


def setUpModule():
    _horloge.start()


def tearDownModule():
    _horloge.stop()
from ao_collecte.emp.parse_alertes import LigneAlerte, a_page_suivante, compteurs, lots_depuis_infobulle, parser_alertes
from ao_collecte.emp.parse_avis import (LONGUEUR_MAX_OBJET, est_page_captcha_prive, est_page_connexion, lots_depuis_texte, objet_depuis_texte,
                                        parser_avis, parser_avis_prive, parser_texte)
from ao_collecte.emp.plateforme import PLATEFORME_EMP, PlateformeEmp
from ao_collecte.emp.prive import ClientEmpPrive, ErreurEspacePrive, IdentifiantsAbsents, identifiants
from ao_collecte.suivi import Suivi
from tests.test_emp import FauxClient, FausseReponse, avis_html, fx, listes_reelles, scan

FXP = Path(__file__).parent / "fixtures" / "emp" / "prive"
P = "https://private.e-marchespublics.com"
UUID_1182792 = "00000000-0000-4000-8000-000000000007"   # UUID synthétique (fixture masquée le 19/09/2026)
T1, T2 = "2026-09-19T18:00:00+02:00", "2026-09-20T18:00:00+02:00"


def fxp(nom: str) -> str:
    return (FXP / nom).read_text(encoding="utf-8")


def faux_identifiants():
    return "utilisateur-test", "mot-de-passe-test"


def sans_identifiants():
    raise IdentifiantsAbsents("EMP_LOGIN / EMP_PASSWORD non configurés")


class FauxClientPrive(ClientEmpPrive):
    """Espace connecté simulé : page de connexion réelle (structure), atterrissage « Bienvenue », pages d'alertes (fixtures),
    avis connectés (fixtures ou gabarit). Les garde-fous sont ceux du vrai client ; seul ``_envoyer`` est remplacé."""

    def __init__(self, pages_alertes=None, avis=None, plateforme=None, quota=None, identifiants_fn=faux_identifiants, captcha_apres=None):
        super().__init__(plateforme or PLATEFORME_EMP, quota=quota, identifiants_fn=identifiants_fn)
        self.pages_alertes = pages_alertes if pages_alertes is not None else [fxp("alertes_p1_gratuit_clos.html"), fxp("alertes_p19_derniere.html")]
        self.avis = avis or {}
        self.captcha_apres = captcha_apres
        self.pages_avis_servies = 0
        self.donnees_post: list = []

    def _politesse(self):
        pass

    def _envoyer(self, methode, url, **kw):
        self._verifier_url(url, methode)
        self.nb_requetes += 1
        self.journal.append((methode, url, 200, 0))
        if methode == "POST":
            self.donnees_post.append(sorted(kw.get("data", {})))
            return FausseReponse("<html><body>Bienvenue [NOM MASQUÉ] <a href='index.php?rub=alertes_recues'>Mes alertes reçues</a></body></html>")
        if url.startswith(self.plateforme.url_connexion()):
            return FausseReponse(fxp("page_connexion.html"))
        m = re.search(r"rub=alertes_recues&page=(\d+)", url)
        if m:
            n = int(m.group(1))
            page = self.pages_alertes[n - 1] if n <= len(self.pages_alertes) else "<html></html>"
            # la dernière page simulée ne propose pas de page suivante
            if n == len(self.pages_alertes):
                page = re.sub(r"rub=alertes_recues[^'\"]*page=%d\b" % (n + 1), "rub=alertes_recues&page=%d" % n, page)
            return FausseReponse(page)
        m = re.search(r"/societe/avis_(\d+)\.html$", url)
        if m:
            self.pages_avis_servies += 1
            if self.captcha_apres is not None and self.pages_avis_servies > self.captcha_apres:
                return FausseReponse("<html><body>merci de confirmer que vous n'êtes pas un robot <div class='g-recaptcha'></div></body></html>")
            ident = m.group(1)
            if ident in self.avis:
                return FausseReponse(self.avis[ident])
            return FausseReponse(avis_prive_html({"id": ident}))
        raise AssertionError("URL simulée inconnue : " + url)


def avis_prive_html(d: dict) -> str:
    """Page d'avis connectée synthétique au format FNS simplifié (structure réelle de l'en-tête et de la Section 5)."""
    lots = " ".join(f'<span><i>Description du lot :</i><br/>Lot {i + 1:02d} : {t}</span><br/><span><i><i>CPV </i> - Objet principal : {c}.<br></i></span>'
                    f'<span><i>Lieu d\'exécution du lot :</i> 1 rue Test - 69001 Lyon.</span><br/>' for i, (t, c) in enumerate(d.get("lots", [("Gros oeuvre", "45223220")])))
    doss = (f'<a href="dossier_de_consultation_electronique_{d["uuid"]}.html?ong=alerte">Dossier</a>' if d.get("uuid")
            else '<span style="color: #999999">Dossier</span>')
    return f'''<html><body><table><tr><td><a href="avis_{d["id"]}.html?ong=alerte">Avis</a> {doss}</td></tr></table>
    <TABLE><TR><TD class="titre_AAPC">Objet du marché</TD><TD COLSPAN=6 class="titre_AAPC"><B>{d.get("organisme", "Mairie test")} - {d.get("intitule", "Travaux divers")}</B></TD></TR>
    <TR><TD>Type procédure</TD><TD COLSPAN=6>Avis d'appel public à concurrence (Proc.Adapt.)</TD></TR>
    <TR><TD>Référence</TD><TD COLSPAN=6>{d.get("reference", "REF-" + d["id"])}</TD></TR>
    <TR><TD>Identifiant système</TD><TD COLSPAN=6>{d["id"]}</TD></TR><TR><TD>Catégorie</TD><TD COLSPAN=6>travaux</TD></TR>
    <TR><TD>Date envoi publication</TD><TD COLSPAN=4>16/09/2026</TD><TD COLSPAN=2>Source : https://www.e-marchespublics.com</TD></TR></TABLE>
    <table id="annonce"><tbody><tr><td><fieldset><legend>Aperçu de l'annonce</legend><h4>FNS SIMPLIFIÉ AVIS DE MARCHÉ</h4>
    <div id="I"><h4>Section 1 : Identification de l'acheteur</h4><span>Nom complet de l'acheteur : {d.get("organisme", "Mairie test")}</span></div>
    <div id="IV"><h4>Section 4 : Identification du marché</h4><span><i>Intitulé du marché :</i> {d.get("intitule", "Travaux divers")}</span><br/>
    <div><i><i>CPV </i> - Objet principal : {d.get("cpv", "45000000")}.<br></i></div><span><i>Type de marché :</i> Travaux</span><br/>
    <span><i>Description succincte du marché :</i> {d.get("description", "Description du projet.")}</span><br/>
    <span><i>Lieu principal d'exécution du marché :</i> 1 rue Test - 69001 Lyon.</span></div>
    <div id="V"><h4>Section 5 : Lots</h4>{lots}</div><div id="VI"><h4>Section 6 : Informations complémentaires</h4></div>
    </fieldset></td></tr></tbody></table><!--endprint--></body></html>'''


# ---------------------------------------------------------------------------------------------------------------
class TestParseAlertes(unittest.TestCase):
    def test_page_gratuit_et_clos(self):
        h = fxp("alertes_p1_gratuit_clos.html")
        L = parser_alertes(h)
        self.assertEqual(len(L), 10)
        self.assertTrue(all(l.gratuit for l in L))
        self.assertEqual(compteurs(h), {"gratuits_affiches": 9, "premium_affiches": 51})
        self.assertTrue(a_page_suivante(h, 1))
        d = {l.id: l for l in L}
        c = d["1182792"]                                            # Cuiseaux : hébergé, Dossier actif, UUID stable
        self.assertEqual((c.source, c.departement, c.parution, c.organisme), ("Gratuit", "71", "2026-09-16", "Mairie de CUISEAUX"))
        self.assertEqual((c.date_limite, c.clos, c.heberge_emp, c.relais), ("2026-10-15T12:00:00+02:00", False, True, False))
        self.assertEqual(c.dossier_uuid, UUID_1182792)
        self.assertEqual(sorted(c.actions), ["Avis", "Dossier", "Dépots", "Formulaires", "Historique", "Questions"])
        self.assertEqual(c.actions_grisees, [])
        self.assertEqual(c.url_avis, "avis_1182792.html?ong=alerte")
        r = d["1183026"]                                            # Le Tout Lyon : Gratuit relais presse, Dossier grisé
        self.assertEqual((r.heberge_emp, r.relais, r.dossier_uuid, r.actions_grisees), (False, True, None, ["Dossier", "Dépots", "Questions"]))
        k = d["1177864"]                                            # Clos : pas d'étoile, Dossier grisé, date en rouge
        self.assertTrue(k.clos and k.date_fin_depassee_affichee and "Dossier" in k.actions_grisees and k.dossier_uuid is None)
        self.assertEqual(k.date_limite, "2026-09-18T12:00:00+02:00")
        # infobulle en texte libre (mots-clés) → aucun lot inventé ; le texte reste disponible
        v = d["1180116"]
        self.assertTrue(v.lots_infobulle and v.lots_infobulle.startswith("Plâtrerie peinture papier peint carrelage"))
        self.assertEqual(v.lots, [])

    def test_page_abonne_rect_ignorables(self):
        h = fxp("alertes_p5_abonne_rect.html")
        L = parser_alertes(h)
        self.assertEqual(len(L), 10)
        A = [l for l in L if l.abonne]
        self.assertTrue(A)
        for l in A:                                                  # identifiants « 26-… », organisme « Accès abonnés », liens payants
            self.assertTrue(l.id is None or PLATEFORME_EMP.est_relaye(l.id))
            self.assertEqual(l.organisme, "Accès abonnés")
            self.assertTrue(all("option_payante" in u for u in l.actions.values()))
            self.assertIsNone(l.dossier_uuid)
        self.assertTrue(any(l.rectificatif for l in A))              # lignes « RECT » (toutes Abonné dans cet échantillon)

    def test_derniere_page(self):
        h = fxp("alertes_p19_derniere.html")
        self.assertEqual(len(parser_alertes(h)), 3)
        self.assertFalse(a_page_suivante(h, 19))

    def test_lots_infobulle_formats(self):
        lots = lots_depuis_infobulle("- Lot 1 : Lot 02 : Désamiantage/Démolition- Lot 2 : Lot 08 : Revêtements des sols- Lot 3 : Lot 010 : Chauffage")
        self.assertEqual([(l.numero, l.intitule) for l in lots], [(2, "Désamiantage/Démolition"), (8, "Revêtements des sols"), (10, "Chauffage")])
        lots = lots_depuis_infobulle("- Lot n° 1: - 129 chemin pré monteux - 74290 Talloires-Montmin : 1 - Déconstruction - désamiantage- Lot n° 2: - 129 chemin - 74290 Talloires : 2 - Terrassement ...Voir annonce")
        self.assertEqual([(l.numero, l.intitule, l.lieu) for l in lots], [(1, "Déconstruction - désamiantage", "129 chemin pré monteux - 74290 Talloires-Montmin"), (2, "Terrassement", "129 chemin - 74290 Talloires")])
        lots = lots_depuis_infobulle("LOT N° 01 - GROS-OEUVRE LOT N° 02 - ÉTANCHÉITÉ LOT N° 06 - REVÊTEMENTS DE SOLS SOUPLES")
        self.assertEqual([(l.numero, l.intitule) for l in lots], [(1, "GROS-OEUVRE"), (2, "ÉTANCHÉITÉ"), (6, "REVÊTEMENTS DE SOLS SOUPLES")])
        self.assertEqual(lots_depuis_infobulle("Travaux Accessibilité Maçonnerie Menuiserie Carrelage Faïence"), [])   # texte libre : aucun lot
        self.assertEqual(lots_depuis_infobulle(None), [])


class TestParseAvisPrive(unittest.TestCase):
    def test_fns_cuiseaux_lots_cpv_dossier(self):
        a = parser_avis_prive(fxp("avis_prive_fns_1182792.html"))
        self.assertEqual((a.format, a.organisme, a.reference, a.identifiant, a.categorie), ("fns", "Mairie de CUISEAUX", "2026_CUISEAUX2_ANCIEN_HOPITAL", "1182792", "Travaux"))
        self.assertEqual(a.intitule, "Réaménagement intérieur du Rez-de-Chaussée de l'ancien hospice de CUISEAUX")
        self.assertEqual(a.objet, "Réaménagement intérieur du Rez-de-Chaussée de l'ancien hospice de CUISEAUX")
        self.assertTrue(a.description and a.description.startswith("projet de requalification"))
        self.assertEqual((a.date_publication, a.date_limite, a.cpv, a.lieux_execution), ("2026-09-16", "2026-10-15T12:00:00+02:00", ["45000000"], ["71"]))
        self.assertEqual((a.dossier, a.source_url), ("actif", "https://www.e-marchespublics.com"))
        self.assertEqual(PLATEFORME_EMP.uuid_dossier(a.url_dossier), UUID_1182792)
        self.assertEqual([(l.numero, l.intitule, l.cpv) for l in a.lots][:2], [(2, "Désamiantage/Démolition", ["45111100"]), (3, "Gros oeuvre/aménagement extérieur", ["45223220"])])
        self.assertEqual(next(l for l in a.lots if l.numero == 8).cpv, ["45432100"])
        self.assertEqual(len(a.lots), 9)
        self.assertNotEqual(a.objet, a.texte)

    def test_fns_talloires_non_disponible_en_public(self):
        a = parser_avis_prive(fxp("avis_prive_fns_1181798.html"))
        self.assertEqual((a.format, a.reference, len(a.lots)), ("fns", "PAPT 8/2026", 19))
        self.assertEqual((a.lots[11].numero, a.lots[11].intitule, a.lots[11].cpv), (12, "Chape - carrelage - faïence", ["45262321"]))
        self.assertEqual(a.liens_externes, ["https://sdis74.e-marchespublics.com"])

    def test_html_relais_presse(self):
        a = parser_avis_prive(fxp("avis_prive_html_1183026.html"))
        self.assertEqual((a.format, a.organisme, a.reference, a.source_url, a.dossier), ("html", "Le Tout Lyon", "24MG040-5", "https://sudest-marchespublics.com", None))
        self.assertEqual(a.objet, "TRAVAUX DE RESTRUCTURATION DU COLLEGE DE BISSY A CHAMBERY (73) - LOT 17 CHAPES - CARRELAGE - FAÏENCE")
        self.assertEqual([(l.numero, l.intitule) for l in a.lots], [(17, "Chapes - carrelage - faïence")])
        self.assertEqual(a.liens_externes, ["http://www.savoie.fr/marches-publics"])

    def test_fns_relais_presse_lots_sans_numero(self):
        """1177356 (Le Tout Lyon, capture du 19/09) : FNS « Section 5 : Informations sur les lots / LOT <nom> Classification CPV » ;
        c'est l'AO de la capture du propriétaire dont l'objet était le texte intégral et les lots absents."""
        a = parser_avis_prive(fxp("avis_prive_fns_relais_1177356.html"))
        self.assertEqual((a.format, a.organisme, a.identifiant, a.reference, a.date_publication), ("fns", "Le Tout Lyon", "1177356", "PO1 44 26 DV", "2026-08-05"))
        self.assertEqual(a.objet, "TIGNIEU JAMEZIEU-OAP SUD SUD-CONSTRUCTION DE 38 LOGEMENTS LOCATIFS")
        self.assertEqual(a.description, "TIGNIEU JAMEZIEU-OAP SUD- Construction de 38 logements locatifs")
        self.assertEqual((a.cpv, a.date_limite, a.lieux_execution, a.dossier, a.source_url), (["45000000"], "2026-09-21T12:00:00+02:00", ["38"], None, "https://sudest-marchespublics.com"))
        self.assertEqual(len(a.lots), 20)
        self.assertEqual([(l.intitule, l.cpv) for l in a.lots if l.intitule in ("Chapes Carrelage", "Sols souples")], [("Chapes Carrelage", ["45262321"]), ("Sols souples", ["45432110"])])
        self.assertTrue(all(l.numero is None for l in a.lots))
        self.assertNotEqual(a.objet, a.texte)

    def test_pages_speciales(self):
        self.assertTrue(est_page_connexion(fxp("page_connexion.html")))
        self.assertFalse(est_page_connexion(fxp("avis_prive_fns_1182792.html")))
        self.assertFalse(est_page_captcha_prive(fxp("avis_prive_fns_1182792.html")))
        self.assertEqual(parser_avis_prive(fxp("page_connexion.html")).format, "connexion")
        self.assertEqual(parser_avis_prive("<html>merci de confirmer que vous n'êtes pas un robot <div class='g-recaptcha'></div></html>").format, "quota")
        self.assertEqual(parser_avis_prive("").format, "inconnu")
        pdf = avis_prive_html({"id": "1180690"}).split('<table id="annonce"')[0] + '<table id="annonce"><tbody><tr><td><a href="/dce/getfile.php?id=1">Téléchargez l&#039;avis d&#039;appel public à concurrence</a></td></tr></tbody></table><!--endprint-->'
        a = parser_avis_prive(pdf)
        self.assertEqual((a.format, a.identifiant, a.lots, a.texte), ("pdf", "1180690", [], ""))     # HALPADES connecté : lien PDF seulement, jamais suivi
        a = parser_avis_prive(avis_prive_html({"id": "42", "intitule": "Réhabilitation", "lots": [("Chape carrelage faïence", "45431000"), ("Peinture", "45442100")], "uuid": UUID_1182792}))
        self.assertEqual((a.format, a.objet, [l.cpv for l in a.lots]), ("fns", "Réhabilitation", [["45431000"], ["45442100"]]))
        self.assertEqual(PLATEFORME_EMP.uuid_dossier(a.url_dossier), UUID_1182792)


class TestObjetEtLots(unittest.TestCase):
    """Jamais objet = texte intégral ; tous les formats de lots observés dans les avis réels (base du 19/09)."""

    TEXTE_1177356 = ("Avis d'appel public à la concurrence TRAVAUX Section 1 : Identification de l'acheteur Nom complet de l'acheteur : SOCIETE DAUPHINOISE POUR "
                     "L'HABITAT (38) 34 avenue de Grugliasco 38130 Echirolles SIRET 05850232900053 Section 2 : Communication Lien vers le profil d'acheteur : "
                     "https://www.marches-securises.fr Identifiant interne de la consultation : PO1 44 26 DV Section 3 : Procédure Type de procédure : Procédure adaptée "
                     "ouverte Date et heure limite de réception des plis : Lundi 21 septembre 2026 - 12:00 Section 4 : Identification du marché Intitulé du marché : "
                     "TIGNIEU JAMEZIEU-OAP SUD SUD-CONSTRUCTION DE 38 LOGEMENTS LOCATIFS Classification CPV : 45000000 Type de marché : Travaux Description succincte du "
                     "marché : TIGNIEU JAMEZIEU-OAP SUD- Construction de 38 logements locatifs Lieu principal d'exécution pour tous les lots : Tignieu Jamezieu-38230 "
                     "Marché alloti : Oui Section 5 : Informations sur les lots LOT Terrassement Classification CPV : 45112500 LOT Gros oeuvre et pompage Classification "
                     "CPV : 45223220 LOT Cloisons Classification CPV : 44112300 LOT Chapes Carrelage Classification CPV : 45262321 LOT Sols souples Classification CPV : "
                     "45432110 LOT Peinture Classification CPV : 45442100 LOT Portes de garages Classification CPV : 45421131 Section 6 : Informations complémentaires "
                     "Visite obligatoire : Non Date d'envoi du présent avis : 05 août 2026")

    def test_objet_intitule_jamais_texte(self):
        a = parser_texte(self.TEXTE_1177356, "html")
        self.assertEqual(a.objet, "TIGNIEU JAMEZIEU-OAP SUD SUD-CONSTRUCTION DE 38 LOGEMENTS LOCATIFS")
        self.assertEqual(a.description, "TIGNIEU JAMEZIEU-OAP SUD- Construction de 38 logements locatifs")
        self.assertEqual(a.reference, "PO1 44 26 DV")               # « Identifiant interne de la consultation : … »
        self.assertNotEqual(a.objet, a.texte)
        self.assertLessEqual(len(a.objet), LONGUEUR_MAX_OBJET)
        self.assertEqual((a.cpv, a.date_publication, a.lieux_execution, a.liens_externes), (["45000000"], "2026-08-05", ["38"], ["https://www.marches-securises.fr"]))
        # lots sans numéro : numero None, ordre conservé, CPV par lot
        self.assertEqual([(l.numero, l.intitule, l.cpv) for l in a.lots],
                         [(None, "Terrassement", ["45112500"]), (None, "Gros oeuvre et pompage", ["45223220"]), (None, "Cloisons", ["44112300"]),
                          (None, "Chapes Carrelage", ["45262321"]), (None, "Sols souples", ["45432110"]), (None, "Peinture", ["45442100"]), (None, "Portes de garages", ["45421131"])])
        # lots pertinents = seulement ceux qui correspondent au profil (mots ou CPV), jamais le texte général
        from ao_collecte.mpe.modele import Consultation
        c = Consultation(plateforme="emp", id="1177356", org="", intitule="Societe dauphinoise pour l'habitat : tignieu", objet=a.objet, lots=a.lots, cpv=a.cpv,
                         categorie="Travaux", lieux_execution=["38"])
        r = charger_profil_pilote().appliquer(c)
        self.assertEqual(r["lots_correspondants"], ["Chapes Carrelage", "Sols souples"])
        self.assertEqual(sorted(r["champs_source"]), ["carrelage", "chapes", "sols"])
        self.assertTrue(all(v == ["lot"] for v in r["champs_source"].values()))

    def test_variantes_objet(self):
        self.assertEqual(objet_depuis_texte("Nom et adresse … Objet du marché : TRAVAUX DE REHABILITATION DE 2 IMMEUBLES Lieu d'exécution et de livraison : Saint-Chamond"),
                         "TRAVAUX DE REHABILITATION DE 2 IMMEUBLES")
        self.assertEqual(objet_depuis_texte("IDENTIFICATION DU MARCHE Objet du marché de travaux et lieu d'exécution : Construction de 4 logements à CHAZEY-SUR-AIN (01150). Identifiant interne de la consultation : 2026-CN"),
                         "Construction de 4 logements à CHAZEY-SUR-AIN (01150)")
        self.assertEqual(objet_depuis_texte("Référence acheteur : 24MG040-5 Objet : REHABILITATION SALLE POLYVALENTE Procédure : Procédure adaptée"), "REHABILITATION SALLE POLYVALENTE")
        self.assertIsNone(objet_depuis_texte("AVIS D'APPEL PUBLIC A LA CONCURRENCE sans intitulé reconnaissable"))
        self.assertIsNone(objet_depuis_texte("Objet : " + "x" * 700 + " Procédure : ouverte"))     # trop long pour être un intitulé
        for nom in ("avis_html_1180849.html", "avis_html_bissy_1183026.html", "avis_eforms_1179864.html"):
            a = parser_avis(fx(nom))
            self.assertTrue(a.objet and a.objet != a.texte and len(a.objet) <= LONGUEUR_MAX_OBJET, nom)
        a = parser_avis(fx("avis_eforms_1179864.html"))
        self.assertTrue(a.objet.startswith("Assistance Technique"))
        self.assertTrue(a.description.startswith("Assistance Technique"))

    def test_formats_de_lots(self):
        f = lambda t: [(l.numero, l.intitule) for l in lots_depuis_texte(t)]
        self.assertEqual(f("Nature et désignation des lots : Lot(s) 1 Gros Œuvre - Démolition, Lot(s) 2 Charpente Lot(s) 9 Chapes - Carrelages - Faïences Lot(s) 10 Sols souples Caractéristiques principales : Des variantes"),
                         [(1, "Gros Œuvre - Démolition"), (2, "Charpente"), (9, "Chapes - Carrelages - Faïences"), (10, "Sols souples")])
        self.assertEqual(f("Lot 1 : Plâtrerie, peinture, carrelage, faïence & sols Lot 2 : Plomberie Lot 3 : Electricité Type d'avis : AAPC"),
                         [(1, "Plâtrerie, peinture, carrelage, faïence & sols"), (2, "Plomberie"), (3, "Electricité")])
        self.assertEqual(f("La consultation est divisée en 3 lots : - Lot 1 “DESAMIANTAGE” - Lot 2 “CARRELAGE - FAIENCE” - Lot 3 “SOLS SOUPLES” Conditions de participation"),
                         [(1, "DESAMIANTAGE"), (2, "CARRELAGE - FAIENCE"), (3, "SOLS SOUPLES")])
        self.assertEqual(f("Désignation des lots : 02 - Maçonnerie - Gros œuvre 03 - Charpente - Couverture 09 - Carrelages - Faïences 10 - Sols minces PVC Modalité d'attribution : lots séparés"),
                         [(2, "Maçonnerie - Gros œuvre"), (3, "Charpente - Couverture"), (9, "Carrelages - Faïences"), (10, "Sols minces PVC")])
        self.assertEqual(f("Lot(s) / Désignation / Estimation E HT : 01 DÉMOLITION - PLÂTRERIE - PEINTURE 67 744.73 E 02 MENUISERIES INTÉRIEURES - SOLS SOUPLES 26 974.30 E Variantes autorisées : oui"),
                         [(1, "DÉMOLITION - PLÂTRERIE - PEINTURE"), (2, "MENUISERIES INTÉRIEURES - SOLS SOUPLES")])
        self.assertEqual(f("Section 5 : Lots Description du lot : LOT 7: REVÊTEMENTS DE SOL SOUPLE ET MURAL CPV - Objet principal : 45432111. Lieu d'exécution du lot : CH Description du lot : LOT 8: PLOMBERIE CPV - Objet principal : 45331000. Section 6"),
                         [(7, "REVÊTEMENTS DE SOL SOUPLE ET MURAL"), (8, "PLOMBERIE")])
        lots = lots_depuis_texte("Lot n° 1- TCE RELOCATION : Regroupe les prestations des lots 2,3,4 et 5. Lot n° 3-EMBELLISSEMENT : Peinture - revêtements de sols. Lot n° 4-PLOMBERIE : PLOMBERIE. Crit")
        self.assertEqual([(l.numero, l.intitule) for l in lots], [(1, "TCE RELOCATION"), (3, "EMBELLISSEMENT"), (4, "PLOMBERIE")])
        self.assertTrue(lots[1].description.startswith("Peinture"))
        self.assertEqual(f("Le marché a pour objet le renouvellement du revêtement du terrain de football."), [])          # marché unique : aucun lot inventé
        for l in lots_depuis_texte(self.TEXTE_1177356):
            self.assertLessEqual(len(l.intitule), 200)


class TestClientPrive(unittest.TestCase):
    def test_garde_fous(self):
        c = ClientEmpPrive(PLATEFORME_EMP, identifiants_fn=faux_identifiants)
        for u in (P + "/acces_membre_entreprise?pack=8570&force_legacy=1", P + "/societe/", P + "/societe/index.php?rub=alertes_recues&page=3", P + "/societe/avis_1182792.html"):
            c._verifier_url(u, "GET")
        c._verifier_url(P + "/acces_membre_entreprise?pack=8570&force_legacy=1", "POST")
        interdites = [P + f"/societe/dossier_de_consultation_electronique_{UUID_1182792}.html", P + "/dce/getfile.php?id=4594574",
                      P + "/societe/index.php?rub=alertes_recues&page=1&f=1182786", P + "/societe/index.php?rub=alertes_recues&page=1&procedure_trash=1182786&source_id_annonce=1_&id_procedure=1182786",
                      P + "/societe/memo_pop.php?id_avis=1182786", P + "/societe/deposer_une_offre_par_voie_electronique_1182786.html",
                      P + "/societe/index.php?avis=1182786&type=question&rub=question&ong=alerte", P + "/societe/index.php?ong=alerte&avis=1182786&rub=journal",
                      P + "/societe/index.php?avis=1182786&rub=formulaire&ong=alerte", P + "/societe/index.php?rub=alertes_options&action=1",
                      P + "/societe/index.php?rub=alertes_valide", P + "/societe/index.php?rub=verify_auth_information", P + "/societe/option_payante.html?ong=alerte",
                      P + "/societe/index.php?rub=rech_auto", P + "/societe/index.php?rub=profil_veille", P + "/societe/index.php?rub=moncompte",
                      P + "/societe/index.php?rub=ma_corbeille", P + "/societe/avis_1182792.html?ong=alerte", P + "/societe/div_ajax/les_requetes.php",
                      "https://www.e-marchespublics.com/appel-offre/", "http://private.e-marchespublics.com/societe/"]
        for u in interdites:
            with self.assertRaises(UrlInterdite, msg=u):
                c._verifier_url(u, "GET")
        for u in (P + "/societe/index.php?rub=alertes_recues", P + "/societe/div_ajax/les_requetes.php", P + "/societe/"):
            with self.assertRaises(UrlInterdite, msg=u):
                c._verifier_url(u, "POST")
        with self.assertRaises(UrlInterdite):
            c._verifier_url(P + "/societe/", "DELETE")

    def test_connexion_alertes_avis_et_quota_commun(self):
        quota = CompteurQuota(3)
        c = FauxClientPrive(quota=quota)
        self.assertFalse(c.connecte)
        with self.assertRaises(ErreurEspacePrive):
            c.page_alertes(1)
        self.assertTrue(c.connecter())
        self.assertEqual(c.donnees_post, [sorted(["login", "pwd"])])           # seuls les champs du formulaire, un seul POST
        L = parser_alertes(c.page_alertes(1))
        self.assertEqual(len(L), 10)
        # ouverture d'avis sous le quota commun : la 4e page n'est jamais demandée
        for i in ("1182792", "1181798", "1180116"):
            self.assertIn("Identifiant", c.ouvrir_avis(i))
        with self.assertRaises(QuotaAtteint):
            c.ouvrir_avis("1180690")
        self.assertEqual((quota.ouvertures, c.pages_avis_servies, quota.par_source), (3, 3, {"prive": 3}))
        with self.assertRaises(UrlInterdite):                                    # jamais un relayé / Abonné
            c.ouvrir_avis("26-89910")
        self.assertFalse(c.a_ouvert_un_dossier())
        self.assertTrue(all("dossier" not in u and "getfile" not in u for u in c.urls_visitees()))

    def test_captcha_prive_arrete_les_ouvertures(self):
        quota = CompteurQuota(20)
        c = FauxClientPrive(quota=quota, captcha_apres=1)
        c.connecter()
        c.ouvrir_avis("1182792")
        with self.assertRaises(QuotaAtteint):
            c.ouvrir_avis("1181798")
        self.assertTrue(quota.captcha)
        with self.assertRaises(QuotaAtteint):                                    # plus aucune tentative, même côté public
            ClientEmp(PLATEFORME_EMP, quota=quota).ouvrir_avis("/appel-offre/a/b/c/1/1")
        self.assertEqual(c.pages_avis_servies, 2)

    def test_sans_identifiants_et_messages_sans_secret(self):
        c = FauxClientPrive(identifiants_fn=sans_identifiants)
        with self.assertRaises(IdentifiantsAbsents) as cm:
            c.connecter()
        self.assertNotIn("mot-de-passe", str(cm.exception))
        self.assertEqual(c.nb_requetes, 0)                                         # rien n'est envoyé sans identifiants
        with mock.patch.dict("os.environ", {"EMP_LOGIN": "", "EMP_PASSWORD": ""}):
            with mock.patch("ao_collecte.emp.prive.charger_env", lambda *a, **k: None):
                with self.assertRaises(IdentifiantsAbsents):
                    identifiants()
        # connexion refusée : le message ne contient ni login ni mot de passe
        class Refus(FauxClientPrive):
            def _envoyer(self, methode, url, **kw):
                if methode == "POST":
                    self._verifier_url(url, methode)
                    return FausseReponse(fxp("page_connexion.html"))
                return super()._envoyer(methode, url, **kw)
        r = Refus()
        with self.assertRaises(ErreurEspacePrive) as cm:
            r.connecter()
        self.assertNotIn("utilisateur-test", str(cm.exception))
        self.assertNotIn("mot-de-passe-test", str(cm.exception))


# ---------------------------------------------------------------------------------------------------------------
def scan_hybride(listes=None, avis=None, pages=None, avis_prives=None, profil=None, options=None, etat_precedent=None, quota_max=20, prive=None):
    profil = profil or charger_profil_pilote()
    pf = PlateformeEmp(quota_avis_par_scan=quota_max)
    client = FauxClient(listes if listes is not None else listes_reelles(), avis, plateforme=pf)
    prive = prive or FauxClientPrive(pages, avis_prives, plateforme=pf, quota=client.quota)
    options = options or OptionsEmp(criteres=options_emp(profil).criteres, utiliser_compte=True)
    res = CollecteurEmp(pf, client, prive).collecter(profil, options, etat_precedent)
    return res, client, prive


class TestCollecteHybride(unittest.TestCase):
    def setUp(self):
        self.profil = charger_profil_pilote()
        self.avis_prives = {"1182792": fxp("avis_prive_fns_1182792.html"), "1181798": fxp("avis_prive_fns_1181798.html"), "1183026": fxp("avis_prive_html_1183026.html")}

    def test_fusion_public_prive_dossier_sans_ouverture(self):
        res, client, prive = scan_hybride(avis_prives=self.avis_prives)
        st = res.stats
        self.assertEqual(st["compte"]["etat"], "connecte")
        al = st["alertes"]
        self.assertEqual((al["pages"], al["lignes"], al["gratuit"], al["abonne_ignores"]), (2, 13, 10, 3))   # p1 : 10 Gratuit ; p19 : 3 Abonné
        self.assertEqual((al["gratuit_clos"], al["gratuit_heberges"], al["gratuit_relais"], al["dossiers"]), (1, 8, 1, 8))
        self.assertEqual(al["fusionnes"] + al["ajoutes"] + al["clos_ignores"], 10)
        self.assertTrue(all(c.statut == "cloturee" for c in res.consultations if c.id == "1177864"))   # ligne « Clos » → clôturée, jamais « en cours »
        self.assertEqual(st["relayes_exclus"], 94)
        self.assertFalse(any(PLATEFORME_EMP.est_relaye(c.id) for c in res.consultations))
        self.assertFalse(st["dossiers_ouverts"])
        self.assertFalse(prive.a_ouvert_un_dossier())
        self.assertTrue(all("dossier_de_consultation" not in u for _, u, _, _ in prive.journal))
        # quota commun : 20 au total, réparti public + privé
        self.assertEqual(st["avis_demandes"], 20)
        self.assertEqual(sum(st["avis_ouverts_par_source"].values()), 20)
        self.assertLessEqual(client.ouvertures_avis, 20)
        # Cuiseaux : ligne d'alerte seule (71, hors recherche publique AURA) → ajoutée, Dossier = url_fiche sans ?ong=, avis connecté FNS lu
        c = next(x for x in res.consultations if x.id == "1182792")
        self.assertEqual(c.url_fiche, PLATEFORME_EMP.url_dossier(UUID_1182792))
        self.assertNotIn("?ong", c.url_fiche)
        self.assertEqual(c.complement["url_dossier"], c.url_fiche)
        self.assertEqual(c.complement["url_avis_prive"], P + "/societe/avis_1182792.html")
        self.assertIsNone(c.complement["url_publique"])
        self.assertEqual((c.complement["source_emp"], c.complement["heberge_emp"], c.complement["relais_presse"]), ("Gratuit", True, False))
        self.assertEqual((c.date_publication, c.sources[0], c.complement["mots_serveur"]), ("2026-09-16", "alertes", ["veille_emp"]))
        self.assertEqual(c.complement["enrichissement"]["priorite"], 1)                     # attend son tour dans le quota commun (42 natifs publics avant)
        self.assertEqual((c.profil["zone"], c.profil["correspond"]), ("hors_zone", False))   # 71 : hors profil interne (conservé, signalé)
        # Bissy : candidat public ET ligne Gratuit relais presse → url_fiche = avis public (pas de Dossier), source externe connue
        b = next(x for x in res.consultations if x.id == "1183026")
        self.assertEqual(b.url_fiche, b.complement["url_publique"])
        self.assertTrue(b.url_fiche.startswith("https://www.e-marchespublics.com/appel-offre/"))
        self.assertIsNone(b.complement["url_dossier"])
        self.assertEqual((b.complement["relais_presse"], b.complement["heberge_emp"], b.complement["source_emp"]), (True, False, "Gratuit"))
        self.assertIn("alertes", b.sources)
        self.assertEqual((b.profil["niveau"], b.profil["titre_suffit"]), ("confirme", True))       # qualifié par le titre (priorité 4 : avis lu plus tard)
        self.assertEqual(st["objets_egaux_au_texte"], 0)
        self.assertTrue(all(c.objet != c.complement.get("texte_avis") for c in res.consultations if c.objet))

    def test_avis_connecte_fns_lu_lots_pertinents(self):
        res, client, prive = scan_hybride(listes={"chape": []}, avis_prives=self.avis_prives, pages=[fxp("alertes_p1_gratuit_clos.html")])
        self.assertEqual(res.stats["avis_ouverts_par_source"], {"prive": 9})               # 9 Gratuit en cours, tous lus côté connecté
        self.assertEqual(client.ouvertures_avis, 9)                                         # compteur commun
        c = next(x for x in res.consultations if x.id == "1182792")
        self.assertEqual((c.complement["enrichissement"]["etat"], c.complement["enrichissement"]["source"], c.complement["format_avis"]), ("complet", "prive", "fns"))
        self.assertEqual(c.sources, ["alertes", "fiche"])
        self.assertEqual(c.objet, "Réaménagement intérieur du Rez-de-Chaussée de l'ancien hospice de CUISEAUX")
        self.assertNotEqual(c.objet, c.complement["texte_avis"])
        self.assertEqual((c.reference, c.cpv, len(c.lots), c.complement["lots_source"]), ("2026_CUISEAUX2_ANCIEN_HOPITAL", ["45000000"], 9, "avis"))
        # profil v3 (arbitrages du 21/09/2026) : lot 08 « Revêtements des sols » (type non précisé, CPV 45432100 générique) = « à confirmer »
        # (c'est le lot que la vidéo de formation ouvre pour vérifier) ; mais Cuiseaux (71) est hors zone → non retenu pour la zone seulement
        self.assertFalse(c.profil["correspond"])
        self.assertEqual((c.profil["niveau_metier"], c.profil["rejet_metier"], c.profil["analyse_complete"]), ("a_confirmer", None, True))
        self.assertEqual(c.profil["raisons_rejet"], ["lieux ['71'] hors zone"])
        self.assertEqual(c.profil["decision"], "Non retenu : lieux ['71'] hors zone — À confirmer : lot 8 — Revêtements des sols (type de revêtement non précisé)")
        self.assertEqual([e["statut"] for e in c.profil["lots_evalues"] if e["numero"] == 8], ["a_confirmer"])
        self.assertEqual(c.profil["niveau"], "non_confirme")
        self.assertIn("cpv_lot", c.profil["match_source"])
        self.assertEqual(c.url_fiche, PLATEFORME_EMP.url_dossier(UUID_1182792))
        t = next(x for x in res.consultations if x.id == "1181798")                        # Talloires : 19 lots, seuls les lots 12 et 13 sont pertinents
        self.assertEqual(t.profil["lots_correspondants"], ["Chape - carrelage - faïence", "Sols souples"])   # répondable, puis conditionnel
        self.assertEqual((t.profil["lots_repondables"], t.profil["lots_conditionnels"]), (["Chape - carrelage - faïence"], ["Sols souples"]))
        self.assertTrue(t.profil["decision"].startswith("Retenu : lot 12 — Chape - carrelage - faïence"))
        self.assertEqual(len(t.lots), 19)
        b = next(x for x in res.consultations if x.id == "1183026")                        # relais presse lu côté connecté : source externe conservée
        self.assertEqual((b.complement["url_source_externe"], b.complement["source_url"]), ("http://www.savoie.fr/marches-publics", "https://sudest-marchespublics.com"))
        self.assertEqual(b.url_fiche, P + "/societe/avis_1183026.html")                     # ligne d'alerte seule sans Dossier → avis connecté
        self.assertFalse(prive.a_ouvert_un_dossier())

    def test_sans_identifiants_mode_public(self):
        prive = FauxClientPrive(identifiants_fn=sans_identifiants)
        res, client, prive = scan_hybride(prive=prive)
        self.assertEqual(res.stats["compte"]["etat"], "identifiants_absents")
        self.assertNotIn("alertes", res.stats)
        self.assertEqual((res.stats["candidats"], prive.nb_requetes), (42, 0))
        self.assertEqual(res.stats["avis_ouverts_par_source"], {"public": 20})
        # collecter_emp avec un client simulé : jamais de client connecté implicite (même avec un .env rempli)
        res2 = collecter_emp(self.profil, options_emp(self.profil), client=FauxClient(listes_reelles()))
        self.assertEqual(res2.stats["compte"]["etat"], "desactive")
        res3 = collecter_emp(self.profil, options_emp(self.profil, utiliser_compte=True), client=FauxClient(listes_reelles()))
        self.assertEqual(res3.stats["compte"]["etat"], "desactive_client_simule")

    def test_connexion_en_echec_mode_public(self):
        class Panne(FauxClientPrive):
            def connecter(self):
                raise ErreurEspacePrive("connexion refusée par la plateforme")
        res, client, prive = scan_hybride(prive=Panne())
        self.assertEqual(res.stats["compte"]["etat"], "erreur_connexion")
        self.assertEqual(res.stats["candidats"], 42)
        self.assertTrue(any("compte emp" in e for e in res.erreurs))

    def test_abonne_jamais_conserve_et_rect(self):
        pages = [fxp("alertes_p5_abonne_rect.html"), fxp("alertes_p19_derniere.html")]
        res, client, prive = scan_hybride(listes={"chape": []}, pages=pages)
        al = res.stats["alertes"]
        self.assertGreater(al["abonne_ignores"], 0)
        self.assertEqual(al["gratuit"], 0)
        self.assertEqual(res.consultations, [])
        self.assertFalse(any("option_payante" in u for u in prive.urls_visitees()))
        dump = json.dumps(res.stats, ensure_ascii=False)
        self.assertNotIn("26-", dump)                                                # aucun identifiant Abonné conservé nulle part

    def test_lots_infobulle_puis_avis(self):
        # ligne Gratuit avec infobulle « LOT N° 01 - … » : lots utilisables avant l'avis ; l'avis connecté (plus complet) l'emporte ensuite
        page = fxp("alertes_p1_gratuit_clos.html")
        res, client, prive = scan_hybride(listes={"chape": []}, pages=[fxp("alertes_p4_clos_infobulle_lots.html")], quota_max=0,
                                          options=OptionsEmp(criteres=options_emp(self.profil).criteres, utiliser_compte=True, inclure_alertes_closes=True))
        v = next(x for x in res.consultations if x.id == "1166372")
        self.assertEqual((v.statut, v.complement["lots_source"], len(v.lots)), ("cloturee", "infobulle", 9))
        # profil v3 : lot « PLÂTRERIE - ISOLATION - PEINTURE - FAÏENCE » indivisible → non répondable ; les lots restent lus et tracés
        self.assertIn("PLÂTRERIE - ISOLATION - PEINTURE - FAÏENCE", v.profil["lots_non_repondables"])
        self.assertFalse(v.profil["correspond"])
        self.assertEqual(v.profil["rejet_metier"], "lot_non_repondable")
        self.assertEqual(v.url_fiche, P + "/societe/avis_1166372.html")                  # clos : pas de Dossier → avis connecté

    def test_prive_indisponible_repli_public(self):
        listes = {"chape": [{"id": "1183026", "url": "/appel-offre/auvergne-rhone-alpes/rhone/lyon/1183026/1716", "intitule": "Bissy lot 17 chapes"}]}
        class Perdu(FauxClientPrive):
            def ouvrir_avis(self, id_):
                self.quota.reserver("prive")
                raise ErreurEspacePrive("session perdue")
        res, client, prive = scan_hybride(listes=listes, avis={"1183026": fx("avis_html_bissy_1183026.html")}, prive=Perdu(pages_alertes=[fxp("alertes_p19_derniere.html")]))
        c = res.consultations[0]
        self.assertEqual((c.complement["enrichissement"]["source"], c.complement["enrichissement"]["etat"], c.reference), ("public", "complet", "24MG040-5"))
        self.assertEqual(res.stats["avis_ouverts_par_source"], {"prive": 1, "public": 1})


class TestRepriseConnectee(unittest.TestCase):
    def test_non_disponible_public_relu_une_fois_via_compte(self):
        listes = {"chape": [{"id": "1181798", "url": "/appel-offre/auvergne-rhone-alpes/haute-savoie/annecy/1181798/804", "intitule": "Centre d'incendie Talloires"}]}
        prior = {"emp:1181798": {"complement": {"enrichissement": {"etat": "non_disponible", "detecte_le": T1, "source": "public"}}}}
        avis_prives = {"1181798": fxp("avis_prive_fns_1181798.html")}
        res, client, prive = scan_hybride(listes=listes, avis_prives=avis_prives, pages=[fxp("alertes_p19_derniere.html")], etat_precedent=prior)
        c = res.consultations[0]
        self.assertEqual(res.stats["reprises_connectees_demandees"], 1)
        self.assertEqual((c.complement["enrichissement"]["etat"], c.complement["enrichissement"]["source"], len(c.lots)), ("complet", "prive", 19))
        self.assertEqual(c.profil["lots_correspondants"], ["Chape - carrelage - faïence", "Sols souples"])
        self.assertEqual(res.stats["avis_ouverts_par_source"], {"prive": 1})
        # scan suivant : rien à rouvrir ; un PDF resté PDF côté connecté n'est pas retenté indéfiniment
        etat = {c.cle: c.to_dict()}
        res2, client2, prive2 = scan_hybride(listes=listes, avis_prives=avis_prives, pages=[fxp("alertes_p19_derniere.html")], etat_precedent=etat)
        self.assertEqual((res2.stats["reprises_connectees_demandees"], prive2.pages_avis_servies), (0, 0))
        prior_pdf = {"emp:1181798": {"complement": {"enrichissement": {"etat": "pdf_non_lu", "detecte_le": T1, "source": "public", "prive_tente": True}}}}
        res3, client3, prive3 = scan_hybride(listes=listes, avis_prives=avis_prives, pages=[fxp("alertes_p19_derniere.html")], etat_precedent=prior_pdf)
        self.assertEqual((res3.stats["reprises_connectees_demandees"], prive3.pages_avis_servies), (0, 0))
        # sans compte : jamais de reprise (état public conservé)
        res4, client4, prive4 = scan_hybride(listes=listes, pages=[fxp("alertes_p19_derniere.html")], etat_precedent=prior, prive=FauxClientPrive(identifiants_fn=sans_identifiants))
        self.assertEqual((res4.stats["reprises_connectees_demandees"], client4.ouvertures_avis), (0, 0))


class TestSuiviHybride(unittest.TestCase):
    def setUp(self):
        self.suivi = Suivi(":memory:")
        self.suivi.declarer_plateforme(PLATEFORME_EMP)
        self.profil = charger_profil_pilote()
        self.avis_prives = {"1182792": fxp("avis_prive_fns_1182792.html"), "1183026": fxp("avis_prive_html_1183026.html")}
        self.listes = {"chape": [{"id": "1183026", "url": "/appel-offre/auvergne-rhone-alpes/rhone/lyon/1183026/1716", "intitule": "Bissy lot 17 chapes",
                                  "lieu": "69218 Lyon", "date_limite": "15/10/2026 à 12h00"}]}

    def tearDown(self):
        self.suivi.fermer()

    def _scan(self, quand, etat=None):
        from ao_collecte.connecteurs.emp import etat_precedent_depuis_suivi
        res, client, prive = scan_hybride(listes=self.listes, avis_prives=self.avis_prives, pages=[fxp("alertes_p1_gratuit_clos.html")],
                                          etat_precedent=etat if etat is not None else etat_precedent_depuis_suivi(self.suivi))
        res = scan(res, quand)
        return res, self.suivi.enregistrer_scan(res, self.profil.code), prive

    def test_deux_scans_identiques_dossier_conserve(self):
        r1, b1, p1 = self._scan(T1)
        self.assertEqual(len(b1.nouveaux), 9)                                        # 9 Gratuit en cours de la page 1 (Bissy compris, 1177864 clos ignoré)
        self.assertTrue({"emp:1182792", "emp:1183026"} <= set(b1.nouveaux))
        self.assertEqual(p1.pages_avis_servies, 9)
        r2, b2, p2 = self._scan(T2)
        self.assertEqual((len(b2.identiques), len(b2.modifies), len(b2.nouveaux), p2.pages_avis_servies), (9, 0, 0, 0))
        d = json.loads(self.suivi.consultation("emp:1182792")["donnees_json"])
        self.assertEqual(d["url_fiche"], PLATEFORME_EMP.url_dossier(UUID_1182792))
        self.assertEqual(d["complement"]["url_dossier"], d["url_fiche"])
        self.assertNotEqual(d["objet"], d["complement"]["texte_avis"])

    def test_ancien_objet_texte_integral_corrige_hors_ligne(self):
        """Une consultation enregistrée par l'ancien connecteur (objet = texte intégral) est nettoyée au scan suivant sans rouvrir l'avis."""
        texte = "Référence acheteur : 24MG040-5 Objet : TRAVAUX DE RESTRUCTURATION DU COLLEGE DE BISSY Lot N° 17 - Chapes - carrelage - faïence Remise des offres : 15/10/26 à 12h00"
        prior = {"emp:1183026": {"objet": texte, "reference": "24MG040-5", "lots": [], "sources": ["liste", "fiche"], "date_limite": "2026-10-15T12:00:00+02:00",
                                 "complement": {"texte_avis": texte, "format_avis": "html", "enrichissement": {"etat": "complet", "detecte_le": T1}}}}
        res, client, prive = scan_hybride(listes=self.listes, avis_prives=self.avis_prives, pages=[fxp("alertes_p19_derniere.html")], etat_precedent=prior)
        c = res.consultations[0]
        self.assertEqual(c.objet, "TRAVAUX DE RESTRUCTURATION DU COLLEGE DE BISSY")
        self.assertEqual([l.intitule for l in c.lots], ["Chapes - carrelage - faïence"])
        self.assertEqual(prive.pages_avis_servies, 0)
        self.assertEqual(client.ouvertures_avis, 0)



if __name__ == "__main__":
    unittest.main()
