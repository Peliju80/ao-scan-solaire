"""Test réel (réseau) — exécuté seulement si AO_TEST_RESEAU=1. Lecture seule, accès publics, aucun identifiant."""
import os
import unittest

from ao_collecte.connecteurs.ain import charger_profil_pilote, collecter_ain
from ao_collecte.mpe.collecte import OptionsCollecte


@unittest.skipUnless(os.environ.get("AO_TEST_RESEAU") == "1", "réseau désactivé (AO_TEST_RESEAU=1 pour activer)")
class TestReelAin(unittest.TestCase):
    def test_collecte_publique(self):
        res = collecter_ain(charger_profil_pilote(), OptionsCollecte(completer_fiche="retenues"))
        self.assertFalse(res.erreurs, res.erreurs)
        self.assertGreater(len(res.consultations), 10)
        self.assertTrue(all(c.cle.startswith("ain:") and c.empreinte for c in res.consultations))
        self.assertTrue(all(c.date_limite for c in res.consultations if c.statut == "en_ligne"))
        self.assertGreaterEqual(len(res.retenues), 1)
        for c in res.retenues:
            self.assertIn("fiche", c.sources)
            self.assertTrue(c.lots, c.cle)
