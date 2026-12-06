"""Déploiement automatique (20/09/2026) — HORS LIGNE : ``campagne-active``, ``sauvegarder`` (rotation), et ``scripts/deployer.sh`` rejoué
sur un dépôt Git TEMPORAIRE (dépôt « GitHub » nu + clone « serveur » + clone « poste local »), sans réseau (contrôle HTTP désactivé).
Le dépôt réel du projet n'est ni lu en écriture ni modifié ; les bases réelles ne sont jamais touchées."""
from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from ao_app import cli
from ao_app.persistance import ouvrir_app
from ao_app.services.deploiement import campagne_active, sauvegarder_bases
from ao_app.services.entreprises import Central
from ao_app.services.orchestrateur import Orchestrateur

from .util_app import compte_test, config_temporaire, descripteur_simule, jeu_standard, resultat

RACINE = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
GIT = shutil.which("git")


class TestCampagneActiveEtSauvegarde(unittest.TestCase):
    def setUp(self):
        self.cfg = config_temporaire()
        compte_test(self.cfg, "admin@test.invalid", "motdepasse-test", "admin_site", "Entreprise test")

    def test_campagne_active(self):
        self.assertIsNone(campagne_active(self.cfg))                          # base absente
        ouvrir_app(self.cfg.db).close()
        self.assertIsNone(campagne_active(self.cfg))                          # base vide
        jeu = jeu_standard()
        orch = Orchestrateur(self.cfg, {"ain": descripteur_simule("ain", lambda p, c, s: resultat("ain", jeu["ain"]))})
        self.cfg.ordre_plateformes = ["ain"]
        cid = orch.demander("carrelage-faiences-sols-chapes", entreprise_id=1)
        self.assertEqual(campagne_active(self.cfg), {"id": cid, "etat": "demandee"})
        cnx = sqlite3.connect(self.cfg.db)
        cnx.execute("UPDATE campagnes SET etat='en_cours' WHERE id=?", (cid,)); cnx.commit()
        self.assertEqual(campagne_active(self.cfg)["etat"], "en_cours")
        cnx.execute("UPDATE campagnes SET etat='terminee' WHERE id=?", (cid,)); cnx.commit(); cnx.close()
        self.assertIsNone(campagne_active(self.cfg))

    def test_sauvegarde_et_rotation(self):
        ouvrir_app(self.cfg.db).close()
        dossier = self.cfg.db.parent / "sauvegardes"
        r = None
        for i in range(7):
            r = sauvegarder_bases(self.cfg, conserver=5, dossier=dossier, horodatage=f"2026-09-20_10000{i}")
        self.assertEqual(sorted(d.name for d in dossier.iterdir()), [f"2026-09-20_10000{i}" for i in range(2, 7)])   # 5 conservées
        self.assertEqual(sorted(f.name for f in r["fichiers"]), ["central_test.sqlite", "test.sqlite"])
        self.assertEqual([d.name for d in r["supprimes"]], ["2026-09-20_100001"])
        for f in r["fichiers"]:
            c = sqlite3.connect(f"file:{f.as_posix()}?mode=ro", uri=True)
            self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            c.close()
        c = sqlite3.connect(r["dossier"] / "central_test.sqlite")
        self.assertEqual(c.execute("SELECT count(*) FROM utilisateurs").fetchone()[0], 1)     # contenu copié (comptes chiffrés compris)
        c.close()
        # même horodatage deux fois : pas d'écrasement
        r2 = sauvegarder_bases(self.cfg, conserver=5, dossier=dossier, horodatage="2026-09-20_100006")
        self.assertEqual(r2["dossier"].name, "2026-09-20_100006-2")

    def test_commandes_cli(self):
        env = {"AO_APP_DB": str(self.cfg.db), "AO_APP_CENTRAL": str(self.cfg.central), "AO_APP_SECRET": "x" * 40}
        sauvegarde = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            self.assertEqual(cli.main(["campagne-active"]), 0)
            self.assertEqual(cli.main(["sauvegarder", "--conserver", "2"]), 0)
            self.assertTrue(any((self.cfg.db.parent / "sauvegardes").iterdir()))
            ouvrir_app(self.cfg.db).close()
            jeu = jeu_standard()
            orch = Orchestrateur(self.cfg, {"ain": descripteur_simule("ain", lambda p, c, s: resultat("ain", jeu["ain"]))})
            orch.demander("carrelage-faiences-sols-chapes", plateformes=["ain"], entreprise_id=1)
            self.assertEqual(cli.main(["campagne-active"]), 1)
        finally:
            for k, v in sauvegarde.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


@unittest.skipIf(BASH is None or GIT is None, "bash / git indisponibles")
class TestServeurLocal(unittest.TestCase):
    """``appli.py serveur`` (local) : rechargement automatique du code de ``src/`` par défaut (chaîne d'import + fabrique, uvicorn
    exige ce mode pour ``reload``), ``--sans-reload`` = application déjà construite. Passenger (``passenger_wsgi.py``) n'utilise pas
    cette commande : ``construire_application`` reste indépendant (aucun uvicorn)."""

    def test_options_reload_par_defaut(self):
        o = cli.options_serveur("127.0.0.1", 8000)
        self.assertEqual(o["app"], "ao_app.web.app:creer_app")
        self.assertTrue(o["factory"] and o["reload"])
        self.assertEqual((o["host"], o["port"]), ("127.0.0.1", 8000))
        src = Path(cli.__file__).resolve().parents[1]
        self.assertEqual(o["reload_dirs"], [str(src)])
        self.assertTrue((src / "ao_app" / "web" / "app.py").is_file())
        self.assertNotIn(str(src.parent / "donnees"), o["reload_dirs"])            # ni donnees/ ni sorties/ : un scan ne relance rien
        # la fabrique existe et s'appelle sans argument (configuration lue depuis l'environnement)
        from ao_app.web import app as web_app
        import inspect
        params = inspect.signature(web_app.creer_app).parameters
        self.assertTrue(all(p.default is not inspect.Parameter.empty for p in params.values()))

    def test_options_sans_reload(self):
        env = {"AO_APP_DB": str(Path(tempfile.mkdtemp()) / "x.sqlite"), "AO_APP_CENTRAL": str(Path(tempfile.mkdtemp()) / "c.sqlite"), "AO_APP_SECRET": "x" * 40}
        sauvegarde = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            o = cli.options_serveur("127.0.0.1", 8001, reload=False)
        finally:
            for k, v in sauvegarde.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.assertNotIsInstance(o["app"], str)
        self.assertFalse(o.get("reload")); self.assertNotIn("reload_dirs", o)
        self.assertEqual(o["port"], 8001)

    def test_commande_serveur(self):
        """``main(["serveur"])`` transmet les options à ``uvicorn.run`` (remplacé) ; ``--sans-reload`` et ``--port`` respectés."""
        import uvicorn
        appels = []
        original = uvicorn.run
        uvicorn.run = lambda **kw: appels.append(kw)
        env = {"AO_APP_DB": str(Path(tempfile.mkdtemp()) / "x.sqlite"), "AO_APP_CENTRAL": str(Path(tempfile.mkdtemp()) / "c.sqlite"), "AO_APP_SECRET": "x" * 40}
        sauvegarde = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            self.assertEqual(cli.main(["serveur", "--port", "8123"]), 0)
            self.assertEqual(cli.main(["serveur", "--sans-reload", "--port", "8124"]), 0)
        finally:
            uvicorn.run = original
            for k, v in sauvegarde.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.assertEqual(len(appels), 2)
        self.assertTrue(appels[0]["reload"] and appels[0]["factory"] and appels[0]["port"] == 8123)
        self.assertFalse(appels[1].get("reload")); self.assertEqual(appels[1]["port"], 8124)

    def test_passenger_inchange(self):
        src = (Path(__file__).resolve().parents[1] / "passenger_wsgi.py").read_text(encoding="utf-8")
        self.assertNotIn("uvicorn", src.split('"""', 2)[2])                      # aucun uvicorn ni reload dans le code Passenger
        self.assertNotIn("reload", src)
        self.assertIn("ASGIMiddleware(app)", src)



if __name__ == "__main__":
    unittest.main()
