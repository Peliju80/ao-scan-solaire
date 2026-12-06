"""Identité visuelle AO-SCAN (21/09/2026) — HORS LIGNE : bloc de marque (logo puis nom, lien vers l'accueil), titres, favicons et
assets statiques servis, /favicon.ico public, icône Windows. Aucune donnée métier touchée (bases temporaires)."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

try:
    from fastapi.testclient import TestClient
except ImportError:                      # pragma: no cover
    TestClient = None
try:
    from PIL import Image
except ImportError:                      # pragma: no cover
    Image = None

from ao_app.services.orchestrateur import Orchestrateur

from .util_app import compte_test, config_temporaire, descripteur_simule, jeu_standard, resultat

RACINE = Path(__file__).resolve().parents[1]
LOGO = RACINE / "src" / "ao_app" / "web" / "static" / "logo"
ASSETS = {"ao-scan-source.png": None, "ao-scan.png": None, "ao-scan-nav.png": None, "favicon-16.png": (16, 16), "favicon-32.png": (32, 32),
          "favicon-48.png": (48, 48), "apple-touch-icon-180.png": (180, 180), "icon-192.png": (192, 192), "icon-512.png": (512, 512), "favicon.ico": None}


class TestFichiers(unittest.TestCase):
    def test_variantes_presentes(self):
        for nom in ASSETS:
            self.assertTrue((LOGO / nom).is_file(), nom)
        self.assertTrue((RACINE / "assets" / "windows" / "ao-scan.ico").is_file())
        self.assertEqual((RACINE / "assets" / "windows" / "ao-scan.ico").read_bytes(), (LOGO / "favicon.ico").read_bytes())

    @unittest.skipIf(Image is None, "Pillow absent")
    def test_tailles_et_proportions(self):
        with Image.open(LOGO / "ao-scan-source.png") as source:
            self.assertEqual(source.size, (1254, 1254))
        for nom, taille in ASSETS.items():
            if taille:
                with Image.open(LOGO / nom) as im:
                    self.assertEqual((im.size, im.mode), (taille, "RGBA"), nom)
                    self.assertEqual(im.getpixel((0, 0))[3], 0, f"{nom} : coin transparent attendu")      # fond transparent
                    self.assertTrue(any(im.getpixel((x, im.height // 2))[3] > 200 for x in range(im.width)), f"{nom} : symbole absent")
        with Image.open(LOGO / "ao-scan-nav.png") as nav, Image.open(LOGO / "ao-scan.png") as general:
            self.assertEqual(nav.height, 112)
            self.assertAlmostEqual(nav.width / nav.height, general.width / general.height, delta=0.03)   # proportions conservées
        with Image.open(LOGO / "favicon.ico") as ico:
            self.assertEqual(sorted(ico.info["sizes"]), [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


@unittest.skipIf(TestClient is None, "fastapi / httpx non installés")
class TestRendu(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from ao_app.web.app import creer_app
        cls.cfg = config_temporaire()
        jeu = jeu_standard()
        cls.cfg.ordre_plateformes = ["ain"]
        compte_test(cls.cfg, "test@exemple.fr", "motdepasse-test")
        cls.app = creer_app(cls.cfg, Orchestrateur(cls.cfg, {"ain": descripteur_simule("ain", lambda p, c, s: resultat("ain", jeu["ain"]))}))

    def client(self, connecte=True):
        c = TestClient(self.app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        if connecte:
            r = c.get("/connexion")
            csrf = re.search(r'name="csrf" value="([^"]+)"', r.text).group(1)
            self.assertEqual(c.post("/connexion", data={"email": "test@exemple.fr", "mot_de_passe": "motdepasse-test", "csrf": csrf, "suivant": "/"}, follow_redirects=False).status_code, 303)
        return c

    def test_header_titres_favicons(self):
        c = self.client()
        for chemin, titre in (("/", "Recherche — AO-SCAN"), ("/ao", "Appels d'offres — AO-SCAN"), ("/campagnes", "Campagnes — AO-SCAN"),
                              ("/compte/plateformes", "Mes plateformes — AO-SCAN")):
            html = c.get(chemin).text
            self.assertIn(f"<title>{titre}</title>", html, chemin)
            marque = re.search(r'<a class="marque" href="/"[^>]*>(.*?)</a>', html, re.S).group(1)
            self.assertLess(marque.index('<img class="logo" src="/static/logo/ao-scan-nav.png"'), marque.index("AO-SCAN"))   # logo AVANT le nom
            self.assertIn('rel="icon" href="/static/logo/favicon.ico"', html)
            self.assertIn('rel="apple-touch-icon" sizes="180x180" href="/static/logo/apple-touch-icon-180.png"', html)
            self.assertNotIn("Agent appels d'offres", html)
            self.assertIn("AO-SCAN v", html)                                                     # pied de page
        self.assertIn("<title>Connexion — AO-SCAN</title>", self.client(connecte=False).get("/connexion").text)

    def test_assets_servis_et_favicon_public(self):
        c = self.client(connecte=False)                                                   # non connecté : assets et favicon publics
        for nom, ctype in (("ao-scan-nav.png", "image/png"), ("favicon-32.png", "image/png"), ("icon-512.png", "image/png"),
                           ("favicon.ico", "image/")):
            r = c.get(f"/static/logo/{nom}")
            self.assertEqual(r.status_code, 200, nom)
            self.assertTrue(r.headers["content-type"].startswith(ctype), (nom, r.headers["content-type"]))
            self.assertEqual(r.content, (LOGO / nom).read_bytes())
        r = c.get("/favicon.ico", follow_redirects=False)
        self.assertEqual(r.status_code, 200)
        self.assertIn(r.headers["content-type"], ("image/x-icon", "image/vnd.microsoft.icon"))
        self.assertEqual(r.content, (LOGO / "favicon.ico").read_bytes())


if __name__ == "__main__":
    unittest.main()
