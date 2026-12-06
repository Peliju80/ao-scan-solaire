"""Orchestrateur : campagne séquentielle avec connecteurs simulés, absence de doublons, erreurs, arrêt propre, examens,
événements nettoyés, verrou, reprise après interruption. Aucun accès réseau."""
import json
import unittest

from ao_app.persistance import ouvrir_app
from ao_app.services.connecteurs import Execution
from ao_app.services.orchestrateur import CampagneEnCours, Orchestrateur

from .util_app import LIMITE_LOIN, config_temporaire, consultation, descripteur_simule, jeu_standard, resultat

PROFIL = "carrelage-faiences-sols-chapes"


def orchestrateur_simule(cfg, jeu=None, extra=None):
    jeu = jeu or jeu_standard()
    desc = {code: descripteur_simule(code, lambda p, c, s, code=code: resultat(code, jeu[code])) for code in jeu}
    desc.update(extra or {})
    cfg.ordre_plateformes = list(desc)
    return Orchestrateur(cfg, desc)


class TestCampagne(unittest.TestCase):
    def setUp(self):
        self.cfg = config_temporaire()

    def lire(self, sql, params=()):
        cnx = ouvrir_app(self.cfg.db)
        try:
            return [dict(r) for r in cnx.execute(sql, params)]
        finally:
            cnx.close()

    def test_campagne_complete_puis_identique(self):
        orch = orchestrateur_simule(self.cfg)
        cid = orch.lancer(PROFIL, declencheur="manuel", attendre=True)
        e = orch.etat(cid)
        self.assertEqual(e["etat"], "terminee")
        self.assertEqual([p["etat"] for p in e["plateformes"]], ["termine"] * 3)
        self.assertEqual([p["code"] for p in e["plateformes"]], ["ain", "place", "emp"])       # ordre respecté
        self.assertEqual(e["bilan"]["nouveaux"], 6)
        self.assertEqual(e["bilan"]["plateformes_terminees"], 3)
        ain = next(p for p in e["plateformes"] if p["code"] == "ain")
        self.assertEqual(ain["stats"]["examines"], 3)
        self.assertEqual(ain["stats"]["retenus"], 2)
        self.assertEqual(ain["stats"]["nouveaux"], 3)
        self.assertEqual(ain["requetes"], 3)
        self.assertEqual(self.lire("SELECT count(*) n FROM scans WHERE campagne_id=?", (cid,))[0]["n"], 3)
        self.assertEqual(self.lire("SELECT count(*) n FROM examens WHERE campagne_id=?", (cid,))[0]["n"], 6)
        self.assertTrue(all(s["fichier_sortie"] for s in self.lire("SELECT fichier_sortie FROM scans")))
        # seconde campagne identique : aucune consultation recréée
        cid2 = orch.lancer(PROFIL, attendre=True)
        e2 = orch.etat(cid2)
        self.assertEqual(e2["bilan"]["nouveaux"], 0)
        self.assertEqual(e2["bilan"]["identiques"], 5)          # la 3e de l'Ain est rss_seulement (créée clôturée)
        self.assertEqual(self.lire("SELECT count(*) n FROM consultations")[0]["n"], 6)
        self.assertEqual(self.lire("SELECT count(*) n FROM versions")[0]["n"], 6)

    def test_modification_detectee_a_la_seconde_campagne(self):
        jeu = jeu_standard()
        orch = orchestrateur_simule(self.cfg, jeu)
        orch.lancer(PROFIL, attendre=True)
        jeu["ain"][0].date_limite = "2026-12-15T12:00:00+02:00"
        cid = orch.lancer(PROFIL, attendre=True)
        e = orch.etat(cid)
        self.assertEqual(e["bilan"]["modifies"], 1)
        ch = self.lire("SELECT champ FROM changements WHERE cle='ain:1:org'")
        self.assertEqual([c["champ"] for c in ch], ["date_limite"])

    def test_plateforme_en_erreur_n_arrete_pas_la_campagne(self):
        def casse(p, c, s):
            raise RuntimeError("panne simulée Bearer abcdefghijklmnopqrstuvwxyz0123456789")
        orch = orchestrateur_simule(self.cfg, extra={"casse": descripteur_simule("casse", casse)})
        cid = orch.lancer(PROFIL, plateformes=["ain", "casse", "emp"], attendre=True)
        e = orch.etat(cid)
        self.assertEqual(e["etat"], "terminee_avec_erreurs")
        self.assertEqual([p["etat"] for p in e["plateformes"]], ["termine", "erreur", "termine"])
        ev = self.lire("SELECT * FROM evenements WHERE campagne_id=? AND plateforme='casse'", (cid,))
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["type_erreur"], "RuntimeError")
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz", ev[0]["message"])          # jeton masqué
        self.assertIn("***", ev[0]["message"])

    def test_erreurs_du_connecteur_parsees(self):
        jeu = jeu_standard()
        erreurs = ["fiche ain:1:org: 500 Server Error: Internal Server Error for url: https://exemple.invalid/fiche?x=1",
                   "liste authentification: ErreurAuthentification: identifiants absents"]
        orch = orchestrateur_simule(self.cfg, extra={"ain": descripteur_simule("ain", lambda p, c, s: resultat("ain", jeu["ain"], erreurs=erreurs))})
        cid = orch.lancer(PROFIL, plateformes=["ain"], attendre=True)
        ev = {e["etape"]: e for e in self.lire("SELECT * FROM evenements WHERE campagne_id=? AND source='erreurs'", (cid,))}
        self.assertEqual(ev["fiche"]["cle"], "ain:1:org")
        self.assertEqual(ev["fiche"]["code_http"], 500)
        self.assertEqual(ev["fiche"]["url"], "https://exemple.invalid/fiche?x=1")
        self.assertEqual(ev["liste authentification"]["type_erreur"], "ErreurAuthentification")
        e = orch.etat(cid)
        self.assertEqual(e["etat"], "terminee_avec_erreurs")
        self.assertEqual(e["plateformes"][0]["stats"]["erreurs"], 2)

    def test_arret_propre(self):
        orch_ref = {}

        def lent(p, c, s):
            orch_ref["o"].demander_arret(orch_ref["o"]._campagne_id)      # arrêt demandé pendant la 1re plateforme
            return resultat("ain", jeu_standard()["ain"])

        orch = orchestrateur_simule(self.cfg, extra={"ain": descripteur_simule("ain", lent)})
        orch_ref["o"] = orch
        cid = orch.lancer(PROFIL, plateformes=["ain", "place", "emp"], attendre=True)
        e = orch.etat(cid)
        self.assertEqual(e["etat"], "arretee")
        self.assertEqual([p["etat"] for p in e["plateformes"]], ["termine", "non_lance", "non_lance"])
        self.assertTrue(e["arret_demande"])
        self.assertEqual(self.lire("SELECT count(*) n FROM scans WHERE campagne_id=?", (cid,))[0]["n"], 1)   # l'Ain a bien été enregistré
        self.assertEqual(e["bilan"]["plateformes_non_lancees"], 2)

    def test_filtre_pour_suivi_conserve_les_examens(self):
        """Cas PLACE : conserver='toutes' → examens complets, mais seules les retenues vont au suivi."""
        jeu = jeu_standard()

        def place(p, c, s):
            r = resultat("place", jeu["place"])
            return Execution(r, cles_pour_suivi={x.cle for x in r.retenues})

        orch = orchestrateur_simule(self.cfg, extra={"place": descripteur_simule("place", place)})
        cid = orch.lancer(PROFIL, plateformes=["place"], attendre=True)
        self.assertEqual(self.lire("SELECT count(*) n FROM examens WHERE campagne_id=?", (cid,))[0]["n"], 2)
        rejet = self.lire("SELECT * FROM examens WHERE cle='place:11:x7c'")[0]
        self.assertEqual(rejet["correspond"], 0)
        self.assertIn("hors zone", json.loads(rejet["raisons_rejet_json"])[0])
        self.assertEqual(self.lire("SELECT count(*) n FROM consultations WHERE plateforme='place'")[0]["n"], 1)

    def test_verrou_une_seule_campagne(self):
        import threading
        barriere = threading.Event()

        def bloquant(p, c, s):
            barriere.wait(5)
            return resultat("ain", jeu_standard()["ain"])

        orch = orchestrateur_simule(self.cfg, extra={"ain": descripteur_simule("ain", bloquant)})
        cid = orch.lancer(PROFIL, plateformes=["ain"])
        self.assertEqual(orch.campagne_en_cours(), cid)
        with self.assertRaises(CampagneEnCours):
            orch.lancer(PROFIL, plateformes=["ain"])
        barriere.set()
        orch.attendre()
        self.assertIsNone(orch.campagne_en_cours())
        with self.assertRaises(ValueError):
            orch.lancer("profil-inexistant", plateformes=["ain"])
        with self.assertRaises(ValueError):
            orch.lancer(PROFIL, plateformes=["inconnue"])

    def test_reprise_apres_interruption(self):
        cnx = ouvrir_app(self.cfg.db)
        cnx.execute("INSERT INTO campagnes(profil, declencheur, plateformes_json, etat, demarre_le, progression_json) VALUES (?,?,?,?,?,?)",
                    (PROFIL, "manuel", '["ain","emp"]', "en_cours", "2026-09-19T10:00:00+02:00", '{"ain": {"etat": "en_cours"}, "emp": {"etat": "en_attente"}}'))
        cnx.commit(); cnx.close()
        orch = orchestrateur_simule(self.cfg)
        self.assertEqual(orch.reprendre_interrompues(), [1])
        e = orch.etat(1)
        self.assertEqual(e["etat"], "interrompue")
        self.assertEqual([p["etat"] for p in e["plateformes"]], ["erreur", "non_lance"])
        cid = orch.lancer(PROFIL, attendre=True)          # une nouvelle campagne est de nouveau possible
        self.assertEqual(orch.etat(cid)["etat"], "terminee")

    def test_normalisation_candidats_emp(self):
        jeu = jeu_standard()
        def emp(p, c, s):
            r = resultat("emp", jeu["emp"])
            r.stats.pop("examinees"); r.stats.pop("retenues"); r.stats["candidats"] = 1
            return r
        orch = orchestrateur_simule(self.cfg, extra={"emp": descripteur_simule("emp", emp)})
        cid = orch.lancer(PROFIL, plateformes=["emp"], attendre=True)
        st = orch.etat(cid)["plateformes"][0]["stats"]
        self.assertEqual((st["examines"], st["retenus"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
