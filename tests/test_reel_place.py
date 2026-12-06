"""Test réel PLACE (réseau) — exécuté seulement si AO_TEST_RESEAU=1. Lecture seule, accès publics, aucun
identifiant, recherche temporaire non sauvegardée, aucun retrait de DCE."""
import os
import unittest

from ao_collecte.connecteurs.place import charger_profil_pilote, collecter_place


@unittest.skipUnless(os.environ.get("AO_TEST_RESEAU") == "1", "réseau désactivé (AO_TEST_RESEAU=1 pour activer)")
class TestReelPlace(unittest.TestCase):
    def test_collecte_publique_recherche_filtree(self):
        res = collecter_place(charger_profil_pilote())
        self.assertFalse(res.erreurs, res.erreurs)
        self.assertGreater(res.stats["rss_consultations"], 100)          # rssTr.xml : ~530 items Travaux
        self.assertIn("liste_lignes", res.stats)                          # recherche temporaire lue
        # v0.2 (18/09/2026, options A + C validées) = 166 requêtes mesurées ; l'énumération AllCons (105 pages × 20) en ferait bien plus
        self.assertLess(res.stats["requetes_http"], 250)                  # jamais l'énumération AllCons (105 pages)
        self.assertTrue(all(c.cle.startswith("place:") and c.empreinte for c in res.consultations))
        self.assertTrue(all(c.profil.get("correspond") or c.statut == "en_ligne" for c in res.consultations))
        self.assertGreaterEqual(len(res.retenues), 1)
        for c in res.retenues:
            self.assertTrue(c.date_limite, c.cle)
            self.assertIn("fiche", c.sources)
            self.assertTrue(c.profil["criteres"], c.cle)
