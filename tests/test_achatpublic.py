"""Connecteur Achatpublic — hors ligne, fixtures = échantillons masqués de l'audit du 18/09/2026
(``tests/fixtures/achatpublic/`` : 2 pages de résultats Travaux × AURA, 3 fiches ouvertes + 1 clôturée, 5 avis
dont un rectificatif réel, 118 cartes parsées). Aucun accès réseau, aucun identifiant.

Couvre : pagination absolue, PCSLID, parsing des cartes / fiche / lots / avis (4 formats), marché unique vs
allotie, CPV consultation et par lot (plusieurs codes), géographie (département, France Métropolitaine, liste
multi-départements), fuzzy et « sol » exact, dates, métadonnées DCE, rectificatif, empreintes, garde-fous du
client, collecte simulée (fake client), suivi SQLite (NOUVEAU / IDENTIQUE / MODIFIE / DISPARU / REAPPARU /
CLOTURE).
"""
import copy
import json
import re
import unittest
from pathlib import Path

from ao_collecte.achatpublic import dates, lieux
from ao_collecte.achatpublic.client import ClientAchatpublic, UrlInterdite
from ao_collecte.achatpublic.collecte import CollecteurAchatpublic, OptionsAchatpublic, mots_serveur, retenue_par_lots_seulement
from ao_collecte.achatpublic.parse_avis import parser_avis, rapprocher_lots
from ao_collecte.achatpublic.parse_fiche import intitule_lot, parser_fiche
from ao_collecte.achatpublic.parse_liste import parser_liste, pcslid_valide
from ao_collecte.achatpublic.plateforme import PLATEFORME_ACHATPUBLIC, PlateformeAchatpublic
from ao_collecte.achatpublic.recherche import CriteresAchatpublic
from ao_collecte.connecteurs.achatpublic import (charger_profil_pilote, collecter_achatpublic, criteres_depuis_profil,
                                                 options_achatpublic)
from ao_collecte.mpe.collecte import ResultatCollecte
from ao_collecte.mpe.modele import Consultation, Lot
from ao_collecte.profil_metier import ProfilMetier
from ao_collecte.suivi import Suivi, comparer

FX = Path(__file__).parent / "fixtures" / "achatpublic"


def fx(nom: str) -> str:
    return (FX / nom).read_text(encoding="utf-8")


PAGE_INSCRIPTION = "<html><head><title>La salle des marchés - Inscription - étape 4</title></head><body></body></html>"
AVIS_PAR_DOCS = {"385276620": "avis_national_CSL_2026_tZUfNmR5_6", "386040860": "avis_libre_CSL_2026_40ZGOQq6QO",
                 "385102439": "avis_original_CSL_2026_C4j25icAeY", "386758862": "avis_rectificatif_CSL_2026_C4j25icAeY"}
T1, T2, T3, T4 = "2026-09-18T18:00:00+02:00", "2026-09-19T08:00:00+02:00", "2026-09-20T08:00:00+02:00", "2026-10-05T08:00:00+02:00"


class FauxClient:
    """Client simulé : pages de résultats p1/p2, fiches et avis des fixtures ; fiche inconnue → page « Inscription »
    (comportement réel observé). Refuse tout ce qui n'est pas GET fiche/avis ou POST recherche."""

    def __init__(self, pages=("liste_travaux_R20_p1.html", "liste_travaux_R20_p2.html"), fiches=None, avis=None):
        self.pages, self.fiches, self.avis = pages, fiches or {}, avis or {}
        self.nb_requetes = 0
        self.octets_recus = 0
        self.journal = []

    def post_recherche(self, valeurs):
        self.nb_requetes += 1
        self.journal.append(("POST", dict(valeurs)))
        page = int(valeurs["searchCslBean.page"])
        if page >= len(self.pages):
            return "<html><body>Aucun résultat</body></html>"
        return fx(self.pages[page])

    def get(self, url):
        self.nb_requetes += 1
        self.journal.append(("GET", url))
        if "affichageAvis" in url:
            docs = re.search(r"docs=(\d+)", url).group(1)
            nom = self.avis.get(docs, AVIS_PAR_DOCS.get(docs))
            return fx(nom + ".html") if nom else "<html><body></body></html>"
        pcslid = re.search(r"PCSLID=([^&]+)", url).group(1)
        if pcslid in self.fiches:
            return self.fiches[pcslid]
        for nom in (f"fiche_{pcslid}.html", f"fiche_cloturee_{pcslid}.html"):
            if (FX / nom).exists():
                return fx(nom)
        return PAGE_INSCRIPTION


def collecte_simulee(profil=None, options=None, cles_a_verifier=None, client=None):
    profil = profil or charger_profil_pilote()
    client = client or FauxClient()
    options = options or OptionsAchatpublic(criteres=criteres_depuis_profil(profil), max_pages=2)
    return CollecteurAchatpublic(PLATEFORME_ACHATPUBLIC, client).collecter(profil, options, cles_a_verifier), client


# ---------------------------------------------------------------------------------------------------------------
class TestPlateformeEtClient(unittest.TestCase):
    def test_urls_et_cle(self):
        pf = PLATEFORME_ACHATPUBLIC
        self.assertEqual(pf.url_fiche("CSL_2026_tZUfNmR5_6"), "https://www.achatpublic.com/sdm/ent2/gen/ficheCsl.action?PCSLID=CSL_2026_tZUfNmR5_6&ongletActif=2")
        self.assertEqual(pf.url_recherche(), "https://www.achatpublic.com/sdm/ent2/gen/rechercheCsl.action")
        self.assertEqual(pf.url_avis("385276620", "CSL_2026_tZUfNmR5_6"), "https://www.achatpublic.com/sdm/ent2/pub/affichageAvis.action?docs=385276620&PCSLID=CSL_2026_tZUfNmR5_6&cycNum=0")
        self.assertEqual(pf.cle("CSL_2026_tZUfNmR5_6"), "achatpublic:CSL_2026_tZUfNmR5_6")
        self.assertEqual(pf.pcslid_depuis_cle("achatpublic:CSL_2026_N162-a-pp-"), "CSL_2026_N162-a-pp-")

    def test_garde_fous_du_client(self):
        cl = ClientAchatpublic(PlateformeAchatpublic(delai_requetes_s=0))
        for url in ["https://www.achatpublic.com/sdm/ent2/gen/login.action",
                    "https://www.achatpublic.com/sdm/ent2/espace/saveRecherche.action",
                    "https://www.achatpublic.com/sdm/ent2/gen/telechargerDCE.action?PCSLID=x",
                    "https://www.achatpublic.com/sdm/ent2/gen/telechargerRC.action",
                    "https://www.achatpublic.com/sdm/ent2/gen/getDceDetails.action?PCSLID=x",
                    "https://www.achatpublic.com/sdm/ent2/compteconfort/inscriptionStep1.action",
                    "https://autre-site.example/sdm/ent2/gen/ficheCsl.action"]:
            with self.assertRaises(UrlInterdite, msg=url):
                cl._verifier_url(url, "GET")
        with self.assertRaises(UrlInterdite):     # seul le POST de recherche temporaire est possible
            cl._verifier_url("https://www.achatpublic.com/sdm/ent2/gen/ficheCsl.action", "POST")
        with self.assertRaises(UrlInterdite):     # aucun champ de sauvegarde / compte dans une recherche
            cl.post_recherche({"savedRecherche.intitule": "x"})
        cl._verifier_url(PLATEFORME_ACHATPUBLIC.url_fiche("CSL_2026_tZUfNmR5_6"), "GET")
        cl._verifier_url(PLATEFORME_ACHATPUBLIC.url_recherche(), "POST")

    def test_criteres_formulaire(self):
        profil = charger_profil_pilote()
        crit = criteres_depuis_profil(profil)
        v = crit.valeurs_formulaire(3)
        self.assertEqual(v["searchCslBean.marche"], "3")
        self.assertEqual(v["searchCslBean.departement"], "01!;!03!;!07!;!15!;!26!;!38!;!42!;!43!;!63!;!69!;!73!;!74")
        self.assertEqual((v["searchCslBean.dlrpStart"], v["searchCslBean.dlrpEnd"]), ("", ""))   # aucun filtre de délai
        self.assertEqual(v["searchCslBean.page"], "3")
        self.assertEqual(v["searchCslBean.intitule"], "")
        self.assertEqual(v["searchCslBean.lots"], "")
        self.assertNotIn("savedRecherche.intitule", v)
        self.assertEqual(CriteresAchatpublic(nature=None, departements=["R20"], mot_cle="carrelage", alloties_seulement=True).valeurs_formulaire()["searchCslBean.lots"], "true")
        self.assertEqual(mots_serveur(profil), ["carrelage", "faience", "sols", "chape"])


# ---------------------------------------------------------------------------------------------------------------
class TestParseListe(unittest.TestCase):
    def test_page_1(self):
        p = parser_liste(fx("liste_travaux_R20_p1.html"))
        self.assertEqual((p.nb_resultats, p.page_courante, p.nb_pages, len(p.cartes)), (118, 1, 12, 10))
        self.assertIn("maintenance", p.maintenance.lower())
        c = p.cartes[1]
        self.assertEqual(c.pcslid, "CSL_2026_tZUfNmR5_6")
        self.assertEqual(c.intitule, "Construction de la salle des fêtes")
        self.assertEqual(c.date_limite, "2026-09-21T12:00:00+02:00")
        self.assertEqual((c.organisme, c.reference, c.nb_lots, c.nature), ("MAIRIE DE JOZERAND", "2026-01", 11, "Travaux"))
        self.assertEqual(c.lieu_execution, "Puy-de-Dôme")
        self.assertTrue(c.echeance_proche)
        self.assertEqual(p.cartes[0].nb_lots, 0)                       # « Allotissement : Marché unique »
        self.assertEqual(p.cartes[2].lieu_execution, "France Métropolitaine")
        self.assertTrue(all(pcslid_valide(c.pcslid) for c in p.cartes))
        self.assertTrue(any("Dépôt simplifié" in c.pictos for c in p.cartes))

    def test_page_2_et_absence_de_recouvrement(self):
        p1, p2 = parser_liste(fx("liste_travaux_R20_p1.html")), parser_liste(fx("liste_travaux_R20_p2.html"))
        self.assertEqual((p2.page_courante, len(p2.cartes)), (2, 10))
        self.assertFalse({c.pcslid for c in p1.cartes} & {c.pcslid for c in p2.cartes})

    def test_aucun_resultat(self):
        p = parser_liste("<html><body><p>Aucun résultat</p></body></html>")
        self.assertTrue(p.aucun_resultat)
        self.assertEqual(p.cartes, [])

    def test_pcslid_stable_sur_les_118_cartes(self):
        cartes = json.loads(fx("cartes_travaux_R20_118.json"))
        ids = [c["pcslid"] for c in cartes]
        self.assertEqual(len(ids), 118)
        self.assertEqual(len(set(ids)), 118)
        self.assertTrue(all(pcslid_valide(i) for i in ids))
        # caractères observés : lettres, chiffres, « _ » et « - » ; année de création en préfixe (2021…2026)
        self.assertIn("CSL_2026_N162-a-pp-", ids)
        self.assertTrue(any(i.startswith("CSL_2021_") for i in ids))
        self.assertTrue(all(c["url_fiche"].endswith(f"PCSLID={c['pcslid']}&ongletActif=2") for c in cartes))


# ---------------------------------------------------------------------------------------------------------------
class TestDatesEtLieux(unittest.TestCase):
    def test_dates(self):
        self.assertEqual(dates.depuis_carte("21", "Sept. 2026", "12:00"), "2026-09-21T12:00:00+02:00")
        self.assertEqual(dates.depuis_carte("06", "Janv. 2026", "12:00"), "2026-01-06T12:00:00+01:00")
        self.assertEqual(dates.depuis_carte("16", "Févr. 2026", "12:00"), "2026-02-16T12:00:00+01:00")
        self.assertEqual(dates.depuis_texte("21 septembre 2026 12:00 (heure de Paris)"), "2026-09-21T12:00:00+02:00")
        self.assertEqual(dates.depuis_texte("3 août 2026 10:36 (heure de Paris)"), "2026-08-03T10:36:00+02:00")
        self.assertEqual(dates.depuis_texte("21 septembre 2026 à 12 h 00"), "2026-09-21T12:00:00+02:00")
        self.assertEqual(dates.depuis_texte("02.10.2026 à 16h00"), "2026-10-02T16:00:00+02:00")
        self.assertEqual(dates.depuis_texte("03/08/26"), "2026-08-03")
        self.assertEqual(dates.depuis_texte("29 juillet 2026"), "2026-07-29")
        self.assertIsNone(dates.depuis_texte("Indéterminée"))
        self.assertIsNone(dates.depuis_texte(""))

    def test_lieux(self):
        self.assertEqual(lieux.codes_depuis_libelle("Rhône"), ["69"])
        self.assertEqual(lieux.codes_depuis_libelle("Puy-de-Dôme"), ["63"])
        self.assertEqual(lieux.codes_depuis_libelle("France Métropolitaine"), ["FR"])
        self.assertEqual(lieux.codes_depuis_libelle("26 - Drôme 38 - Isère 73 - Savoie 74 - Haute-Savoie"), ["26", "38", "73", "74"])
        self.assertEqual(lieux.codes_depuis_libelle("01 - Ain 03 - Allier 10 - Aube 12 - Aveyron"), ["01", "03", "10", "12"])
        self.assertEqual(lieux.codes_depuis_libelle("Auvergne-Rhônes-Alpes"), ["01", "03", "07", "15", "26", "38", "42", "43", "63", "69", "73", "74"])
        self.assertEqual(lieux.codes_depuis_libelle("Lieu inconnu"), [])
        self.assertEqual(lieux.parametre_departements(["69", "FR", "01", "69"]), "69!;!01")

    def test_qualification_zone_par_le_profil(self):
        profil = charger_profil_pilote()
        self.assertEqual(profil.zone(lieux.codes_depuis_libelle("Rhône")), "certaine")
        self.assertEqual(profil.zone(lieux.codes_depuis_libelle("France Métropolitaine")), "possible")
        self.assertEqual(profil.zone(lieux.codes_depuis_libelle("01 - Ain 03 - Allier 10 - Aube")), "certaine")
        self.assertEqual(profil.zone(lieux.codes_depuis_libelle("Paris")), "hors_zone")
        self.assertEqual(profil.zone([]), "inconnue")


# ---------------------------------------------------------------------------------------------------------------
class TestParseFiche(unittest.TestCase):
    def test_fiche_allotie_salle_des_fetes(self):
        f = parser_fiche(fx("fiche_CSL_2026_tZUfNmR5_6.html"))
        self.assertTrue(f.existe)
        self.assertFalse(f.cloturee)
        self.assertEqual(f.intitule, "Construction de la salle des fêtes")
        self.assertEqual(f.date_limite, "2026-09-21T12:00:00+02:00")
        self.assertEqual(f.date_limite_label, "Date limite de remise des plis")
        self.assertEqual(f.date_publication, "2026-08-03T10:36:00+02:00")
        self.assertEqual(f.date_limite_questions, "2026-09-15T12:00:00+02:00")
        self.assertEqual((f.organisme, f.reference, f.nature, f.lieu_execution), ("MAIRIE DE JOZERAND", "2026-01", "Travaux", "Puy-de-Dôme"))
        self.assertEqual(f.description, "Construction de la salle des fêtes de Jozerand")
        self.assertEqual(f.cpv, ["45000000"])
        self.assertEqual(f.nb_lots, 11)
        self.assertEqual(len(f.lots), 11)
        self.assertEqual([l.numero for l in f.lots], list(range(1, 12)))
        self.assertEqual(f.lots[9].intitule, "CARRELAGE-FAIENCE")           # préfixe « Lot 10 » retiré
        self.assertEqual(f.lots[1].intitule, "DEMOLITIONS-GROS OEUVRE")     # « Lot 2DEMOLITIONS… » (sans espace)
        self.assertEqual(f.lots[9].cpv, [])                                 # pas de CPV par lot dans la fiche
        self.assertEqual(len(f.avis), 1)
        self.assertEqual(f.avis[0]["numero"], "4301356")
        self.assertEqual((f.avis[0]["format"], f.avis[0]["type"], f.avis[0]["date"], f.avis[0]["docs"]), ("XML", "Original", "2026-07-29", "385276620"))
        self.assertEqual(f.url_avis_original, "/sdm/ent2/pub/affichageAvis.action?docs=385276620&PCSLID=CSL_2026_tZUfNmR5_6&cycNum=0")
        self.assertEqual([(d["nom"], d["taille"], d["date"]) for d in f.dce], [("dce-v1.zip", "145.0Mo", "2026-08-03"), ("dce-v2.zip", "82.0Mo", "2026-08-03")])
        self.assertTrue(f.rc)
        self.assertEqual(f.nb_questions, 44)
        self.assertTrue(f.bouton_repondre)

    def test_fiche_cloturee_et_inexistante(self):
        f = parser_fiche(fx("fiche_cloturee_CSL_2025_ohq6220-pi.html"))
        self.assertTrue(f.existe)
        self.assertTrue(f.cloturee)
        self.assertIsNone(f.temps_restant)
        self.assertFalse(f.bouton_repondre)
        self.assertEqual(f.dce, [])
        self.assertEqual(f.date_limite, "2026-01-06T12:00:00+01:00")       # date toujours affichée dans l'entête
        self.assertEqual([l.intitule for l in f.lots], ["Canalisations", "Poste de refoulement"])
        self.assertFalse(parser_fiche(PAGE_INSCRIPTION).existe)

    def test_marche_unique_sans_lot(self):
        html = re.sub(r'Lots&nbsp;: </span>(\s*<span[^>]*>)\s*11\s*', r"Allotissement&nbsp;: </span>\1Marché unique", fx("fiche_CSL_2026_tZUfNmR5_6.html"))
        self.assertIn("Allotissement&nbsp;: </span>", html)
        # onglet Lots : une seule ligne reprenant l'intitulé (comportement observé pour les marchés uniques)
        k, e = html.find('id="tab3"'), html.find('id="jqTabPanel--4"')
        seg = html[k:e]
        lignes = re.findall(r'<tr class="sdmBasicTable__line">.*?</tr>', seg, re.S)
        seg2 = seg
        for ligne in lignes[1:]:
            seg2 = seg2.replace(ligne, "")
        seg2 = seg2.replace("Lot 1 DESAMIANTAGE", "Construction de la salle des fêtes")
        f = parser_fiche(html[:k] + seg2 + html[e:])
        self.assertEqual(f.nb_lots, 0)
        self.assertEqual(f.lots, [])

    def test_intitule_lot(self):
        self.assertEqual(intitule_lot("Lot 10 : CARRELAGE-FAIENCE"), (10, "CARRELAGE-FAIENCE"))
        self.assertEqual(intitule_lot("Lot n° 02 PLATRERIE"), (2, "PLATRERIE"))
        self.assertEqual(intitule_lot("LOT 3-CHARPENTE"), (3, "CHARPENTE"))
        self.assertEqual(intitule_lot("Chape flottante- Carrelage- faïence"), (None, "Chape flottante- Carrelage- faïence"))
        self.assertEqual(intitule_lot("Lot 7"), (None, "Lot 7"))


# ---------------------------------------------------------------------------------------------------------------
class TestParseAvis(unittest.TestCase):
    def test_format_national_cpv_par_lot(self):
        a = parser_avis(fx("avis_national_CSL_2026_tZUfNmR5_6.html"))
        self.assertEqual(a.format, "national")
        self.assertEqual((a.siret, a.ville, a.code_postal, a.acheteur), ("21630181200014", "Jozerand", "63460", "MAIRIE DE JOZERAND"))
        self.assertEqual(a.cpv, ["45000000"])
        self.assertEqual(a.date_limite, "2026-09-21T12:00:00+02:00")
        self.assertEqual(a.date_envoi, "2026-07-29")
        self.assertEqual(a.mots_cles, "Bâtiment")
        self.assertTrue(a.marche_alloti)
        self.assertFalse(a.rectificatif)
        self.assertEqual(len(a.lots), 11)
        lot10 = next(l for l in a.lots if l.numero == 10)
        self.assertEqual((lot10.intitule, lot10.cpv, lot10.lieu, lot10.estimation), ("CARRELAGE-FAIENCE", ["45431000"], "Puy-de-Dôme", "0.00 euros"))
        self.assertEqual(next(l for l in a.lots if l.numero == 3).intitule, "CHARPENTE-OSSATURE BOIS -BARDAGE")   # « LOT 3-… », listé en dernier

    def test_format_libre_plusieurs_cpv(self):
        a = parser_avis(fx("avis_libre_CSL_2026_40ZGOQq6QO.html"))
        self.assertEqual(a.format, "libre")
        self.assertEqual(len(a.lots), 11)
        lot9 = next(l for l in a.lots if l.numero == 9)
        self.assertEqual(lot9.intitule, "CHAPE FLOTTANTE - CARRELAGE - FAIENCE")
        self.assertEqual(lot9.cpv, ["45262321", "45431000"])                # « 45262321-7 - 45431000-7 » : suffixe ignoré, 2 codes
        self.assertEqual(next(l for l in a.lots if l.numero == 8).cpv, ["45410000", "45421146"])
        self.assertEqual(next(l for l in a.lots if l.numero == 11).cpv, ["45311200"])

    def test_format_boamp_sans_cpv(self):
        a = parser_avis(fx("avis_boamp_CSL_2026_BsHjakdyVh.html"))
        self.assertEqual(a.format, "boamp")
        self.assertEqual(len(a.lots), 12)
        self.assertEqual(next(l for l in a.lots if l.numero == 9).intitule, "Chapes - Carrelages - Faiences")
        self.assertTrue(all(l.cpv == [] for l in a.lots))                   # absence de CPV : jamais bloquante
        self.assertEqual(a.date_limite, "2026-10-12T11:30:00+02:00")

    def test_format_court(self):
        html = "<html><body>: SITHERE<br/>: Marché alloti<br/>Lot 1: LOT 01 : DEMOLITION<br/>Lot 2: LOT 02 : CARRELAGES - FAÏENCES - CHAPE<br/>: MAPA<br/></body></html>"
        a = parser_avis(html)
        self.assertEqual(a.format, "court")
        self.assertEqual([(l.numero, l.intitule) for l in a.lots], [(1, "DEMOLITION"), (2, "CARRELAGES - FAÏENCES - CHAPE")])

    def test_binaire(self):
        self.assertEqual(parser_avis("%PDF-1.4 " + "x" * 100).format, "binaire")

    def test_rectificatif_reel(self):
        a = parser_avis(fx("avis_rectificatif_CSL_2026_C4j25icAeY.html"))
        self.assertEqual(a.format, "national")
        self.assertTrue(a.rectificatif)
        self.assertIn("repoussée du 02.10.2026", a.texte_rectificatif)
        self.assertEqual(a.lots, [])
        self.assertIn("Carrelage", a.mots_cles)
        o = parser_avis(fx("avis_original_CSL_2026_C4j25icAeY.html"))
        self.assertFalse(o.rectificatif)
        self.assertEqual(len(o.lots), 17)

    def test_rapprochement_lots_fiche_avis(self):
        f = parser_fiche(fx("fiche_CSL_2026_C4j25icAeY.html"))
        a = parser_avis(fx("avis_original_CSL_2026_C4j25icAeY.html"))
        self.assertEqual([l.numero for l in a.lots][:2], [0, 1])             # l'avis numérote « Lot 00 »… la fiche 1…17
        self.assertEqual(rapprocher_lots(f.lots, a.lots), 17)
        lot13 = next(l for l in f.lots if l.numero == 13)
        self.assertEqual((lot13.intitule, lot13.cpv, lot13.lieu), ("Chapes / Sols souples", ["45432130"], "Savoie"))
        lot14 = next(l for l in f.lots if l.numero == 14)
        self.assertEqual((lot14.intitule, lot14.cpv), ("Carrelages/ Faïences", ["45431000"]))
        f2 = parser_fiche(fx("fiche_CSL_2026_40ZGOQq6QO.html"))
        a2 = parser_avis(fx("avis_libre_CSL_2026_40ZGOQq6QO.html"))
        self.assertEqual(rapprocher_lots(f2.lots, a2.lots), 11)             # « Gros-uvre » ↔ « GROS-OEUVRE » par numéro
        self.assertEqual(next(l for l in f2.lots if l.numero == 9).cpv, ["45262321", "45431000"])
        self.assertEqual(rapprocher_lots([], a2.lots), 0)


# ---------------------------------------------------------------------------------------------------------------
class TestProfilSurAchatpublic(unittest.TestCase):
    def setUp(self):
        self.profil = charger_profil_pilote()

    def _consultation(self, fiche, avis=None):
        cl = FauxClient()
        col = CollecteurAchatpublic(PLATEFORME_ACHATPUBLIC, cl)
        pcslid = re.search(r"fiche_(.*)\.html", fiche).group(1)
        c = Consultation(plateforme="achatpublic", id=pcslid, org="", cle=f"achatpublic:{pcslid}", categorie="Travaux",
                         url_fiche=PLATEFORME_ACHATPUBLIC.url_fiche(pcslid), sources=["liste"], statut="en_ligne")
        col.completer_fiche(c)
        if avis:
            col.completer_avis(c)
        return c

    def test_lot_seulement_salle_des_fetes(self):
        c = self._consultation("fiche_CSL_2026_tZUfNmR5_6.html", avis=True)
        r = self.profil.appliquer(c)
        self.assertTrue(r["correspond"])
        self.assertEqual(r["criteres"], ["mots_cles", "cpv"])
        self.assertEqual(sorted(r["mots_trouves"]), ["carrelage", "faïences"])
        self.assertEqual(r["champs_source"], {"carrelage": ["lot 10"], "faïences": ["lot 10"]})
        self.assertEqual(r["lots_correspondants"], ["CARRELAGE-FAIENCE"])
        self.assertEqual(len(r["cpv_trouves"]), 1)
        self.assertEqual((r["cpv_trouves"][0]["code"], sorted(r["cpv_trouves"][0]["criteres"]), r["cpv_trouves"][0]["source"]),
                         ("45431000", ["45430000", "45431000"], "lot 10"))
        self.assertEqual(r["zone"], "certaine")
        self.assertFalse(r["sols_seulement"])
        self.assertTrue(retenue_par_lots_seulement(c))
        self.assertEqual(c.lieux_execution, ["69"] if False else ["63"])
        self.assertEqual((c.organisme_siren, c.organisme_code_postal), ("216301812", "63460"))

    def test_sans_avis_les_intitules_de_lots_suffisent(self):
        c = self._consultation("fiche_CSL_2026_tZUfNmR5_6.html", avis=False)
        r = self.profil.appliquer(c)
        self.assertTrue(r["correspond"])
        self.assertEqual(r["criteres"], ["mots_cles"])
        self.assertEqual(r["cpv_trouves"], [])

    def test_fuzzy_et_sol_exact(self):
        c = self._consultation("fiche_CSL_2026_tZUfNmR5_6.html")
        c.lots[9].intitule = "CARELAGE - FALENCE"                  # deux fautes réelles possibles
        r = self.profil.appliquer(c)
        self.assertTrue(r["correspond"])
        self.assertEqual(sorted(r["mots_fuzzy"]), ["carrelage", "faïences"])
        self.assertEqual(sorted(r["mots_trouves"]), ["carrelage≈carelage", "faïences≈falence"])
        c.lots[9].intitule = "Isolation des sols souples"           # « sol » exact : « isolation » ne compte pas
        r = self.profil.appliquer(c)
        self.assertEqual(r["mots_trouves"], ["sols"])
        self.assertTrue(r["sols_seulement"])
        c.lots[9].intitule = "Radar géologique, hors-sol"
        r = self.profil.appliquer(c)
        self.assertEqual(r["mots_trouves"], ["sols"])              # « hors-sol » : jeton « sol » exact → bruit connu, tracé
        c.lots[9].intitule = "Isolation par soufflage"
        r = self.profil.appliquer(c)
        self.assertFalse(r["correspond"])
        self.assertNotIn("sols", r["mots_trouves"])

    def test_variantes_orthographiques(self):
        base = self._consultation("fiche_CSL_2026_tZUfNmR5_6.html")
        for variante, attendu in [("Carrelages", "carrelage"), ("FAÏENCES", "faïences"), ("faiences", "faïences"), ("Faience", "faïences"),
                                  ("chapes", "chapes"), ("Chape", "chapes"), ("falences", "faïences≈falences"), ("carelages", "carrelage≈carelages")]:
            c = copy.deepcopy(base)
            for l in c.lots:
                l.intitule = "Plomberie"
            c.lots[0].intitule = variante
            r = self.profil.appliquer(c)
            self.assertIn(attendu, r["mots_trouves"], variante)

    def test_cpv_seul_dans_un_lot(self):
        c = self._consultation("fiche_CSL_2026_40ZGOQq6QO.html", avis=True)
        for l in c.lots:
            l.intitule = f"Lot {l.numero}"
        c.intitule, c.objet = "Réhabilitation", "Réhabilitation"
        r = self.profil.appliquer(c)
        self.assertEqual(r["criteres"], ["cpv"])
        self.assertEqual({x["code"] for x in r["cpv_trouves"]}, {"45262321", "45431000"})
        self.assertEqual(r["cpv_trouves"][0]["source"], "lot 9")
        self.assertTrue(retenue_par_lots_seulement(c))

    def test_france_metropolitaine_conservee_et_signalee(self):
        c = self._consultation("fiche_CSL_2026_tZUfNmR5_6.html")
        c.lieu_execution_libelle, c.lieux_execution = "France Métropolitaine", lieux.codes_depuis_libelle("France Métropolitaine")
        r = self.profil.appliquer(c)
        self.assertTrue(r["correspond"])
        self.assertEqual(r["zone"], "possible")
        c.lieux_execution = lieux.codes_depuis_libelle("Paris")
        self.assertFalse(self.profil.appliquer(c)["correspond"])
        self.assertEqual(c.profil["zone"], "hors_zone")

    def test_empreintes(self):
        c = self._consultation("fiche_CSL_2026_tZUfNmR5_6.html", avis=True)
        c.calculer_empreintes()
        e1, ef1 = c.empreinte, c.empreinte_fiche
        self.assertEqual((len(e1), len(ef1)), (64, 64))
        c.calculer_empreintes()
        self.assertEqual((c.empreinte, c.empreinte_fiche), (e1, ef1))          # stable
        d = c.champs_empreinte()
        self.assertIn("10:45431000", d["lots_cpv"])
        self.assertEqual(c.champs_empreinte_fiche()["dce"], [("dce-v1.zip", "145.0Mo", "2026-08-03"), ("dce-v2.zip", "82.0Mo", "2026-08-03")])
        c.dce.append({"id": "9", "nom": "dce-v3.zip", "taille": "1.0Mo", "date": "2026-09-20"})
        c.calculer_empreintes()
        self.assertNotEqual(c.empreinte_fiche, ef1)                            # DCE modifié → empreinte fiche différente
        self.assertEqual(c.empreinte, e1)
        c.lots[9].cpv = ["45431000", "45431100"]
        c.calculer_empreintes()
        self.assertNotEqual(c.empreinte, e1)                                   # CPV de lot modifié → empreinte annonce différente


# ---------------------------------------------------------------------------------------------------------------
class TestCollecteSimulee(unittest.TestCase):
    def test_collecte_complete(self):
        res, cl = collecte_simulee()
        s = res.stats
        self.assertEqual(res.plateforme, "achatpublic")
        self.assertEqual((s["liste_lignes"], s["liste_annoncee"], s["examinees"]), (20, 118, 20))
        self.assertEqual((s["marches_uniques"], s["alloties"]), (12, 8))
        self.assertEqual(s["candidates_geo"], 20)                              # Travaux × AURA + France Métropolitaine
        self.assertEqual(s["candidates_zone_possible"], 3)
        self.assertEqual(s["fiches"], 2)                                        # 2 fiches disponibles en fixture, 18 « inexistantes »
        self.assertEqual(sum(1 for e in res.erreurs if "introuvable" in e), 18)
        self.assertEqual(s["avis_lus"], 2)
        self.assertEqual(s["avis_formats"], {"national": 1, "libre": 1})
        self.assertEqual(s["lots_avec_cpv_avis"], 22)
        self.assertEqual(s["lots_inspectes"], 22)
        self.assertIn("maintenance", s)
        # requêtes : 2 pages + 20 fiches + 2 avis
        self.assertEqual(cl.nb_requetes, 24)
        self.assertEqual(s["requetes_http"], 24)
        self.assertTrue(all(m == "POST" or "ficheCsl" in u or "affichageAvis" in u for m, u in [(j[0], j[1] if j[0] == "GET" else "") for j in cl.journal]))
        for m, v in [j for j in cl.journal if j[0] == "POST"]:
            self.assertEqual(v["searchCslBean.dlrpStart"], "")                  # aucun filtre de délai envoyé
            self.assertNotIn("savedRecherche.intitule", v)
        retenues = {c.id: c for c in res.retenues}
        self.assertIn("CSL_2026_tZUfNmR5_6", retenues)
        self.assertIn("CSL_2026_40ZGOQq6QO", retenues)
        self.assertEqual(s["retenues_lots_seulement"], 2)
        self.assertEqual(s["retenues_cpv"], 2)
        c = retenues["CSL_2026_tZUfNmR5_6"]
        self.assertEqual(c.cle, "achatpublic:CSL_2026_tZUfNmR5_6")
        self.assertEqual(c.sources, ["liste", "fiche", "lots", "avis"])
        self.assertEqual(c.statut, "en_ligne")
        self.assertEqual(c.url_fiche, PLATEFORME_ACHATPUBLIC.url_fiche("CSL_2026_tZUfNmR5_6"))
        self.assertEqual(c.objet, "Construction de la salle des fêtes de Jozerand")
        self.assertEqual(c.cpv, ["45000000"])
        self.assertEqual(c.nb_lots, 11)
        self.assertEqual(c.lots[9].cpv, ["45431000"])
        self.assertEqual(c.nb_questions, 44)
        self.assertEqual(len(c.dce), 2)
        self.assertEqual(c.date_limite, "2026-09-21T12:00:00+02:00")
        self.assertIsNotNone(c.empreinte)
        self.assertIn("profil", c.to_dict())
        # les consultations non retenues sont conservées (conserver="toutes") et qualifiées
        self.assertEqual(len(res.consultations), 20)
        self.assertTrue(all(c.profil for c in res.consultations))
        fm = [c for c in res.consultations if c.lieu_execution_libelle == "France Métropolitaine"]
        self.assertEqual(len(fm), 3)
        self.assertTrue(all(c.profil["zone"] == "possible" for c in fm))
        self.assertTrue(all(c.lieux_execution == ["FR"] for c in fm))

    def test_rectificatif_detecte_dans_la_collecte(self):
        page = fx("liste_travaux_R20_p1.html").replace("CSL_2026_Yug-vE8omJ", "CSL_2026_C4j25icAeY")
        cl = FauxClient(pages=("liste_travaux_R20_p1.html",))
        cl.pages = ("_p",)
        cl.post_recherche = lambda v: page if v["searchCslBean.page"] == "0" else "<html>Aucun résultat</html>"   # noqa
        res, _ = collecte_simulee(client=cl, options=OptionsAchatpublic(criteres=criteres_depuis_profil(charger_profil_pilote()), max_pages=1))
        c = next(c for c in res.consultations if c.id == "CSL_2026_C4j25icAeY")
        self.assertTrue(c.rectificatif)
        self.assertEqual([a["rectificatif"] for a in c.avis], [False, True])
        self.assertIn("repoussée", c.avis[1]["resume"])
        self.assertEqual(c.date_limite, "2026-10-02T16:00:00+02:00")        # la fiche porte déjà la date reportée
        self.assertTrue(c.profil["correspond"])
        self.assertEqual(c.profil["champs_source"]["carrelage"], ["lot 14"])
        self.assertEqual(res.stats["consultations_rectificatif"], 1)

    def test_verification_des_absentes(self):
        res, cl = collecte_simulee(cles_a_verifier=["achatpublic:CSL_2026_C4j25icAeY", "achatpublic:CSL_2025_ohq6220-pi",
                                                    "achatpublic:CSL_2026_INCONNU", "achatpublic:CSL_2026_tZUfNmR5_6"])
        s = res.stats
        self.assertEqual(s["verifications_absentes"], 3)                       # tZUfNmR5_6 est dans la liste : pas vérifiée
        self.assertEqual(s["verifications_absentes_en_ligne"], 1)             # C4j25icAeY encore ouverte (hors périmètre de la liste)
        etats = {c.id: c.statut for c in res.consultations}
        self.assertEqual(etats["CSL_2026_C4j25icAeY"], "en_ligne")
        self.assertEqual(etats["CSL_2025_ohq6220-pi"], "cloturee")
        self.assertEqual(etats["CSL_2026_INCONNU"], "inexistante")
        self.assertEqual(len(res.consultations), 23)

    def test_options_fiches_retenues_et_conserver(self):
        profil = charger_profil_pilote()
        res, cl = collecte_simulee(options=OptionsAchatpublic(criteres=criteres_depuis_profil(profil), max_pages=1, completer_fiche="aucune", lire_avis="aucun", conserver="retenues"))
        self.assertEqual(cl.nb_requetes, 1)
        self.assertEqual(res.stats["fiches"], 0)
        # sans fiche, « Construction de la salle des fêtes » n'est PAS détectable (le lot n'est pas dans la liste)
        self.assertNotIn("CSL_2026_tZUfNmR5_6", {c.id for c in res.retenues})
        self.assertTrue(all(c.profil["correspond"] for c in res.consultations))

    def test_mode_rapide_mots_cles_serveur(self):
        profil = charger_profil_pilote()
        res, cl = collecte_simulee(options=OptionsAchatpublic(criteres=criteres_depuis_profil(profil), max_pages=1, mots_cles_serveur=True, completer_fiche="aucune", lire_avis="aucun"))
        mots = [v["searchCslBean.intitule"] for m, v in cl.journal if m == "POST"]
        self.assertEqual(mots, ["carrelage", "faience", "sols", "chape"])
        self.assertEqual(res.stats["examinees"], 10)                             # union dédoublonnée des 4 recherches (même page simulée)

    def test_connecteur_public(self):
        cl = FauxClient()
        res = collecter_achatpublic(options=OptionsAchatpublic(max_pages=1, completer_fiche="aucune", lire_avis="aucun"), client=cl)
        self.assertEqual(res.stats["examinees"], 10)
        self.assertEqual(cl.journal[0][1]["searchCslBean.marche"], "3")
        o = options_achatpublic(charger_profil_pilote(), max_pages=2)
        self.assertEqual(o.criteres.departements[0], "01")


# ---------------------------------------------------------------------------------------------------------------
class TestSuiviAchatpublic(unittest.TestCase):
    def setUp(self):
        self.suivi = Suivi(":memory:")
        self.suivi.declarer_plateforme(PLATEFORME_ACHATPUBLIC)
        self.profil = charger_profil_pilote()
        res, _ = collecte_simulee(profil=self.profil)
        self.base = [c for c in res.consultations if c.statut == "en_ligne" and "fiche" in c.sources]   # 2 fiches complètes
        self.base += [c for c in res.consultations if c.id in ("CSL_2026_Yug-vE8omJ", "CSL_2026_cKl8QPpoan")]  # 2 cartes sans fiche
        for c in self.base:
            c.statut = "en_ligne"
        next(c for c in self.base if c.id == "CSL_2026_tZUfNmR5_6").date_derniere_reponse = "2026-09-14T16:25:00+02:00"

    def tearDown(self):
        self.suivi.fermer()

    def _scan(self, cons, quand, erreurs=None):
        cons = copy.deepcopy(cons)
        for c in cons:
            c.collecte_le = quand
            c.calculer_empreintes()
        return ResultatCollecte(plateforme="achatpublic", collecte_le=quand, consultations=cons,
                                stats={"liste_lignes": sum(1 for c in cons if c.statut == "en_ligne")}, erreurs=list(erreurs or []))

    def test_premier_scan_puis_identique(self):
        b1 = self.suivi.enregistrer_scan(self._scan(self.base, T1), self.profil.code)
        self.assertEqual(len(b1.nouveaux), 4)
        fiche = self.suivi.consultation("achatpublic:CSL_2026_tZUfNmR5_6")
        self.assertEqual((fiche["etat"], fiche["version_courante"], fiche["profil_correspond"], fiche["id_plateforme"], fiche["org"]),
                         ("active", 1, 1, "CSL_2026_tZUfNmR5_6", ""))
        self.assertEqual(fiche["profil_code"], self.profil.code)
        d = json.loads(fiche["donnees_json"])
        self.assertEqual(d["lots"][9]["cpv"], ["45431000"])
        self.assertEqual(len(d["dce"]), 2)
        b2 = self.suivi.enregistrer_scan(self._scan(self.base, T2), self.profil.code)
        self.assertEqual((len(b2.identiques), len(b2.modifies), len(b2.clotures), len(b2.disparus)), (4, 0, 0, 0))
        self.assertEqual(self.suivi.consultation("achatpublic:CSL_2026_tZUfNmR5_6")["version_courante"], 1)

    def test_modifications_simulees(self):
        self.suivi.enregistrer_scan(self._scan(self.base, T1), self.profil.code)
        cons = copy.deepcopy(self.base)
        c = next(x for x in cons if x.id == "CSL_2026_tZUfNmR5_6")
        c.date_limite = "2026-10-02T16:00:00+02:00"                                   # report
        c.lots[9].intitule = "CARRELAGE - FAIENCE - CHAPE"                            # lot renommé
        c.lots.append(Lot(numero=12, intitule="SOLS SOUPLES", cpv=["45432111"]))       # lot ajouté (+ CPV de lot)
        c.nb_lots = 12
        c.lots[0].cpv = ["45262660"]                                                  # CPV de lot modifié
        c.dce.append({"id": "9", "nom": "dce-v3.zip", "taille": "90.0Mo", "date": "2026-09-19"})   # DCE modifié
        c.avis.append({"numero": "4330000", "format": "XML", "taille": "3 Ko", "date": "2026-09-19", "type": "Rectificatif", "docs": "1", "rectificatif": True})
        c.nb_questions = 45
        c.date_derniere_reponse = "2026-09-19T10:00:00+02:00"
        c.intitule = "Construction de la salle des fêtes (rectifié)"
        b = self.suivi.enregistrer_scan(self._scan(cons, T2), self.profil.code)
        self.assertEqual(list(b.modifies), ["achatpublic:CSL_2026_tZUfNmR5_6"])
        champs = {ch.champ: ch for ch in b.modifies["achatpublic:CSL_2026_tZUfNmR5_6"]}
        self.assertEqual(set(champs), {"date_limite", "intitule", "nb_lots", "lots", "lots_cpv", "nb_questions", "date_derniere_reponse", "dce", "avis"})
        self.assertEqual(champs["lots"].detail, {"ajoutes": ["CARRELAGE - FAIENCE - CHAPE", "SOLS SOUPLES"], "retires": ["CARRELAGE-FAIENCE"]})
        self.assertEqual(sorted(champs["lots_cpv"].detail["ajoutes"]), ["12:45432111", "1:45262660"])
        self.assertEqual(champs["lots_cpv"].detail["retires"], ["1:45223220"])
        self.assertEqual(champs["dce"].detail["ajoutes"], [("dce-v3.zip", "90.0Mo", "2026-09-19")])
        self.assertEqual(champs["avis"].detail["ajoutes"], [("4330000", "2026-09-19", "Rectificatif")])
        self.assertIn("dce ajouté(s) : dce-v3.zip 90.0Mo 2026-09-19", champs["dce"].resume())
        h = self.suivi.historique("achatpublic:CSL_2026_tZUfNmR5_6")
        self.assertEqual([v["version"] for v in h["versions"]], [1, 2])
        self.assertTrue(json.loads(self.suivi.consultation("achatpublic:CSL_2026_tZUfNmR5_6")["donnees_json"])["avis"][1]["rectificatif"])
        v1 = self.suivi.version("achatpublic:CSL_2026_tZUfNmR5_6", 1)
        self.assertEqual(v1["date_limite"], "2026-09-21T12:00:00+02:00")

    def test_fiche_non_relue_ne_cree_pas_de_faux_changement(self):
        self.suivi.enregistrer_scan(self._scan(self.base, T1), self.profil.code)
        cons = copy.deepcopy(self.base)
        c = next(x for x in cons if x.id == "CSL_2026_tZUfNmR5_6")
        c.sources, c.dce, c.avis, c.nb_questions, c.date_derniere_reponse = ["liste"], [], [], None, None    # fiche non lue ce jour-là
        b = self.suivi.enregistrer_scan(self._scan(cons, T2), self.profil.code)
        self.assertEqual(len(b.identiques), 4)
        d = json.loads(self.suivi.consultation("achatpublic:CSL_2026_tZUfNmR5_6")["donnees_json"])
        self.assertEqual(len(d["dce"]), 2)                                            # meilleur état connu conservé
        self.assertEqual(d["sources"], ["liste", "fiche", "lots", "avis"])

    def test_disparition_reapparition_et_cloture(self):
        self.suivi.enregistrer_scan(self._scan(self.base, T1), self.profil.code)
        # 40ZGOQq6QO (limite 24/09) absente le 19/09 → DISPARU ; Yug-vE8omJ (limite 21/09) absente le 5/10 → CLOTURE
        sans = [c for c in self.base if c.id != "CSL_2026_40ZGOQq6QO"]
        b = self.suivi.enregistrer_scan(self._scan(sans, T2), self.profil.code)
        self.assertEqual(b.disparus, ["achatpublic:CSL_2026_40ZGOQq6QO"])
        self.assertEqual(self.suivi.consultation("achatpublic:CSL_2026_40ZGOQq6QO")["etat"], "disparue")
        b = self.suivi.enregistrer_scan(self._scan(self.base, T3), self.profil.code)
        self.assertEqual(list(b.reapparus), ["achatpublic:CSL_2026_40ZGOQq6QO"])
        self.assertEqual(self.suivi.consultation("achatpublic:CSL_2026_40ZGOQq6QO")["etat"], "active")
        sans = [c for c in self.base if c.id != "CSL_2026_Yug-vE8omJ"]
        b = self.suivi.enregistrer_scan(self._scan(sans, T4), self.profil.code)
        self.assertEqual(b.clotures, ["achatpublic:CSL_2026_Yug-vE8omJ"])
        # une consultation vérifiée « clôturée » par sa fiche (statut cloturee, présente mais non active) → CLOTURE
        cons = copy.deepcopy(self.base)
        c = next(x for x in cons if x.id == "CSL_2026_tZUfNmR5_6")
        c.statut = "cloturee"
        b = self.suivi.enregistrer_scan(self._scan(cons, T4), self.profil.code)
        self.assertIn("achatpublic:CSL_2026_tZUfNmR5_6", b.clotures)
        statuts = [o["statut"] for o in self.suivi.historique("achatpublic:CSL_2026_tZUfNmR5_6")["observations"]]
        self.assertEqual(statuts[-1], "CLOTURE")

    def test_fiche_cloturee_sans_date_limite(self):
        """Consultation à date « Indéterminée » (SAD) dont la fiche est clôturée : CLOTURE, pas DISPARU — dès la
        première détection comme après une période active."""
        cons = copy.deepcopy(self.base)
        c = next(x for x in cons if x.id == "CSL_2026_40ZGOQq6QO")
        c.date_limite, c.statut = None, "cloturee"
        b = self.suivi.enregistrer_scan(self._scan(cons, T1), self.profil.code)
        self.assertEqual(self.suivi.consultation("achatpublic:CSL_2026_40ZGOQq6QO")["etat"], "cloturee")
        c.statut = "en_ligne"
        self.suivi.enregistrer_scan(self._scan(cons, T2), self.profil.code)
        self.assertEqual(self.suivi.consultation("achatpublic:CSL_2026_40ZGOQq6QO")["etat"], "active")
        c.statut = "cloturee"
        b = self.suivi.enregistrer_scan(self._scan(cons, T3), self.profil.code)
        self.assertEqual(b.clotures, ["achatpublic:CSL_2026_40ZGOQq6QO"])
        self.assertEqual(b.disparus, [])

    def test_liste_incomplete_ne_cloture_pas(self):
        self.suivi.enregistrer_scan(self._scan(self.base, T1), self.profil.code)
        b = self.suivi.enregistrer_scan(self._scan(self.base[:1], T4, erreurs=["liste: timeout"]), self.profil.code)
        self.assertFalse(b.liste_complete)
        self.assertEqual((b.clotures, b.disparus), ([], []))

    def test_comparer_ignore_les_champs_absents(self):
        a = self.base[0].to_dict()
        b = copy.deepcopy(a)
        b["dce"], b["avis"], b["lots"] = [], [], []
        self.assertEqual(comparer(a, b), [])


if __name__ == "__main__":
    unittest.main()
