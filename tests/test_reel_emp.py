"""Test réseau e-marchespublics (ignoré sans ``AO_TEST_RESEAU=1``) : page région, une recherche publique temporaire d'un mot,
aucune page d'avis ouverte (le quota est réservé aux scans). Public, sans identifiant."""
import os
import unittest

from ao_collecte.emp.client import ClientEmp
from ao_collecte.emp.parse_liste import parser_cartes
from ao_collecte.emp.plateforme import PLATEFORME_EMP

AURA = ["01", "03", "07", "15", "26", "38", "42", "43", "63", "69", "73", "74"]


@unittest.skipUnless(os.environ.get("AO_TEST_RESEAU") == "1", "test réseau (AO_TEST_RESEAU=1)")
class TestReelEmp(unittest.TestCase):
    def test_recherche_publique_un_mot(self):
        c = ClientEmp(PLATEFORME_EMP)
        html = c.page_region()
        self.assertTrue(c.csrf, "jeton CSRF absent de la page région")
        self.assertGreaterEqual(len(parser_cartes(html)), 1)
        c.recherche("category", "travaux")
        c.recherche("where", AURA)
        j = c.recherche("what", ["carrelage"])
        self.assertIn("nbResult", j)
        cartes = parser_cartes(j["view"])
        self.assertTrue(cartes)
        self.assertTrue(all(k.id and k.url and k.date_limite for k in cartes))
        self.assertEqual(c.ouvertures_avis, 0)


@unittest.skipUnless(os.environ.get("AO_TEST_RESEAU") == "1", "test réseau (AO_TEST_RESEAU=1)")
class TestReelEmpEspaceConnecte(unittest.TestCase):
    """Espace connecté, LECTURE SEULE (ignoré sans ``AO_TEST_RESEAU=1`` ; ignoré aussi sans ``EMP_LOGIN``/``EMP_PASSWORD``) :
    connexion, toutes les pages de « Mes alertes reçues », puis DEUX pages d'avis connectées au plus (un hébergé : 1182792 ;
    un relais presse : 1177356). Aucun Dossier ouvert, aucun favori/corbeille/mémo, aucun POST autre que la connexion."""

    def test_alertes_recues_et_deux_avis(self):
        from ao_collecte.emp.parse_alertes import a_page_suivante, compteurs, parser_alertes
        from ao_collecte.emp.parse_avis import parser_avis_prive
        from ao_collecte.emp.prive import ClientEmpPrive, IdentifiantsAbsents, identifiants_disponibles
        if not identifiants_disponibles():
            self.skipTest("EMP_LOGIN / EMP_PASSWORD non configurés")
        c = ClientEmpPrive(PLATEFORME_EMP)
        self.assertTrue(c.connecter())
        gratuits, abonnes, pages = {}, 0, 0
        page = 1
        while page <= PLATEFORME_EMP.max_pages_alertes:
            html = c.page_alertes(page)
            pages += 1
            if page == 1:
                self.assertIsNotNone(compteurs(html)["gratuits_affiches"])
            for l in parser_alertes(html):
                if l.abonne:
                    abonnes += 1
                elif l.gratuit and l.id:
                    gratuits[l.id] = l
            if not a_page_suivante(html, page):
                break
            page += 1
        self.assertGreater(pages, 1)
        self.assertGreater(len(gratuits), 0)
        self.assertGreater(abonnes, 0)
        with_dossier = [l for l in gratuits.values() if l.dossier_uuid]
        self.assertTrue(with_dossier, "au moins un Gratuit hébergé avec lien Dossier attendu")
        self.assertTrue(all(len(l.dossier_uuid) == 36 for l in with_dossier))
        # deux avis connectés au plus (quota commun : 2 / 20)
        a = parser_avis_prive(c.ouvrir_avis("1182792"))
        self.assertEqual((a.format, a.identifiant), ("fns", "1182792"))
        self.assertTrue(a.lots and a.objet and a.objet != a.texte)
        b = parser_avis_prive(c.ouvrir_avis("1177356"))
        self.assertEqual(b.identifiant, "1177356")
        self.assertTrue(b.objet and b.objet != b.texte and b.lots)
        self.assertEqual(c.quota.ouvertures, 2)
        # preuves : aucun Dossier, aucune écriture
        self.assertFalse(c.a_ouvert_un_dossier())
        urls = c.urls_visitees()
        self.assertTrue(all(not any(x in u for x in ("dossier_de_consultation", "getfile", "procedure_trash", "&f=", "memo", "option_payante", "deposer", "question")) for u in urls))
        self.assertEqual(sum(1 for m, _, _, _ in c.journal if m == "POST"), len([1 for m, u, _, _ in c.journal if m == "POST"]))
        self.assertTrue(all("acces_membre_entreprise" in u or u.endswith("/societe/") for m, u, _, _ in c.journal if m == "POST"))
        print("\n[réseau EMP connecté] pages", pages, "| Gratuit", len(gratuits), "| Abonné", abonnes, "| Dossiers", len(with_dossier),
              "| avis ouverts", c.quota.ouvertures, "| requêtes", c.nb_requetes, "| Dossier ouvert :", c.a_ouvert_un_dossier())
        print("  1182792 :", a.objet, "|", [(l.numero, l.intitule) for l in a.lots][:3])
        print("  1177356 :", b.objet, "|", [(l.numero, l.intitule, l.cpv) for l in b.lots if "arrelage" in l.intitule or "ol" in l.intitule])
