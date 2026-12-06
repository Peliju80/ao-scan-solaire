"""Améliorations du 20/09/2026 : statut manuel N/A, suppression des clôturés (intégrité + mémoire d'exclusion), colonne
« doublon possible », filtres automatiques (paramètres conservés), relation rectificatif → AO d'origine. Hors ligne."""
import json
import re
import unittest

try:
    from fastapi.testclient import TestClient
except ImportError:
    TestClient = None

from ao_app.persistance import VERSION_SCHEMA, ouvrir_app
from ao_app.persistance.migrations import version
from ao_app.services.catalogue import Catalogue, Filtres, SuppressionRefusee
from ao_app.services.orchestrateur import Orchestrateur
from ao_app.services.rapprochement import IndexDoublons, lier_rectificatifs, origine_de, rectificatifs_de
from ao_collecte.suivi import Suivi

from .util_app import LIMITE_LOIN, LIMITE_PASSEE, compte_test, config_temporaire, consultation, descripteur_simule, jeu_standard, resultat

PROFIL = "carrelage-faiences-sols-chapes"


def lire(cfg, sql, params=()):
    cnx = ouvrir_app(cfg.db)
    try:
        return [dict(r) for r in cnx.execute(sql, params)]
    finally:
        cnx.close()


def orchestrateur(cfg, jeu):
    desc = {code: descripteur_simule(code, lambda p, c, s, code=code: resultat(code, jeu[code])) for code in jeu}
    cfg.ordre_plateformes = list(desc)
    return Orchestrateur(cfg, desc)


class TestNA(unittest.TestCase):
    def setUp(self):
        self.cfg = config_temporaire()
        self.jeu = jeu_standard()
        self.orch = orchestrateur(self.cfg, self.jeu)
        self.orch.lancer(PROFIL, attendre=True)
        self.cat = Catalogue(self.cfg)

    def test_schema_v2(self):
        cnx = ouvrir_app(self.cfg.db)
        self.assertEqual(version(cnx), VERSION_SCHEMA)
        tables = {r[0] for r in cnx.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"avis_utilisateur", "suppressions", "liens_rectificatifs"} <= tables)
        cnx.close()

    def test_mise_et_retrait(self):
        self.assertTrue(self.cat.definir_na("ain:1:org", utilisateur_id=1))
        self.assertFalse(self.cat.definir_na("inconnue:0:x"))
        f = self.cat.fiche("ain:1:org")
        self.assertTrue(f["na"])
        self.assertEqual(f["statut"], "NOUVEAU")                     # statut technique intact
        self.assertTrue(self.cat.definir_na("ain:1:org"))            # idempotent
        self.assertTrue(self.cat.retirer_na("ain:1:org"))
        self.assertFalse(self.cat.retirer_na("ain:1:org"))
        self.assertFalse(self.cat.fiche("ain:1:org")["na"])

    def test_vues(self):
        self.cat.definir_na("ain:1:org")
        actifs = {e["cle"] for e in self.cat.lister(Filtres(etat="actifs"))["resultats"]}
        self.assertNotIn("ain:1:org", actifs)
        self.assertNotIn("ain:1:org", {e["cle"] for e in self.cat.lister(Filtres(etat="nouveaux"))["resultats"]})
        vue_na = self.cat.lister(Filtres(etat="na"))
        self.assertEqual([e["cle"] for e in vue_na["resultats"]], ["ain:1:org"])
        self.assertTrue(vue_na["resultats"][0]["na"])
        self.assertEqual(vue_na["compteurs"]["na"], 1)
        tous = {e["cle"]: e for e in self.cat.lister(Filtres(etat="tous"))["resultats"]}
        self.assertTrue(tous["ain:1:org"]["na"])
        self.assertEqual(self.cat.compteurs_accueil()["nouveaux"], self.cat.lister(Filtres(etat="nouveaux"))["compteurs"]["nouveaux"])
        # N/A puis clôture : reste visible dans Clôturés avec son badge
        self.cat.definir_na("ain:3:org")                              # ain:3 = clôturée (rss seul, date passée)
        clotures = {e["cle"]: e for e in self.cat.lister(Filtres(etat="clotures"))["resultats"]}
        self.assertIn("ain:3:org", clotures)
        self.assertTrue(clotures["ain:3:org"]["na"])

    def test_na_persistant_apres_scan(self):
        self.cat.definir_na("ain:1:org")
        self.jeu["ain"][0].date_limite = "2026-12-20T12:00:00+02:00"    # modification → MODIFIE au scan suivant
        cid = self.orch.lancer(PROFIL, attendre=True)
        self.assertEqual(self.orch.etat(cid)["bilan"]["modifies"], 1)
        f = self.cat.fiche("ain:1:org")
        self.assertTrue(f["na"])
        self.assertEqual(f["statut"], "MODIFIE")                     # le suivi continue en arrière-plan
        self.assertNotIn("ain:1:org", {e["cle"] for e in self.cat.lister(Filtres(etat="modifies"))["resultats"]})


class TestSuppression(unittest.TestCase):
    def setUp(self):
        self.cfg = config_temporaire()
        self.jeu = jeu_standard()
        # une seconde consultation clôturée sur place pour la suppression multiple
        self.jeu["place"].append(consultation("place", 12, "Ancien marché carrelage", lots=["Carrelage"], date_limite=LIMITE_PASSEE, statut="rss_seulement", org="x7c"))
        self.orch = orchestrateur(self.cfg, self.jeu)
        self.orch.lancer(PROFIL, attendre=True)
        self.cat = Catalogue(self.cfg)

    def test_refus_hors_clotures(self):
        with self.assertRaises(SuppressionRefusee):
            self.cat.supprimer(["ain:1:org"])                          # NOUVEAU, actif
        prep = self.cat.preparer_suppression(["ain:1:org", "ain:3:org", "inconnue:0:x"])
        self.assertEqual([e["cle"] for e in prep["acceptees"]], ["ain:3:org"])
        self.assertEqual({r["cle"] for r in prep["refusees"]}, {"ain:1:org", "inconnue:0:x"})
        self.assertEqual(lire(self.cfg, "SELECT count(*) n FROM consultations")[0]["n"], 7)   # rien supprimé

    def test_suppression_multiple_et_integrite(self):
        self.cat.definir_na("ain:3:org")
        nb_ev = lire(self.cfg, "SELECT count(*) n FROM evenements")[0]["n"]
        res = self.cat.supprimer(["ain:3:org", "place:12:x7c"], utilisateur_id=1)
        self.assertEqual(res["nombre"], 2)
        for table, col in (("consultations", "cle"), ("versions", "cle"), ("observations", "cle"), ("changements", "cle"), ("examens", "cle"),
                           ("avis_utilisateur", "cle"), ("telechargements_dce", "cle"), ("liens_rectificatifs", "cle_origine")):
            self.assertEqual(lire(self.cfg, f"SELECT count(*) n FROM {table} WHERE {col} IN ('ain:3:org','place:12:x7c')")[0]["n"], 0, table)
        self.assertEqual(lire(self.cfg, "SELECT count(*) n FROM evenements")[0]["n"], nb_ev)      # journaux de campagne conservés
        self.assertEqual(lire(self.cfg, "SELECT count(*) n FROM consultations")[0]["n"], 5)
        self.assertEqual(lire(self.cfg, "SELECT count(*) n FROM versions v LEFT JOIN consultations c ON c.cle=v.cle WHERE c.cle IS NULL")[0]["n"], 0)
        self.assertEqual(lire(self.cfg, "SELECT count(*) n FROM examens e LEFT JOIN consultations c ON c.cle=e.cle WHERE c.cle IS NULL")[0]["n"], 0)
        supp = {s["cle"]: s for s in lire(self.cfg, "SELECT * FROM suppressions")}
        self.assertEqual(set(supp), {"ain:3:org", "place:12:x7c"})
        self.assertEqual(supp["ain:3:org"]["utilisateur_id"], 1)
        self.assertIsNone(self.cat.fiche("ain:3:org"))
        ctrl = self.cat.controler(reference="ain:3:org")
        self.assertEqual(ctrl["trouvees"], [])
        self.assertEqual([s["cle"] for s in ctrl["supprimees"]], ["ain:3:org"])

    def test_memoire_d_exclusion_au_scan_suivant(self):
        self.cat.supprimer(["ain:3:org"])
        cid = self.orch.lancer(PROFIL, attendre=True)                 # la plateforme renvoie toujours ain:3
        self.assertEqual(lire(self.cfg, "SELECT count(*) n FROM consultations WHERE cle='ain:3:org'")[0]["n"], 0)
        e = self.orch.etat(cid)
        ain = next(p for p in e["plateformes"] if p["code"] == "ain")
        self.assertEqual(ain["exclues"], 1)
        self.assertEqual(ain["stats"]["nouveaux"], 0)
        self.assertEqual(lire(self.cfg, "SELECT count(*) n FROM examens WHERE cle='ain:3:org' AND scan_id IN (SELECT id FROM scans WHERE campagne_id=?)", (cid,))[0]["n"], 1)
        ev = lire(self.cfg, "SELECT * FROM evenements WHERE campagne_id=? AND etape='exclusion'", (cid,))
        self.assertEqual(len(ev), 1)
        self.assertIn("ain:3:org", ev[0]["message"])
        # un vrai nouvel AO (autre clé) est collecté normalement
        self.jeu["ain"].append(consultation("ain", 4, "Nouveau marché carrelage", lots=["Carrelage"]))
        cid2 = self.orch.lancer(PROFIL, attendre=True)
        self.assertEqual(next(p for p in self.orch.etat(cid2)["plateformes"] if p["code"] == "ain")["stats"]["nouveaux"], 1)


class TestDoublons(unittest.TestCase):
    def test_index_et_colonne(self):
        cfg = config_temporaire()
        jeu = {
            "ain": [consultation("ain", 1, "Construction du groupe scolaire des Tilleuls — carrelage", lots=["Carrelage"], date_limite=LIMITE_LOIN)],
            "place": [consultation("place", 2, "Construction du groupe scolaire des Tilleuls — carrelage", lots=["Carrelage"], date_limite=LIMITE_LOIN, org="x7c"),
                      consultation("place", 3, "Autre marché", lots=["Faïence"], org="x7c")],
            "aws": [consultation("aws", 4, "Titre différent", lots=["Chape"], org="")],
            "emp": [consultation("emp", 5, "Construction du groupe scolaire des Tilleuls — carrelage", lots=["Chapes"], date_limite=LIMITE_LOIN, org="")],
        }
        jeu["aws"][0].reference = "REF-2026-777"
        jeu["place"][1].reference = "REF-2026-777"
        orch = orchestrateur(cfg, jeu)
        orch.lancer(PROFIL, attendre=True)
        cat = Catalogue(cfg)
        lignes = {e["cle"]: e for e in cat.lister(Filtres(etat="tous"))["resultats"]}
        self.assertEqual(lignes["ain:1:org"]["doublons_plateformes"], ["PLACE", "e-marchespublics"])      # plusieurs plateformes, triées
        self.assertEqual({d["cle"] for d in lignes["ain:1:org"]["doublons"]}, {"place:2:x7c", "emp:5:"})
        self.assertEqual(lignes["place:3:x7c"]["doublons_plateformes"], ["AWS Solutions"])            # même référence
        self.assertEqual(lignes["place:3:x7c"]["doublons"][0]["motif"], "même référence")
        self.assertEqual(lignes["aws:4:"]["doublons_plateformes"], ["PLACE"])
        self.assertEqual(lignes["place:2:x7c"]["doublons_plateformes"], ["Ain", "e-marchespublics"])
        f = cat.fiche("ain:1:org")
        self.assertEqual(f["doublons_plateformes"], ["PLACE", "e-marchespublics"])                     # même moteur dans la fiche
        # titres courts / références courtes : jamais rapprochés
        self.assertEqual(IndexDoublons([{"cle": "a:1:x", "plateforme": "a", "reference": "AB", "intitule": "Court", "date_limite": None},
                                        {"cle": "b:1:x", "plateforme": "b", "reference": "AB", "intitule": "Court", "date_limite": None}])
                         .doublons({"cle": "a:1:x", "plateforme": "a", "reference": "AB", "intitule": "Court", "date_limite": None}), [])


class TestRectificatifs(unittest.TestCase):
    def setUp(self):
        self.cfg = config_temporaire()
        self.cat = Catalogue(self.cfg)

    def _inserer(self, cons):
        suivi = Suivi(self.cfg.db)
        suivi.declarer_plateforme({"code": "emp", "nom": "EMP", "base_url": "https://exemple.invalid"})
        suivi.enregistrer_scan(resultat("emp", cons), PROFIL)
        suivi.fermer()

    def test_lien_fiable_par_numero_d_avis(self):
        origine = consultation("emp", "26-48166", "Agrandissement de la déchetterie — carrelage", lots=["Carrelage"], org="")
        origine.avis = [{"numero": "26-71380", "type": "Rectificatif", "rectificatif": True, "url": "https://exemple.invalid/26-71380"}]
        rect = consultation("emp", "26-71380", "Avis rectificatif — agrandissement de la déchetterie", lots=["Carrelage"], org="")
        autre = consultation("emp", "26-99999", "Avis rectificatif — sans origine connue", lots=["Carrelage"], org="")
        self._inserer([origine, rect, autre])
        cnx = ouvrir_app(self.cfg.db)
        self.assertEqual(lier_rectificatifs(cnx), 1)
        self.assertEqual(lier_rectificatifs(cnx), 0)                   # idempotent
        o = origine_de(cnx, "emp:26-71380:")
        self.assertEqual((o["cle"], o["numero_avis"], o["source"]), ("emp:26-48166:", "26-71380", "avis_numero"))
        self.assertEqual([r["cle"] for r in rectificatifs_de(cnx, "emp:26-48166:")], ["emp:26-71380:"])
        self.assertIsNone(origine_de(cnx, "emp:26-99999:"))          # titre seul : jamais associé
        cnx.close()
        f = self.cat.fiche("emp:26-71380:")
        self.assertEqual(f["origine"]["intitule"], "Agrandissement de la déchetterie — carrelage")
        self.assertEqual(f["origine"]["plateforme_libelle"], "e-marchespublics")
        fo = self.cat.fiche("emp:26-48166:")
        self.assertTrue(fo["rectificatif"])
        self.assertEqual([r["cle"] for r in fo["rectificatifs_lies"]], ["emp:26-71380:"])
        fa = self.cat.fiche("emp:26-99999:")
        self.assertIsNone(fa["origine"])
        self.assertTrue(fa["titre_rectificatif"])
        self.assertFalse(fa["rectificatif"])

    def test_origine_portant_son_rectificatif_sans_record_distinct(self):
        """Cas réel actuel (Achatpublic / AWS / EMP) : le rectificatif est rattaché à l'origine, aucune consultation distincte."""
        origine = consultation("emp", "26-1", "Rénovation des sanitaires — carrelage", lots=["Carrelage"], org="")
        origine.avis = [{"numero": "26-2", "type": "Rectificatif", "rectificatif": True}]
        self._inserer([origine])
        cnx = ouvrir_app(self.cfg.db)
        self.assertEqual(lier_rectificatifs(cnx), 0)
        cnx.close()
        f = self.cat.fiche("emp:26-1:")
        self.assertTrue(f["rectificatif"])
        self.assertIsNone(f["origine"])
        self.assertEqual(f["rectificatifs_lies"], [])

    def test_liens_supprimes_avec_l_ao(self):
        origine = consultation("emp", "26-10", "Marché ancien — carrelage", lots=["Carrelage"], date_limite=LIMITE_PASSEE, statut="rss_seulement", org="")
        origine.avis = [{"numero": "26-11", "type": "Rectificatif", "rectificatif": True}]
        rect = consultation("emp", "26-11", "Rectificatif du marché ancien", lots=["Carrelage"], date_limite=LIMITE_PASSEE, statut="rss_seulement", org="")
        self._inserer([origine, rect])
        cnx = ouvrir_app(self.cfg.db); lier_rectificatifs(cnx); cnx.close()
        self.cat.supprimer(["emp:26-10:"])
        self.assertEqual(lire(self.cfg, "SELECT count(*) n FROM liens_rectificatifs")[0]["n"], 0)
        self.assertIsNone(self.cat.fiche("emp:26-11:")["origine"])


@unittest.skipIf(TestClient is None, "fastapi / httpx non installés")
class TestWebAmeliorations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from ao_app.web.app import creer_app
        cls.cfg = config_temporaire()
        cls.jeu = jeu_standard()
        cls.jeu["place"].append(consultation("place", 12, "Ancien marché carrelage", lots=["Carrelage"], date_limite=LIMITE_PASSEE, statut="rss_seulement", org="x7c"))
        cls.orch = orchestrateur(cls.cfg, cls.jeu)
        cls.orch.lancer(PROFIL, attendre=True)
        compte_test(cls.cfg)
        cls.app = creer_app(cls.cfg, cls.orch)

    def client(self):
        c = TestClient(self.app); c.__enter__(); self.addCleanup(c.__exit__, None, None, None)
        r = c.get("/connexion")
        c.post("/connexion", data={"email": "test@exemple.fr", "mot_de_passe": "motdepasse-test", "csrf": self.csrf(r.text), "suivant": "/"}, follow_redirects=False)
        return c

    @staticmethod
    def csrf(html):
        return re.search(r'name="csrf" value="([^"]+)"', html).group(1)

    def test_tableau_simplifie_filtres_et_na(self):
        c = self.client()
        r = c.get("/ao?etat=actifs&plateforme=ain&tri=acheteur&masquer_non_confirmes=1")
        html = r.text
        self.assertNotIn("<th>Détection</th>", html)
        self.assertNotIn("<th>Niveau</th>", html)
        self.assertIn("<th>Doublon possible</th>", html)
        self.assertIn('id="filtres" data-auto="1"', html)
        self.assertIn('<option value="ain" selected>', html)                   # paramètres conservés (URL)
        self.assertIn('<option value="acheteur" selected>', html)
        self.assertIn('name="masquer_non_confirmes" value="1" checked', html)
        self.assertIn("<noscript>", html)
        self.assertNotIn('>Filtrer</button>\n  <a', html.replace("<noscript>", ""))   # bouton hors noscript absent
        self.assertIn("réinitialiser", html)
        self.assertIn('href="/ao?etat=na', html)                              # onglet N/A
        self.assertIn('formaction="/ao/ain:1:org/decision/na"', html)
        # mise en N/A depuis le tableau, retour sur la même vue
        r = c.post("/ao/ain:1:org/na", data={"csrf": self.csrf(html), "retour": "/ao?etat=actifs&plateforme=ain"}, follow_redirects=False)
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/ao?etat=actifs&plateforme=ain"))
        self.assertNotIn("ain:1:org", c.get("/ao?etat=actifs").text)
        r = c.get("/ao?etat=na")
        self.assertIn("ain:1:org", r.text)
        self.assertIn('class="badge decision na">N/A', r.text)
        self.assertIn('formaction="/ao/ain:1:org/decision/na/retirer"', r.text)
        r = c.get("/ao/ain:1:org")
        self.assertIn("N/A — pas intéressé", r.text)
        self.assertIn("Retirer le statut N/A", r.text)
        # mention discrète « À confirmer » pour un AO retenu par le serveur seul (niveau non confirmé), sans colonne Niveau
        cnx = ouvrir_app(self.cfg.db)
        cnx.execute("UPDATE consultations SET profil_detail_json=? WHERE cle='emp:100:org'",
                    (json.dumps({"correspond": True, "criteres": ["recherche_serveur"], "niveau": "non_confirme"}),))
        cnx.commit(); cnx.close()
        html_tous = c.get("/ao?etat=tous").text
        # 22/09/2026 : un AO conservé par la recherche serveur SEULE porte désormais « À vérifier — recherche plateforme »
        # (au lieu du « À confirmer » générique) ; sa qualification, son niveau et sa décision sont inchangés.
        self.assertIn('class="signal-ligne serveur"', html_tous)
        self.assertIn("À vérifier — recherche plateforme", html_tous)
        self.assertEqual(html_tous.count('class="signal-ligne serveur"'), 1)      # un seul AO « serveur seul » dans ce jeu
        self.assertEqual(html_tous.count('class="petit a-confirmer"'), 0)         # plus de mention vague pour ce cas
        c.post("/ao/ain:1:org/na/retirer", data={"csrf": self.csrf(r.text)}, follow_redirects=False)
        self.assertIn("ain:1:org", c.get("/ao?etat=actifs").text)

    def test_suppression_en_deux_temps(self):
        c = self.client()
        r = c.get("/ao?etat=clotures")
        self.assertIn('name="cles" value="ain:3:org"', r.text)
        self.assertIn("Supprimer la sélection", r.text)
        self.assertNotIn('name="cles"', c.get("/ao?etat=actifs").text)         # cases uniquement dans Clôturés
        csrf = self.csrf(r.text)
        # 1) refus depuis une vue non clôturée (clé active)
        r1 = c.post("/ao/supprimer", data={"csrf": csrf, "cles": ["ain:1:org"], "retour": "/ao?etat=actifs"})
        self.assertIn("ne peuvent pas être supprimés", r1.text)
        self.assertNotIn("Supprimer définitivement", r1.text)
        self.assertEqual(lire(self.cfg, "SELECT count(*) n FROM consultations WHERE cle='ain:1:org'")[0]["n"], 1)
        # 2) confirmation explicite avec le nombre
        r2 = c.post("/ao/supprimer", data={"csrf": csrf, "cles": ["ain:3:org", "place:12:x7c"], "retour": "/ao?etat=clotures"})
        self.assertIn("<b>2 appel(s) d'offres</b>", r2.text)
        self.assertIn("Supprimer définitivement 2 appel(s) d'offres", r2.text)
        self.assertEqual(lire(self.cfg, "SELECT count(*) n FROM consultations")[0]["n"], 7)      # rien avant confirmation
        r3 = c.post("/ao/supprimer", data={"csrf": csrf, "cles": ["ain:3:org", "place:12:x7c"], "confirmer": "1", "retour": "/ao?etat=clotures"}, follow_redirects=True)
        self.assertIn("supprimé(s). Ils ne seront plus réenregistrés", r3.text)
        self.assertEqual(lire(self.cfg, "SELECT count(*) n FROM consultations")[0]["n"], 5)
        self.assertIn("Supprimé manuellement", c.get("/controle?reference=ain:3:org").text)
        self.assertEqual(c.post("/ao/supprimer", data={"csrf": "faux", "cles": ["ain:2:org"]}, follow_redirects=False).status_code, 303)

    def test_fiche_explique_la_qualification_par_lot_v3(self):
        """« Pourquoi cet AO est retenu » (profil v3, 21/09/2026) : décision, statut par lot, verdict v3 d'un AO retenu avant la règle."""
        c = self.client()
        html = c.get("/ao/ain:1:org").text                                   # jeu standard : lots « Gros œuvre » (bloqué) + « Carrelage faïence »
        self.assertIn("<dt>Décision</dt>", html)
        self.assertIn("Retenu : lot 2 — Carrelage faïence (carrelage, faïences)", html)
        self.assertIn("qualification par lot v3 · lots · analyse complète", html)
        self.assertIn("<th>Qualification</th>", html)
        self.assertIn('<span class="badge ok">répondable</span> carrelage, faïences', html)
        self.assertIn('<span class="badge ok">répondable</span> CPV 45431000', html)     # Gros œuvre : CPV fort 45431000 du jeu (gros œuvre non bloquant)
        self.assertNotIn("<dt>Règle v3</dt>", html)
        # AO retenu AVANT la règle (détail v2 conservé + verdict v3 à part), tel que le suivi l'enregistre
        cnx = ouvrir_app(self.cfg.db)
        cnx.execute("UPDATE consultations SET profil_detail_json=? WHERE cle='emp:100:org'",
                    (json.dumps({"correspond": True, "criteres": ["mots_cles"], "mots_trouves": ["sols"], "sols_seulement": True,
                                 "lots_correspondants": ["Faïence"], "regle_lots_ignoree": "AO retenu avant la qualification par lot (v3) : classement conservé",
                                 "qualification_v3": {"regle": "lots-v3", "correspond": False, "rejet_metier": "signal_conditionnel_seul",
                                                      "decision": "Non retenu : seul signal métier = sols (lot 1 — Sols souples)",
                                                      "raisons_rejet": ["seul signal métier = sols"], "evalue_le": "2026-09-22T08:00:00+02:00"}}),))
        cnx.commit(); cnx.close()
        html = c.get("/ao/emp:100:org").text
        self.assertIn("<dt>Règle v3</dt>", html)
        self.assertIn('<span class="badge attention">non retenu</span> Non retenu : seul signal métier = sols (lot 1 — Sols souples)', html)
        self.assertIn("classement d'origine conservé", html)
        self.assertNotIn("<dt>Décision</dt>", html)                           # pas de règle v3 dans le détail principal (v2 conservé)
        self.assertIn("retenu uniquement par le mot « sols »", html)          # marqueur v2 inchangé
        self.assertIn("Faïence", html)


@unittest.skipIf(TestClient is None, "fastapi non installé")
class TestLiensDoublonsFiche(unittest.TestCase):
    """Fiche AO, bloc « Doublons probables sur d'autres plateformes » : chaque doublon reste un lien vers sa fiche, ouvert dans un
    nouvel onglet (target="_blank" + rel="noopener noreferrer") — la fiche courante reste ouverte. Détection inchangée."""

    @classmethod
    def setUpClass(cls):
        from ao_app.web.app import creer_app
        cls.cfg = config_temporaire()
        jeu = jeu_standard()
        jeu["aws"] = [consultation("aws", 4, "Rénovation gymnase", lots=["Carrelage"], cpv=["45431000"])]   # même intitulé + même date que place:10
        cls.orch = orchestrateur(cls.cfg, jeu)
        cls.orch.lancer(PROFIL, attendre=True)
        compte_test(cls.cfg)
        cls.app = creer_app(cls.cfg, cls.orch)

    def test_lien_doublon_nouvel_onglet(self):
        c = TestClient(self.app); c.__enter__(); self.addCleanup(c.__exit__, None, None, None)
        r = c.get("/connexion")
        c.post("/connexion", data={"email": "test@exemple.fr", "mot_de_passe": "motdepasse-test", "csrf": TestWebAmeliorations.csrf(r.text), "suivant": "/"}, follow_redirects=False)
        html = c.get("/ao/place:10:x7c").text
        self.assertIn("Doublons probables sur d'autres plateformes", html)
        bloc = html.split("Doublons probables sur d'autres plateformes", 1)[1].split("</section>", 1)[0]
        liens = re.findall(r"<a ([^>]*)>", bloc)
        self.assertEqual(len(liens), 1, bloc)
        attrs = liens[0]
        self.assertIn('href="/ao/aws:4:org"', attrs)                                   # toujours la bonne fiche
        self.assertIn('target="_blank"', attrs)
        self.assertIn('rel="noopener noreferrer"', attrs)
        self.assertIn("AWS Solutions", bloc); self.assertIn("même intitulé et même date limite", bloc)
        self.assertEqual(c.get("/ao/aws:4:org").status_code, 200)                        # la cible existe
        # symétrique : la fiche AWS pointe vers PLACE, même règle ; les autres liens de la fiche ne sont pas concernés
        html2 = c.get("/ao/aws:4:org").text
        bloc2 = html2.split("Doublons probables sur d'autres plateformes", 1)[1].split("</section>", 1)[0]
        self.assertIn('href="/ao/place:10:x7c" target="_blank" rel="noopener noreferrer"', bloc2)
        self.assertIn('<p><a href="/ao">', html2)                                       # lien retour : sans target


if __name__ == "__main__":
    unittest.main()
