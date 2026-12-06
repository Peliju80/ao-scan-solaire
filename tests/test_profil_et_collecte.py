"""Filtre métier, fusion RSS + liste + lots + fiche, empreintes — hors ligne, avec un client simulé."""
import unittest

from ao_collecte.connecteurs.ain import PLATEFORME_AIN, charger_profil_pilote
from ao_collecte.mpe.collecte import CollecteurMpe, OptionsCollecte, _depuis_rss
from ao_collecte.mpe.modele import Consultation, Lot
from ao_collecte.mpe.parse_rss import parser_rss

from .util import lire

IDS_RECHERCHE_952 = {509929, 509948, 509959, 509925, 509921}   # résultats réels du 18/09/2026 (après-midi)
ID_CLOTUREE_A_MIDI = 509911                                    # dans le RSS du matin, clôturée à 12:00


class ClientSimule:
    """Rejoue les captures : RSS, liste (postbacks), popup lots, fiche. Aucun accès réseau."""

    def __init__(self):
        self.appels = []

    @property
    def nb_requetes(self):
        return len(self.appels)

    def get_octets(self, url):
        self.appels.append(("GET", url))
        assert url.endswith("rssOnline.xml")
        return lire("rssOnline_2026-09-18.xml", binaire=True)

    def get(self, url):
        self.appels.append(("GET", url))
        if "AllCons" in url:
            return lire("liste_allcons_p1_10.html")
        if "PopUpDetailLots" in url:
            return lire("lots_509921.html")
        if "/entreprise/consultation/509921?" in url:
            return lire("fiche_509921.html")
        if "/entreprise/consultation/" in url:      # autres fiches : page vide (non capturée)
            return '<html><body><div id="middle"></div></body></html>'
        raise AssertionError("URL inattendue : " + url)

    def postback(self, url, page_html, cible, valeurs=None):
        self.appels.append(("POST", cible, dict(valeurs or {})))
        if cible.endswith("listePageSizeTop"):
            # page 1 en 20/page : on rejoue la capture 10/page (contient les 3 consultations publiées après le RSS)
            # en simulant l'état « 20 par page, 3 pages »
            page1 = lire("liste_allcons_p1_10.html")
            page1 = page1.replace('<option selected="selected" value="10">10</option>\n<option value="20">20</option>',
                                  '<option value="10">10</option>\n<option selected="selected" value="20">20</option>')
            return page1.replace('id="ctl0_CONTENU_PAGE_resultSearch_nombrePageTop">5<',
                                 'id="ctl0_CONTENU_PAGE_resultSearch_nombrePageTop">3<')
        # pages 2 et 3 : on rejoue la capture de la page 2 (mécanique de pagination)
        return lire("liste_allcons_p2_20.html")


def consultations_rss():
    flux = parser_rss(lire("rssOnline_2026-09-18.xml", binaire=True))
    return [_depuis_rss(PLATEFORME_AIN, it) for it in flux.items if it.type_avis == "AAPC"]


class TestProfilMetier(unittest.TestCase):
    def setUp(self):
        self.profil = charger_profil_pilote()

    def test_profil_pilote_charge(self):
        self.assertEqual(self.profil.mots_cles, ["carrelage", "faïences", "sols", "chapes"])
        self.assertEqual((self.profil.logique, self.profil.categorie), ("OU", "Travaux"))
        self.assertEqual(len(self.profil.departements), 12)

    def test_reproduit_la_recherche_metier_952(self):
        """Le filtre local sur le RSS retrouve exactement la recherche sauvegardée « Appels d'offres AURA »
        (+ 509911, listée le matin dans le RSS mais clôturée à 12:00, donc absente l'après-midi)."""
        retenues = {c.id for c in consultations_rss() if self.profil.appliquer(c)["correspond"]}
        self.assertEqual(retenues, IDS_RECHERCHE_952 | {ID_CLOTUREE_A_MIDI})

    def test_mots_trouves_dans_les_lots_uniquement(self):
        c = next(c for c in consultations_rss() if c.id == 509921)
        r = self.profil.appliquer(c)
        self.assertTrue(r["correspond"])
        self.assertEqual(set(r["mots_trouves"]), {"carrelage", "faïences", "sols", "chapes"})
        self.assertEqual(r["lots_correspondants"], ["CHAPES - CARRELAGE - FAIENCE", "SOLS SOUPLES"])

    def test_tolerance_accents_pluriel_categorie_zone(self):
        def cons(i, **kw):
            base = dict(plateforme="ain", id=i, org="x", categorie="Travaux", lieux_execution=["01"])
            base.update(kw)
            return Consultation(**base)
        r = self.profil.appliquer(cons(1, intitule="Test", lots=[Lot(1, "Carrelages – Faïences"), Lot(2, "Chape fluide")]))
        self.assertEqual(set(r["mots_trouves"]), {"carrelage", "faïences", "chapes"})
        self.assertFalse(self.profil.appliquer(cons(2, intitule="Fourniture de carrelage", categorie="Fournitures"))["correspond"])
        self.assertFalse(self.profil.appliquer(cons(3, intitule="Carrelage", lieux_execution=["75"]))["correspond"])
        r4 = self.profil.appliquer(cons(4, intitule="Réfection du sol"))                                # « sols » ↔ « sol » : trouvé…
        self.assertEqual((r4["mots_trouves"], r4["correspond"], r4["rejet_metier"]), (["sols"], False, "signal_conditionnel_seul"))   # … mais conditionnel (v3)
        self.assertFalse(self.profil.appliquer(cons(5, intitule="Isolation des combles"))["correspond"])  # pas « sol » dans « isolation »
        r6 = self.profil.appliquer(cons(6, intitule="Carrelage", lieux_execution=[]))
        self.assertTrue(r6["correspond"] and r6["lieux_inconnus"])


class TestCollecteSimulee(unittest.TestCase):
    def test_fusion_rss_liste_lots_fiche_et_empreintes(self):
        client = ClientSimule()
        res = CollecteurMpe(PLATEFORME_AIN, client).collecter(charger_profil_pilote(), OptionsCollecte())
        cles = {c.cle for c in res.consultations}
        self.assertIn("ain:509921:ad_374", cles)
        self.assertIn("ain:509948:ad_243", cles)
        # 509948 : RSS + liste (page 2 capturée) + fiche → fusion des trois sources
        c = next(c for c in res.consultations if c.id == 509948)
        self.assertEqual(c.statut, "en_ligne")
        self.assertEqual(c.sources, ["rss", "liste", "lots", "fiche"])  # retenue → lots enrichis (popup) + fiche
        self.assertEqual(c.reference, "2026-CN-379-178")
        self.assertEqual(c.organisme_nom, "Logidia")                   # RSS
        self.assertIn("Logidia (01960", c.organisme)                  # liste
        self.assertTrue(c.profil["correspond"])
        # 509921 : dans le RSS mais en page 3 réelle (non capturée) → rss_seulement ; fiche complète
        c = next(c for c in res.consultations if c.id == 509921)
        self.assertEqual(c.statut, "rss_seulement")
        self.assertEqual(c.sources, ["rss", "lots", "fiche"])
        self.assertEqual(c.lots[9].cpv, ["45431000"])                  # CPV du lot via la popup
        self.assertEqual(c.reference, "SERA_CENTRETECHNIQUE")
        self.assertEqual(c.organisme_siren, "250101839")
        self.assertEqual((c.taille_rc, c.taille_dce, c.nb_questions), ("600,26Ko", "40,96Mo", 0))   # fiche
        self.assertTrue(c.profil["correspond"])
        self.assertEqual((len(c.empreinte), len(c.empreinte_fiche)), (64, 64))
        # consultations publiées après le RSS : présentes seulement via la liste, statut en_ligne
        seulement_liste = [x for x in res.consultations if x.sources[0] == "liste"]
        self.assertTrue(seulement_liste and all(x.statut == "en_ligne" for x in seulement_liste))
        # aucune URL d'écriture / de retrait appelée
        for appel in client.appels:
            self.assertNotIn("DemandeTelechargementDce", str(appel))
            self.assertNotIn("Download", str(appel))
        self.assertEqual(res.stats["retenues"], len(res.retenues))
        self.assertGreaterEqual(res.stats["retenues"], 5)

    def test_sans_rss_la_liste_suffit(self):
        client = ClientSimule()
        res = CollecteurMpe(PLATEFORME_AIN, client).collecter(None, OptionsCollecte(utiliser_rss=False, completer_fiche="aucune"))
        self.assertTrue(res.consultations)
        self.assertTrue(all(c.sources == ["liste"] for c in res.consultations if not c.lots))

    def test_empreinte_stable_et_sensible(self):
        c = next(c for c in consultations_rss() if c.id == 509921)
        c.calculer_empreintes()
        e1 = c.empreinte
        c.calculer_empreintes()
        self.assertEqual(e1, c.empreinte)
        c.date_limite = "2026-10-02T12:00:00+02:00"
        c.calculer_empreintes()
        self.assertNotEqual(e1, c.empreinte)


if __name__ == "__main__":
    unittest.main()
