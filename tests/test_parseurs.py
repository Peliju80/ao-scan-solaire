"""Tests hors ligne des parseurs MPE sur les captures de l'audit Ain du 18/09/2026."""
import unittest

from ao_collecte.mpe import prado
from ao_collecte.mpe.parse_fiche import parser_fiche
from ao_collecte.mpe.parse_liste import parser_liste
from ao_collecte.mpe.parse_lots import parser_lots
from ao_collecte.mpe.parse_rss import parser_rss

from .util import lire


class TestParseListe(unittest.TestCase):
    def test_recherche_carrelage_4_lignes(self):
        page = parser_liste(lire("liste_recherche_carrelage.html"))
        self.assertEqual(page.nb_resultats, 4)
        self.assertEqual([l.id for l in page.lignes], [509948, 509959, 509925, 509921])
        l = page.lignes[3]
        self.assertEqual((l.org, l.procedure, l.procedure_libelle, l.categorie), ("ad_374", "MAPA", "Procédure adaptée", "Travaux"))
        self.assertEqual(l.reference, "SERA_CENTRETECHNIQUE")
        self.assertTrue(l.intitule.startswith("Marché de construction du centre technique du SERA"))
        self.assertTrue(l.objet.startswith("Le marché a pour objet"))
        self.assertIn("Syndicat des eaux", l.organisme)
        self.assertEqual(l.publie_le, "2026-08-13")
        self.assertEqual(l.date_limite, "2026-09-25T12:00:00+02:00")
        self.assertEqual((l.nb_lots, l.lieux_execution), (14, ["01"]))
        self.assertIn("DUME standard", l.pictos)

    def test_allcons_pagination(self):
        p1 = parser_liste(lire("liste_allcons_p1_10.html"))
        p2 = parser_liste(lire("liste_allcons_p2_20.html"))
        self.assertEqual((p1.nb_resultats, p1.nb_pages, p1.page_courante, p1.taille_page, len(p1.lignes)), (47, 5, 1, 10, 10))
        self.assertEqual((p2.nb_resultats, p2.nb_pages, p2.page_courante, p2.taille_page, len(p2.lignes)), (47, 3, 2, 20, 20))
        self.assertFalse({l.id for l in p1.lignes} & {l.id for l in p2.lignes})

    def test_html_brut_sans_javascript(self):
        """Capture obtenue avec requests (pas Playwright) : les infobulles sont dans ``title=`` et non
        ``data-original-title=`` ; le parseur doit lire les deux formes."""
        page = parser_liste(lire("liste_allcons_p1_10_brut.html"))
        self.assertEqual(page.nb_resultats, 47)
        self.assertEqual(len(page.lignes), 10)
        for l in page.lignes:
            self.assertTrue(l.intitule and l.objet and l.organisme and l.procedure and l.date_limite, l.id)
        l = page.lignes[0]
        self.assertEqual((l.id, l.procedure, l.procedure_libelle), (507949, "SAD-A", "Système d'Acquisition Dynamique"))

    def test_fiche_procedure_vide(self):
        """Fiche 509929 : le champ « Procédure : » est vide côté plateforme → None, le reste est lu."""
        f = parser_fiche(lire("fiche_509929.html"))
        self.assertIsNone(f.procedure_libelle)
        self.assertEqual((f.reference, f.nb_lots, f.cpv, f.date_limite), ("2025-18", 8, ["45000000"], "2026-10-12T14:00:00+02:00"))
        self.assertEqual((f.taille_rc, f.taille_dce), ("429,93Ko", "102,05Mo"))

    def test_recherche_sauvegardee_952(self):
        page = parser_liste(lire("liste_recherche_952_aura.html"))
        self.assertEqual(page.nb_resultats, 5)
        self.assertEqual({l.id for l in page.lignes}, {509929, 509948, 509959, 509925, 509921})


class TestParseRss(unittest.TestCase):
    def test_flux_online(self):
        flux = parser_rss(lire("rssOnline_2026-09-18.xml", binaire=True))
        self.assertEqual(flux.genere_le, "2026-09-18T06:33:02+02:00")
        self.assertEqual(len(flux.items), 61)
        self.assertEqual(sum(1 for i in flux.items if i.type_avis == "AAPC"), 48)
        it = next(i for i in flux.items if i.id == 509921)
        self.assertEqual((it.org, it.procedure, it.categorie, it.reference), ("ad_374", "MAPA", "Travaux", "SERA_CENTRETECHNIQUE"))
        self.assertEqual(it.date_limite, "2026-09-25T12:00:00+02:00")
        self.assertEqual(it.date_publication, "2026-08-13T10:56:00+02:00")
        self.assertEqual(it.cpv, ["45210000", "45112500", "45262500", "45261000"])
        self.assertEqual(len(it.lots), 14)
        self.assertIn("CHAPES - CARRELAGE - FAIENCE", it.lots)
        self.assertEqual((it.organisme_siren, it.organisme_code_postal, it.lieux_execution), ("250101839", "01500", ["01"]))

    def test_date_1970_ignoree(self):
        from ao_collecte.mpe.dates import depuis_rfc822
        self.assertIsNone(depuis_rfc822("Thu, 01 Jan 1970 01:00:00 +0100"))


class TestParseFiche(unittest.TestCase):
    def test_fiche_509921(self):
        f = parser_fiche(lire("fiche_509921.html"))
        self.assertEqual(f.date_limite, "2026-09-25T12:00:00+02:00")
        self.assertEqual(f.reference, "SERA_CENTRETECHNIQUE")
        self.assertEqual(f.service, "AD_374 - Syndicat des eaux de la région d'Ambérieu")
        self.assertEqual(f.procedure_libelle, "Procédure adaptée > 90 k EUR HT")
        self.assertEqual((f.categorie, f.nb_lots, f.lieux_execution), ("Travaux", 14, ["01"]))
        self.assertEqual(f.cpv, ["45210000", "45112500", "45262500", "45261000"])
        self.assertEqual((f.taille_rc, f.taille_dce, f.taille_complement, f.nb_questions), ("600,26Ko", "40,96Mo", "187,04Ko", 0))


class TestParseLots(unittest.TestCase):
    def test_popup_14_lots(self):
        lots = parser_lots(lire("lots_509921.html"))
        self.assertEqual(len(lots), 14)
        self.assertEqual([l.numero for l in lots], list(range(1, 15)))
        self.assertEqual(lots[0].intitule, "TERRASSEMENTS- VRD ESPACES VERTS")
        self.assertEqual(lots[0].cpv, ["45112500", "45112710"])
        self.assertEqual(lots[0].categorie, "Travaux")
        self.assertTrue(lots[0].description.startswith("Les travaux comprennent la réalisation des terrassements"))
        lot10 = lots[9]
        self.assertEqual((lot10.intitule, lot10.cpv), ("CHAPES - CARRELAGE - FAIENCE", ["45431000"]))


class TestPrado(unittest.TestCase):
    def test_champs_et_postback(self):
        html = lire("liste_allcons_p1_10.html")
        champs = prado.champs_formulaire(html)
        self.assertIn("PRADO_PAGESTATE", champs)
        self.assertEqual(champs["ctl0$CONTENU_PAGE$resultSearch$listePageSizeTop"], "10")
        corps = prado.charge_postback(html, "ctl0$CONTENU_PAGE$resultSearch$DefaultButtonTop",
                                      {"ctl0$CONTENU_PAGE$resultSearch$numPageTop": "2"})
        self.assertEqual(corps["PRADO_POSTBACK_TARGET"], "ctl0$CONTENU_PAGE$resultSearch$DefaultButtonTop")
        self.assertEqual(corps["ctl0$CONTENU_PAGE$resultSearch$numPageTop"], "2")

    def test_garde_fous(self):
        html = lire("liste_allcons_p1_10.html")
        for cible in ("ctl0$CONTENU_PAGE$AdvancedSearch$saveRecherche", "ctl0$CONTENU_PAGE$afficherMonPanier",
                      "ctl0$CONTENU_PAGE$EntrepriseFormulaireDemande$validateButton", "ctl0$CONTENU_PAGE$rechercheFavorites$cofirmSupression"):
            with self.assertRaises(prado.CibleInterdite):
                prado.charge_postback(html, cible)
        with self.assertRaises(prado.CibleInterdite):
            prado.charge_postback(html, "ctl0$CONTENU_PAGE$resultSearch$DefaultButtonTop",
                                  {"ctl0$CONTENU_PAGE$AdvancedSearch$sauvegardeAlerte": "on"})


if __name__ == "__main__":
    unittest.main()
