"""Test réseau AWS Solutions (ignoré sans ``AO_TEST_RESEAU=1``) : connexion Keycloak (identifiants de l'environnement / .env),
une page de la recherche temporaire par mots, aucune page d'avis ouverte. Lecture seule ; aucun jeton ni identifiant affiché."""
import os
import unittest

from ao_collecte.aws.client import ClientAws
from ao_collecte.aws.plateforme import PLATEFORME_AWS
from ao_collecte.aws.recherche import CriteresAws, corps, criteres_mots
from ao_collecte.aws.parse_liste import parser_element


@unittest.skipUnless(os.environ.get("AO_TEST_RESEAU") == "1", "test réseau (AO_TEST_RESEAU=1)")
class TestReelAws(unittest.TestCase):
    def test_connexion_et_une_page_de_recherche(self):
        c = ClientAws(PLATEFORME_AWS)
        try:
            j = c.rechercher(corps(criteres_mots(CriteresAws(mots=["carrelage", "faience", "chape", "sols"])), 0))
            self.assertIn("content", j)
            self.assertIn("totalPages", j)
            self.assertEqual(j.get("size"), 50)
            elems = [parser_element(e) for e in j["content"]]
            self.assertTrue(elems)
            self.assertTrue(all(e.reference_aws and e.date_limite and e.url_avis for e in elems))
            self.assertEqual(c.nb_avis, 0)
            self.assertEqual(c.auth.nb_connexions, 1)
        finally:
            c.fermer()
        self.assertFalse(c.auth.connecte)
