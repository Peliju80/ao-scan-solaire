"""Catalogue : filtres du tableau, fiche + historique, contrôle « AO manquant », clés depuis URL, rapport de campagne."""
import unittest

from ao_app.services.catalogue import Catalogue, Filtres, cle_depuis_url
from ao_app.services.diagnostic import Diagnostic
from ao_app.services.orchestrateur import Orchestrateur

from .util_app import (JOURS_LOIN, LIMITE_PASSEE, config_temporaire, consultation, descripteur_simule, jeu_standard, limite_dans,
                       resultat)

PROFIL = "carrelage-faiences-sols-chapes"
JOURS_REPORT = 90                   # date reportée de ain:1 ; seuil du filtre « jours restants » = 80, entre JOURS_LOIN (60) et 90
assert JOURS_LOIN < 80 < JOURS_REPORT, "le filtre jours_min=80 doit séparer la date reportée des échéances par défaut"


class TestCatalogue(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = config_temporaire()
        cls.jeu = jeu_standard()
        desc = {code: descripteur_simule(code, lambda p, c, s, code=code: resultat(code, cls.jeu[code])) for code in cls.jeu}
        cls.cfg.ordre_plateformes = list(desc)
        cls.orch = Orchestrateur(cls.cfg, desc)
        cls.c1 = cls.orch.lancer(PROFIL, attendre=True)
        # 2e campagne : report de date sur ain:1, disparition de place:10, nouvelle consultation emp:101
        cls.jeu["ain"][0].date_limite = limite_dans(JOURS_REPORT)
        cls.jeu["place"].pop(0)
        cls.jeu["emp"].append(consultation("emp", 101, "Crèche — carrelage", lots=["Carrelage"]))
        cls.c2 = cls.orch.lancer(PROFIL, attendre=True)
        cls.cat = Catalogue(cls.cfg)

    def test_filtres_etat(self):
        r = self.cat.lister(Filtres(etat="actifs"))
        cles = {e["cle"] for e in r["resultats"]}
        self.assertEqual(cles, {"ain:1:org", "emp:100:org", "emp:101:org"})
        self.assertEqual({e["cle"]: e["statut"] for e in r["resultats"]}, {"ain:1:org": "MODIFIE", "emp:100:org": "EN_COURS", "emp:101:org": "NOUVEAU"})
        self.assertEqual([e["cle"] for e in self.cat.lister(Filtres(etat="nouveaux"))["resultats"]], ["emp:101:org"])
        self.assertEqual([e["cle"] for e in self.cat.lister(Filtres(etat="modifies"))["resultats"]], ["ain:1:org"])
        self.assertEqual([e["cle"] for e in self.cat.lister(Filtres(etat="clotures"))["resultats"]], ["ain:3:org"])   # rss seul + date passée
        tous = self.cat.lister(Filtres(etat="tous"))
        self.assertEqual({e["cle"]: e["statut"] for e in tous["resultats"]}["place:10:x7c"], "DISPARU")
        self.assertEqual(r["compteurs"]["actifs"], 3)
        self.assertEqual(r["compteurs"]["tous"], 5)            # retenues seulement (ain:2 rejetée, place:11 hors zone)

    def test_filtres_secondaires(self):
        self.assertEqual([e["cle"] for e in self.cat.lister(Filtres(etat="tous", plateforme="emp"))["resultats"]], ["emp:100:org", "emp:101:org"])
        self.assertEqual(len(self.cat.lister(Filtres(etat="tous", departement="01"))["resultats"]), 5)
        self.assertEqual([e["cle"] for e in self.cat.lister(Filtres(etat="tous", texte="crèche"))["resultats"]], ["emp:101:org"])
        self.assertEqual([e["cle"] for e in self.cat.lister(Filtres(etat="tous", texte="gymnase"))["resultats"]], ["place:10:x7c"])
        self.assertEqual(len(self.cat.lister(Filtres(etat="actifs", jours_min=80))["resultats"]), 1)          # seule la date reportée (90 j > 80 > 60)
        non_retenus = self.cat.lister(Filtres(etat="tous", inclure_non_retenus=True))["resultats"]
        self.assertIn("ain:2:org", {e["cle"] for e in non_retenus})
        self.assertEqual(next(e for e in non_retenus if e["cle"] == "ain:2:org")["niveau"], "hors_profil")
        self.assertEqual(self.cat.lister(Filtres(etat="tous", masquer_non_confirmes=True))["compteurs"]["tous"], 5)

    def test_fiche_et_historique(self):
        f = self.cat.fiche("ain:1:org")
        self.assertEqual(f["statut"], "MODIFIE")
        self.assertEqual(f["version"], 2)
        self.assertEqual(len(f["versions"]), 2)
        self.assertEqual([c["champ"] for c in f["changements"]], ["date_limite"])
        self.assertTrue(f["changements"][0]["rectificatif_possible"])
        self.assertEqual([o["statut"] for o in f["observations"]], ["NOUVEAU", "MODIFIE"])
        self.assertEqual([o["campagne_id"] for o in f["observations"]], [self.c1, self.c2])
        self.assertEqual(len(f["examens"]), 2)
        self.assertIn("Carrelage faïence", [l["intitule"] for l in f["lots_pertinents"]])   # (le CPV 45431000 du jeu retient aussi le lot 1)
        self.assertEqual(f["dce_etat"], "non_telecharge")
        self.assertIsNone(self.cat.fiche("inconnue:0:x"))
        d = self.cat.fiche("place:10:x7c")
        self.assertEqual(d["statut"], "DISPARU")
        self.assertEqual(d["observations"][-1]["statut"], "DISPARU")

    def test_controle_ao(self):
        r = self.cat.controler(reference="ain:1:org")
        self.assertEqual([e["cle"] for e in r["trouvees"]], ["ain:1:org"])
        r = self.cat.controler(texte="gymnase", plateforme="place")
        self.assertEqual([e["cle"] for e in r["trouvees"]], ["place:10:x7c"])
        r = self.cat.controler(url="https://exemple.invalid/emp/101")
        self.assertEqual([e["cle"] for e in r["trouvees"]], ["emp:101:org"])
        # examinée par un connecteur mais rejetée (hors profil) : trouvée dans consultations avec la raison
        r = self.cat.controler(texte="voirie")
        self.assertEqual(r["trouvees"][0]["retenu"], False)
        self.assertIn("aucun mot-clé", r["trouvees"][0]["profil"]["raisons_rejet"][0])
        # jamais vue
        r = self.cat.controler(reference="ZZZ-INCONNUE")
        self.assertEqual(r["trouvees"], [])
        self.assertEqual(r["examens"], [])
        self.assertTrue(r["scans_recents"])

    def test_examens_place_rejetee_sans_consultation(self):
        """Cas PLACE simulé : consultation vue puis rejetée, absente de ``consultations`` mais présente dans ``examens``."""
        cfg = config_temporaire()
        from ao_app.services.connecteurs import Execution

        def place(p, c, s):
            r = resultat("place", [consultation("place", 11, "Marché hors zone", lots=["Carrelage"], lieux=["75"], org="x7c")])
            return Execution(r, cles_pour_suivi=set())
        orch = Orchestrateur(cfg, {"place": descripteur_simule("place", place)})
        orch.lancer(PROFIL, plateformes=["place"], attendre=True)
        r = Catalogue(cfg).controler(reference="place:11:x7c")
        self.assertEqual(r["trouvees"], [])
        self.assertEqual(len(r["examens"]), 1)
        self.assertEqual(r["examens"][0]["correspond"], 0)
        self.assertIn("hors zone", r["examens"][0]["raisons_rejet"][0])

    def test_cle_depuis_url(self):
        self.assertEqual(cle_depuis_url("https://marchespublics.ain.fr/entreprise/consultation/509921?orgAcronyme=ad_374"), ("ain:509921:ad_374", "ain"))
        self.assertEqual(cle_depuis_url("https://www.marches-publics.gouv.fr/app.php/entreprise/consultation/3017059?orgAcronyme=x7c"), ("place:3017059:x7c", "place"))
        self.assertEqual(cle_depuis_url("https://www.marches-publics.gouv.fr/?page=Entreprise.EntrepriseAdvancedSearch&AllCons&id=3017059&orgAcronyme=x7c"), ("place:3017059:x7c", "place"))
        self.assertEqual(cle_depuis_url("https://www.achatpublic.com/sdm/ent2/gen/ficheCsl.action?PCSLID=CSL_2026_abc&ongletActif=2"), ("achatpublic:CSL_2026_abc", "achatpublic"))
        self.assertEqual(cle_depuis_url("https://www.e-marchespublics.com/appel-offre/auvergne-rhone-alpes/puy-de-dome/clermont-ferrand/00510817-2026"), ("emp:00510817-2026", "emp"))
        self.assertEqual(cle_depuis_url("https://loire.marches-publics.info/Annonces/CG42-pub-2026209008.htm"), (None, "aws"))
        self.assertEqual(cle_depuis_url("https://autre.exemple/x"), (None, None))

    def test_rapport_campagne(self):
        diag = Diagnostic(self.cfg)
        campagnes = diag.campagnes()
        self.assertEqual([c["id"] for c in campagnes], [self.c2, self.c1])
        c = diag.campagne(self.c2)
        self.assertEqual([l["etat"] for l in c["lignes"]], ["termine"] * 3)
        self.assertEqual(c["bilan"]["modifies"], 1)
        r = diag.rapport(self.c2)
        self.assertEqual(r["campagne"]["id"], self.c2)
        self.assertEqual(len(r["plateformes"]), 3)
        self.assertEqual(r["regles"]["profil"]["code"], PROFIL)
        self.assertIsNone(diag.rapport(9999))


if __name__ == "__main__":
    unittest.main()
