"""Test réel Achatpublic (réseau) — exécuté seulement si AO_TEST_RESEAU=1. Lecture seule, accès publics, aucun
identifiant, recherche temporaire non sauvegardée, aucun retrait/téléchargement de DCE. Pour rester court, ce
test se limite à 2 pages de liste (20 consultations) : le scan complet passe par ``scripts/collecter.py achatpublic``."""
import os
import unittest

from ao_collecte.achatpublic.collecte import OptionsAchatpublic
from ao_collecte.achatpublic.parse_fiche import parser_fiche
from ao_collecte.achatpublic.client import ClientAchatpublic
from ao_collecte.achatpublic.plateforme import PLATEFORME_ACHATPUBLIC
from ao_collecte.connecteurs.achatpublic import charger_profil_pilote, collecter_achatpublic, criteres_depuis_profil


@unittest.skipUnless(os.environ.get("AO_TEST_RESEAU") == "1", "réseau désactivé (AO_TEST_RESEAU=1 pour activer)")
class TestReelAchatpublic(unittest.TestCase):
    def test_collecte_publique_deux_pages(self):
        profil = charger_profil_pilote()
        res = collecter_achatpublic(profil, OptionsAchatpublic(criteres=criteres_depuis_profil(profil), max_pages=2))
        self.assertFalse(res.erreurs, res.erreurs)
        self.assertEqual(res.stats["liste_lignes"], 20)
        self.assertGreater(res.stats["liste_annoncee"], 20)
        self.assertEqual(res.stats["fiches"], res.stats["candidates_geo"])
        self.assertLess(res.stats["requetes_http"], 60)
        for c in res.consultations:
            self.assertTrue(c.cle.startswith("achatpublic:CSL_"), c.cle)
            self.assertEqual(c.org, "")
            self.assertTrue(c.empreinte and c.url_fiche)
            self.assertIn("fiche", c.sources)
            self.assertIn(c.statut, ("en_ligne", "cloturee"))
            self.assertEqual(c.categorie, "Travaux")
            if (c.nb_lots or 0) > 0:
                self.assertEqual(len(c.lots), c.nb_lots, c.cle)
            self.assertIn(c.profil["zone"], ("certaine", "possible", "inconnue"))

    def test_pcslid_stable_entre_deux_lectures(self):
        """La même fiche relue donne la même clé, le même intitulé et la même date limite (identifiant stable)."""
        profil = charger_profil_pilote()
        res = collecter_achatpublic(profil, OptionsAchatpublic(criteres=criteres_depuis_profil(profil), max_pages=1, completer_fiche="aucune", lire_avis="aucun"))
        c = res.consultations[0]
        f = parser_fiche(ClientAchatpublic(PLATEFORME_ACHATPUBLIC).get(PLATEFORME_ACHATPUBLIC.url_fiche(str(c.id))))
        self.assertTrue(f.existe)
        self.assertEqual(f.intitule, c.intitule)
        self.assertEqual(f.date_limite, c.date_limite)
