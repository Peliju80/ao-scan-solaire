"""Migrations additives : schéma du moteur intact, tables ajoutées, rattachement des scans historiques, idempotence."""
import unittest

from ao_app.persistance import VERSION_SCHEMA, migrer, ouvrir_app
from ao_app.persistance.migrations import colonnes, version
from ao_collecte.suivi import Suivi
from ao_collecte.suivi.base import ouvrir as ouvrir_moteur

from .util_app import config_temporaire, jeu_standard, resultat

TABLES_MOTEUR = {"plateformes", "scans", "consultations", "versions", "changements", "observations"}
TABLES_APP = {"campagnes", "examens", "evenements", "utilisateurs", "telechargements_dce"}


def tables(cnx):
    return {r[0] for r in cnx.execute("SELECT name FROM sqlite_master WHERE type='table'")}


class TestMigrations(unittest.TestCase):
    def setUp(self):
        self.cfg = config_temporaire()

    def test_base_neuve(self):
        cnx = ouvrir_app(self.cfg.db)
        self.assertEqual(version(cnx), VERSION_SCHEMA)
        self.assertTrue(TABLES_MOTEUR <= tables(cnx))
        self.assertTrue(TABLES_APP <= tables(cnx))
        self.assertTrue({"campagne_id", "etat", "fichier_sortie", "demarre_le", "termine_le"} <= colonnes(cnx, "scans"))
        self.assertEqual(cnx.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(migrer(cnx), [])          # idempotent
        cnx.close()

    def test_base_existante_du_moteur_conservee(self):
        # 1. base créée uniquement par le moteur (comme avant l'application), avec 2 scans CLI
        suivi = Suivi(self.cfg.db)
        jeu = jeu_standard()
        suivi.enregistrer_scan(resultat("ain", jeu["ain"]), "carrelage-faiences-sols-chapes")
        suivi.enregistrer_scan(resultat("place", jeu["place"], erreurs=["fiche place:10:x7c: 500 Server Error"]), "carrelage-faiences-sols-chapes")
        nb_cons = suivi.cnx.execute("SELECT count(*) FROM consultations").fetchone()[0]
        suivi.fermer()
        # 2. ouverture par l'application → migration additive
        cnx = ouvrir_app(self.cfg.db)
        self.assertEqual(cnx.execute("SELECT count(*) FROM consultations").fetchone()[0], nb_cons)
        campagnes = [dict(r) for r in cnx.execute("SELECT * FROM campagnes ORDER BY id")]
        self.assertEqual(len(campagnes), 2)
        self.assertEqual({c["declencheur"] for c in campagnes}, {"retro"})
        self.assertEqual([c["etat"] for c in campagnes], ["terminee", "terminee_avec_erreurs"])
        self.assertEqual(cnx.execute("SELECT count(*) FROM scans WHERE campagne_id IS NULL").fetchone()[0], 0)
        # 3. le moteur continue d'ouvrir la base sans rien casser
        cnx.close()
        m = ouvrir_moteur(self.cfg.db)
        self.assertEqual(m.execute("SELECT count(*) FROM scans").fetchone()[0], 2)
        m.close()

    def test_scan_cli_posterieur_rattache(self):
        """Un scan lancé par scripts/collecter.py après la migration est rattaché au démarrage suivant."""
        from ao_app.persistance import rattacher_scans_orphelins
        ouvrir_app(self.cfg.db).close()
        suivi = Suivi(self.cfg.db)
        suivi.enregistrer_scan(resultat("ain", jeu_standard()["ain"]), "carrelage-faiences-sols-chapes")
        suivi.fermer()
        cnx = ouvrir_app(self.cfg.db)
        self.assertEqual(cnx.execute("SELECT count(*) FROM scans WHERE campagne_id IS NULL").fetchone()[0], 1)
        self.assertEqual(rattacher_scans_orphelins(cnx), 1)
        cnx.commit()
        self.assertEqual(cnx.execute("SELECT declencheur FROM campagnes").fetchone()[0], "retro")
        self.assertEqual(rattacher_scans_orphelins(cnx), 0)
        cnx.close()


if __name__ == "__main__":
    unittest.main()
