"""Installation neuve (poste vierge) : ``appli.py entreprise creer`` → compte → connexion → accueil sur le profil photovoltaïque.

Hors ligne, dans un dossier temporaire ; le profil est celui RÉEL de l'application (``profils/metiers/``)."""
from __future__ import annotations

import io
import re
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from ao_app import cli
from ao_app.services.entreprises import Central

from .util_app import config_temporaire

try:
    from fastapi.testclient import TestClient
except ImportError:                                            # pragma: no cover
    TestClient = None

RACINE = Path(__file__).resolve().parents[1]


@unittest.skipIf(TestClient is None, "fastapi / httpx non installés")
class TestInstallationNeuve(unittest.TestCase):
    def setUp(self):
        self.cfg = config_temporaire()
        self.cfg.profils = RACINE / "profils" / "metiers"        # profil réel de l'application, pas les profils de test
        self._charger = cli.Config.charger
        cli.Config.charger = classmethod(lambda cls, *a, **k: self.cfg)
        self.addCleanup(setattr, cli.Config, "charger", self._charger)

    def test_parcours_complet(self):
        sortie = io.StringIO()
        with redirect_stdout(sortie):
            self.assertEqual(cli.main(["entreprise", "creer", "Mon entreprise solaire"]), 0)
        self.assertIn("profil photovoltaique-solaire", sortie.getvalue())
        central = Central(self.cfg.central)
        (e,) = central.entreprises()
        self.assertEqual((e["nom"], e["profil_code"]), ("Mon entreprise solaire", "photovoltaique-solaire"))
        central.creer_utilisateur(e["id"], "gerant@test.invalid", "motdepasse-test", "admin_site")

        from ao_app.web.app import creer_app
        with TestClient(creer_app(self.cfg)) as c:
            r = c.get("/connexion")
            csrf = re.search(r'name="csrf" value="([^"]+)"', r.text).group(1)
            r = c.post("/connexion", data={"email": "gerant@test.invalid", "mot_de_passe": "motdepasse-test", "csrf": csrf,
                                           "suivant": "/"}, follow_redirects=False)
            self.assertEqual(r.status_code, 303)
            accueil = c.get("/").text
            self.assertIn("Photovoltaïque / Panneaux solaires", accueil)
            self.assertNotIn("carrelage", accueil.lower())

    def test_profil_inconnu_refuse(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["entreprise", "creer", "Autre", "--profil", "inexistant"]), 1)
        self.assertFalse(Central(self.cfg.central).entreprises() if self.cfg.central.is_file() else [])


if __name__ == "__main__":
    unittest.main()
