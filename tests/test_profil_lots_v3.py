"""Qualification métier par lot (profil entreprise pilote v3, arbitrages du propriétaire du 21/09/2026) — hors ligne, déterministe, sans IA.

Tests A → S imposés par le propriétaire, cas des 3 fiches réelles du PDF « Amélioration scan », non-contamination entre lots
(non-régression permanente), sols hors cible / génériques « à confirmer », « sols durs », marché unique (Taradouche), fallback sans
lots, protection de l'historique dans le suivi.
"""
import copy
import json
import unittest

from ao_collecte.connecteurs.ain import PLATEFORME_AIN, charger_profil_pilote
from ao_collecte.mpe.collecte import ResultatCollecte
from ao_collecte.mpe.modele import Consultation, Lot
from ao_collecte.profil_metier import ProfilMetier, jetons
from ao_collecte.suivi import Suivi

T1 = "2026-09-20T12:00:00+02:00"
T2 = "2026-09-22T08:00:00+02:00"


def cons(i, lots=None, **kw):
    base = dict(plateforme="ain", id=i, org="x", categorie="Travaux", lieux_execution=["69"], intitule="Rénovation d'un bâtiment",
                statut="en_ligne", sources=["rss", "liste"], lots=list(lots or []))
    base.update(kw)
    return Consultation(**base)


# ---- les 3 fiches réelles du PDF (lots recopiés des captures, données personnelles absentes) ----------------------------
LOTS_PDF_1 = [   # PLACE 3026369 « Lyon (69) - Quartier Général Frère - Rénovation complète … » — 6 lots, CPV 45453100 partout
    Lot(1, "Démolition – Désamiantage – Gros OEuvre", description="Désamiantage, dépollution des façades et sols. Curage, démolition, gros oeuvre et travaux annexes.", cpv=["45453100"]),
    Lot(2, "Menuiseries Intérieures", description="Isolation, enduit des façades du bâtiment- Remplacement des portes extérieures, des fenêtres et volets roulants", cpv=["45453100"]),
    Lot(3, "Façades et Menuiseries extérieures", description="Remplacement des blocs-portes, quincaillerie", cpv=["45453100"]),
    Lot(4, "Second OEuvre (Cloisons / Plafonds / Revêtements / Peinture)", description="Isolation pignon sud, pose des faux-plafond, pose des revêtements de sol, enduisage, mise en peinture toutes zones", cpv=["45453100"]),
    Lot(5, "Plomberie – Sanitaires – CVC", description="Appareillages sanitaires, ventilation, chauffage", cpv=["45453100"]),
    Lot(6, "Électricité (Courants Forts / Courants Faibles)", description="Appareillages électriques, SSI, câblage", cpv=["45453100"]),
]
LOTS_PDF_2 = [   # e-marchespublics 1180116 « Travaux de menues réparations et d'entretien courant » — 5 lots sans CPV
    Lot(1, "Plâtrerie, peinture, papier peint, carrelage, faïence & sols"),
    Lot(2, "Plomberie, sanitaire & chauffage"),
    Lot(3, "Menuiserie et serrurerie"),
    Lot(4, "Electricité"),
    Lot(5, "Remplacement de baignoire par une douche"),
]
LOTS_PDF_3 = [   # Achatpublic (CPV consultation 45453000) — 5 lots, CPV par lot
    Lot(1, "Menuiserie", description="Menuiserie", cpv=["45421000"]),
    Lot(2, "Plomberie - Chauffage, Climatisation et Ventilation", description="Plomberie - Chauffage, Climatisation et Ventilation", cpv=["45330000"]),
    Lot(3, "Electricité", description="Electricité", cpv=["45310000"]),
    Lot(4, "Plâtrerie - Faux plafond - Peinture", description="Plâtrerie - Faux plafond - Peinture", cpv=["45410000"]),
    Lot(5, "Sol souple", description="Sol souple", cpv=["45432111"]),
]
TARADOUCHE = dict(nb_lots=0, cpv=["45431000"], plateforme="achatpublic", lieux_execution=["69"],
                  intitule="Rénovation des salle d'eau en revêtement taradouche Résidence Philomène Magnin",
                  objet="Remplacement du revêtement en taradouche par du carrelage sol et Mur Création d'une douche en carrelage "
                        "Dépose et repose des éléments de plomberie et électricité des salles d'eau")


class TestProfilV3(unittest.TestCase):
    def test_profil_final(self):
        p = charger_profil_pilote()
        self.assertTrue(p.regle_lots)
        self.assertEqual(p.mots_forts, ["carrelage", "faïences", "chapes", "sols durs"])
        self.assertEqual(p.forts_a_nuancer, ["sols durs"])
        self.assertEqual(p.mots_conditionnels(), ["sols"])
        self.assertEqual(p.cpv_forts, ["45431000", "45262321"])
        self.assertEqual(p.cpv, ["45430000", "45431000", "45262321", "44112200"])      # liste CPV inchangée
        self.assertEqual(p.hors_scope, ["plâtrerie", "plaquisterie", "doublage", "peinture", "papier peint", "cloisons", "cloisonnement", "plafonds"])
        for t in ("plomberie", "électricité", "chauffage", "ventilation", "CVC", "gros œuvre", "maçonnerie", "VRD", "menuiserie"):
            self.assertNotIn(t, p.hors_scope)                                        # décision du propriétaire : non bloquants
        for t in ("souple", "mince", "lino", "PVC", "résine", "sportif", "jeux"):
            self.assertIn(t, p.sols_hors_cible)
        self.assertEqual(p.motifs_a_confirmer, ["revêtement de sol", "revêtement sol", "sols et murs", "sol et mur"])


class TestsDuProprietaire(unittest.TestCase):
    """TEST A → TEST S du 21/09/2026."""

    def setUp(self):
        self.p = charger_profil_pilote()

    def q(self, lots, **kw):
        return self.p.appliquer(cons(1, lots, **kw))

    def assertConfirme(self, r, lot_attendu):
        self.assertTrue(r["correspond"], r["decision"])
        self.assertEqual(r["niveau_metier"], "confirme")
        self.assertTrue(r["decision"].startswith(f"Retenu : {lot_attendu}"), r["decision"])

    def assertAConfirmer(self, r, lot_attendu):
        self.assertTrue(r["correspond"], r["decision"])
        self.assertEqual((r["niveau_metier"], r["criteres"]), ("a_confirmer", ["a_confirmer"]))
        self.assertTrue(r["decision"].startswith(f"À confirmer : {lot_attendu}"), r["decision"])

    def assertRejete(self, r, rejet):
        self.assertFalse(r["correspond"], r["decision"])
        self.assertEqual(r["rejet_metier"], rejet, r["decision"])

    def test_A_platrerie_peinture_puis_carrelage_faience(self):
        r = self.q([Lot(1, "Plâtrerie / Peinture"), Lot(2, "Carrelage / Faïence")])
        self.assertConfirme(r, "lot 2 — Carrelage / Faïence (carrelage, faïences)")
        self.assertEqual([e["statut"] for e in r["lots_evalues"]], ["sans_signal", "repondable"])   # lot 1 : ni signal, ni problème
        self.assertNotIn("plâtrerie", r["decision"]); self.assertNotIn("peinture", r["decision"].lower())

    def test_B_platrerie_puis_chape(self):
        self.assertConfirme(self.q([Lot(1, "Plâtrerie"), Lot(2, "Chape")]), "lot 2 — Chape (chapes)")

    def test_C_peinture_sol_souple_carrelage(self):
        r = self.q([Lot(1, "Peinture"), Lot(2, "Sol souple"), Lot(3, "Carrelage")])
        self.assertConfirme(r, "lot 3 — Carrelage (carrelage)")
        self.assertEqual((r["lots_repondables"], r["lots_conditionnels"]), (["Carrelage"], ["Sol souple"]))

    def test_D_lot_unique_mixte(self):
        r = self.q([Lot(1, "Plâtrerie / Peinture / Carrelage / Faïence")], nb_lots=1)
        self.assertRejete(r, "lot_non_repondable")
        self.assertEqual(r["raisons_rejet"], ["lot non répondable : lot 1 — Plâtrerie / Peinture / Carrelage / Faïence — carrelage, faïences mélangé à plâtrerie + peinture dans le même lot"])

    def test_E_second_oeuvre(self):
        r = self.p.appliquer(cons(3026369, LOTS_PDF_1, nb_lots=6, cpv=["45453100"]), recherche_serveur=True)   # fiche PLACE réelle du PDF
        self.assertFalse(r["correspond"])
        ev = {e["numero"]: e for e in r["lots_evalues"]}
        self.assertEqual((ev[4]["statut"], ev[4]["bloquants"]), ("non_repondable", ["peinture", "cloisons", "plafonds"]))
        self.assertIn("lot non répondable : lot 4 — Second OEuvre (Cloisons / Plafonds / Revêtements / Peinture) — sols mélangé à peinture + cloisons + plafonds dans le même lot", r["raisons_rejet"])
        self.assertEqual(r["criteres"], ["recherche_serveur"])                       # le serveur ne conserve plus (analyse complète)
        self.assertFalse(self.q([Lot(1, "Second Œuvre (Cloisons / Plafonds / Revêtements / Peinture)")])["correspond"])   # intitulé seul : rien à retenir

    def test_F_platrerie_papier_peint_carrelage(self):
        r = self.p.appliquer(cons(1180116, LOTS_PDF_2, nb_lots=5, plateforme="emp"), recherche_serveur=True)
        self.assertRejete(r, "lot_non_repondable")
        self.assertEqual(r["decision"], "Non retenu : lot non répondable — lot 1 — Plâtrerie, peinture, papier peint, carrelage, faïence & sols "
                                        "(carrelage, faïences, sols mélangé à plâtrerie + peinture + papier peint dans le même lot)")

    def test_G_sol_souple(self):
        r = self.p.appliquer(cons("CSL_X", LOTS_PDF_3, nb_lots=5, plateforme="achatpublic", cpv=["45453000"], lieux_execution=["38"]))   # fiche Achatpublic du PDF
        self.assertRejete(r, "sol_hors_cible_seul")
        self.assertEqual(r["decision"], "Non retenu : seul signal métier = sol hors cible (souple) — lot 5 — Sol souple")
        self.assertEqual([x["code"] for x in r["cpv_trouves"]], ["45432111"])         # CPV générique tracé, jamais suffisant
        self.assertRejete(self.q([Lot(1, "Sol souple")]), "sol_hors_cible_seul")

    def test_H_I_J_sols_hors_cible(self):
        for intit, qual in (("Revêtements de sols souples", "souple"), ("Revêtement de sol mince", "mince"), ("Revêtement de sol PVC", "PVC"),
                            ("Revêtement de sol résine", "résine"), ("Sol sportif", "sportif"), ("Jeux et sols", "jeux"), ("Revêtement de sol lino", "lino")):
            with self.subTest(lot=intit):
                r = self.q([Lot(1, intit)])
                self.assertRejete(r, "sol_hors_cible_seul")
                self.assertIn(qual, r["decision"])
        # … mais un autre lot Carrelage indépendant retient l'AO (le qualificatif hors cible ne contamine pas)
        r = self.q([Lot(1, "Revêtements de sols souples"), Lot(2, "Carrelage")])
        self.assertConfirme(r, "lot 2 — Carrelage (carrelage)")

    def test_K_L_M_revetement_de_sol_generique(self):
        for intit in ("Revêtement de sol", "Revêtements de sol", "Revêtement de sols", "REVETEMENTS DE SOLS", "Revêtements des sols",
                      "Revêtements sols et murs", "Sols"):
            with self.subTest(lot=intit):
                r = self.q([Lot(8, intit, cpv=["45432100"])])
                self.assertAConfirmer(r, f"lot 8 — {intit} (type de revêtement non précisé)")
                self.assertEqual(r["lots_a_confirmer"], [intit])
                self.assertEqual(r["lots_correspondants"], [intit])
        # un lot Carrelage indépendant prime : Confirmé, le lot générique reste listé
        r = self.q([Lot(1, "Revêtements de sols"), Lot(2, "Carrelage")])
        self.assertConfirme(r, "lot 2 — Carrelage (carrelage)")
        self.assertEqual(r["lots_correspondants"], ["Carrelage", "Revêtements de sols"])

    def test_N_O_sols_durs(self):
        self.assertConfirme(self.q([Lot(4, "REVETEMENT DE SOL DUR RENOVATION TRAVERTIN")]), "lot 4 — REVETEMENT DE SOL DUR RENOVATION TRAVERTIN (sols durs)")
        self.assertConfirme(self.q([Lot(14, "Revêtement de sol dur")]), "lot 14 — Revêtement de sol dur (sols durs)")
        r = self.q([Lot(8, "Revêtement de sols durs et coulés")])
        self.assertAConfirmer(r, "lot 8 — Revêtement de sols durs et coulés (technique ambiguë : sols durs + coulé)")

    def test_P_Q_carrelage_faience_chape(self):
        self.assertConfirme(self.q([Lot(1, "Carrelage / Faïence")]), "lot 1 — Carrelage / Faïence (carrelage, faïences)")
        self.assertConfirme(self.q([Lot(1, "Chape")]), "lot 1 — Chape (chapes)")

    def test_R_taradouche(self):
        r = self.p.appliquer(cons("CSL_2026_rPT2hwlxz0", [], **TARADOUCHE))
        self.assertTrue(r["correspond"]); self.assertEqual(r["niveau_metier"], "confirme")
        self.assertEqual((r["qualification"], r["criteres"]), ("consultation", ["mots_cles", "cpv"]))
        self.assertEqual(r["decision"], "Retenu (consultation, marché unique) : carrelage, 45431000 dans l'intitulé / l'objet / les CPV")
        self.assertEqual(r["hors_scope_trouves"], [])                                  # plomberie / électricité de l'objet : accessoires, ignorées

    def test_S_cpv_generique_seul(self):
        r = self.q([], intitule="Rénovation d'un gymnase", cpv=["45430000"])
        self.assertRejete(r, "cpv_generique_seul")
        self.assertEqual(r["raisons_rejet"], ["seul signal métier = CPV générique 45430000"])
        r = self.q([Lot(5, "REVETEMENTS INTERIEURS", cpv=["45430000"])])
        self.assertRejete(r, "cpv_generique_seul")
        self.assertTrue(self.q([], intitule="Rénovation d'un gymnase", cpv=["45431000"])["correspond"])     # CPV fort suffit
        self.assertTrue(self.q([], intitule="Rénovation d'un gymnase", cpv=["45262321"])["correspond"])


class TestNonContaminationEntreLots(unittest.TestCase):
    """Non-régression permanente : les termes hors scope (ou hors cible) d'un lot n'influencent JAMAIS un autre lot."""

    def setUp(self):
        self.p = charger_profil_pilote()

    def test_hors_scope_ne_contamine_jamais(self):
        for polluant in ("Plâtrerie", "Peinture", "Papier peint", "Cloisons", "Faux plafonds", "Plaquisterie", "Doublage", "Cloisonnement",
                         "Plâtrerie / Peinture / Papier peint / Cloisons / Plafonds", "Second œuvre (Cloisons / Plafonds / Revêtements / Peinture)",
                         "Sol souple", "Revêtement de sol PVC", "Résine", "Électricité", "Plomberie", "Gros œuvre"):
            for notre in ("Carrelage", "Faïence", "Chape", "Carrelage / Faïence", "Revêtement de sol dur"):
                with self.subTest(polluant=polluant, notre=notre):
                    for lots in ([Lot(1, polluant), Lot(2, notre)], [Lot(1, notre), Lot(2, polluant)], [Lot(1, polluant), Lot(2, notre), Lot(3, polluant)]):
                        r = self.p.appliquer(cons(1, lots))
                        self.assertTrue(r["correspond"], (polluant, notre, r["decision"]))
                        self.assertEqual(r["niveau_metier"], "confirme")
                        self.assertEqual(r["lots_repondables"], [notre])
                        self.assertNotIn(polluant.lower(), r["decision"].lower())
                        ev = next(e for e in r["lots_evalues"] if e["intitule"] == notre)
                        self.assertEqual((ev["statut"], ev["bloquants"], ev["hors_cible"]), ("repondable", [], []))

    def test_hors_scope_bloque_seulement_dans_le_meme_lot(self):
        p = self.p
        self.assertFalse(p.appliquer(cons(1, [Lot(1, "Peinture + Carrelage")]))["correspond"])                    # même lot : non répondable
        self.assertTrue(p.appliquer(cons(2, [Lot(1, "Peinture"), Lot(2, "Carrelage")]))["correspond"])            # lots séparés : retenu
        self.assertFalse(p.appliquer(cons(3, [Lot(1, "Cloisons / Plafonds / Peinture / Carrelage")]))["correspond"])
        # un lot générique « à confirmer » n'est pas non plus contaminé par un lot voisin
        r = p.appliquer(cons(4, [Lot(1, "Plâtrerie - Peinture"), Lot(2, "Revêtements de sols")]))
        self.assertEqual((r["correspond"], r["niveau_metier"]), (True, "a_confirmer"))


class TestNonRegressionVraisCas(unittest.TestCase):
    """Intitulés de lots réels (base locale du 21/09/2026, 5 plateformes)."""

    def setUp(self):
        self.p = charger_profil_pilote()

    def test_lots_reels_confirmes(self):
        reels = [
            "CHAPES - CARRELAGE - FAIENCE", "Carrelage-Faïences", "CARRELAGE – FAIENCE", "Carrelages – Faïences",
            "Lot n°3 : Chapes et finition de sol minéral", "Chape flottante- Carrelage- faïence", "Chape - Carrelage",
            "N° 7 - Carrelage / Faïence – Qualification 4312 ou équivalents", "Chape - Revêtements de sols et murs en PVC - Faïences",
            "REVÊTEMENTS DE SOLS - FAÏENCE", "Carrelage revêtement de sols PVC", "Carrelages Faïences Chapes", "CHAPE-FAIENCE",
            "CHAPES FLOTTANTES - CARRELAGE MURAL", "CARRELAGE-REVETEMENTS MURAUX", "Finitions carrelage", "Chapes / Sols souples",
            "Lot n°10 Chape carrelage faience", "2704 : Revêtements de sols - Faïence", "Sols souples - Faience", "Revêtements de sols/ carrelage",
            "CHAPES - ISOLATION PROJETEE", "Revêtement de sol dur", "8 Carrelage", "SOLS SOUPLES CARRELAGE FAIENCES",
            "Plomberie (Sanitaires) Carrelage Faïence", "GROS OEUVRE FACADES METALERIE CHAPPES", "GROS OEUVRE - MAÇONNERIE - CARRELAGE - FAIENCE - REVETEMENTS DURS - VRD",
        ]
        for intitule in reels:
            with self.subTest(lot=intitule):
                r = self.p.appliquer(cons(1, [Lot(1, "Électricité"), Lot(2, intitule), Lot(3, "Peinture")]))
                self.assertTrue(r["correspond"], r["decision"])
                self.assertEqual((r["niveau_metier"], r["lots_repondables"]), ("confirme", [intitule]))

    def test_lots_reels_non_repondables_hors_cible_ou_a_confirmer(self):
        cas = {
            "PLATRERIE - PEINTURE - SOLS SOUPLES": "non_repondable",
            "Démolition - Cloisons - Doublage - Faux Plafonds - Peinture - Sols souples - Carrelage - Faience - Façade": "non_repondable",
            "ISOLATION INTERIEURE, CARRELAGE PLATRERIE PEINTURE, INSTALLATION DE CHANTIER": "non_repondable",
            "PLAQUISTERIE - CARRELAGE - PEINTURE": "non_repondable",
            "Cloisons, doublages, isolation, faux-plafonds, peinture, revêtements muraux, carrelages, faïences": "non_repondable",
            "Menuiseries intérieures - Doublages - Cloisons – Sol souple – Carrelage - Peinture": "non_repondable",
            "PEINTURE DOUBLAGE FAUX PLAFOND CARRELAGE FAIENCE REVETEMENT DE SOL": "non_repondable",
            "Peinture - Carrelage - Sols souples": "non_repondable",
            "Sols souples": "conditionnel", "Sol souple": "conditionnel", "Sols minces PVC": "conditionnel", "Lot n°4 - Sols coulés - résine": "conditionnel",
            "12 Sol sportif": "conditionnel", "Jeux et sols": "conditionnel", "B - SOL SOUPLE - REVETEMENT STRATIFIE": "conditionnel",
            "TRAITEMENT DES SOLS": "conditionnel", "Prestations d'encapsulage des sols par résine": "conditionnel",
            "MENUISERIES INTÉRIEURES - SOLS SOUPLES": "conditionnel",                  # menuiserie non bloquant, sol souple = hors cible
            "REVETEMENT DE SOLS": "a_confirmer", "Revêtement de sol": "a_confirmer", "Revêtements sols et murs": "a_confirmer",
            "REVÊTEMENT DE SOLS MINCES": "conditionnel", "REVÊTEMENT DE SOL RÉSINE": "conditionnel",
            "Revêtement de sols durs et coulés": "a_confirmer",
        }
        for intitule, attendu in cas.items():
            with self.subTest(lot=intitule):
                r = self.p.appliquer(cons(1, [Lot(1, intitule)]))
                self.assertEqual(r["lots_evalues"][0]["statut"], attendu, r["decision"])
                self.assertEqual(r["correspond"], attendu == "a_confirmer")

    def test_rss_ain_reproduit_toujours_la_recherche_952(self):
        from .test_profil_et_collecte import consultations_rss, IDS_RECHERCHE_952, ID_CLOTUREE_A_MIDI
        retenues = {c.id for c in consultations_rss() if self.p.appliquer(c)["correspond"]}
        self.assertEqual(retenues, IDS_RECHERCHE_952 | {ID_CLOTUREE_A_MIDI})

    def test_termes_multi_mots_normalisation(self):
        p = self.p
        self.assertEqual(jetons("Gros Œuvre – FAUX-PLAFONDS"), ["gros", "oeuvre", "faux", "plafonds"])
        self.assertEqual(p.chercher_termes(p.hors_scope, "Papiers peints / faux-plafonds / cloisonnements"), ["papier peint", "cloisonnement", "plafonds"])
        self.assertEqual(p.chercher_termes(p.mots_forts, "Revêtements de SOLS DURS et carrelages", True), ["carrelage", "sols durs"])
        self.assertEqual(p.chercher_termes(p.mots_forts, "Sols souples"), [])
        self.assertEqual(p.chercher_termes(p.hors_scope, "peintre"), [])                      # exact seulement, jamais de fuzzy sur les bloquants
        self.assertTrue(p._sol_generique("Revêtements des sols")); self.assertTrue(p._sol_generique("SOLS")); self.assertFalse(p._sol_generique("Jeux et sols"))


class TestMarcheUniqueEtFallback(unittest.TestCase):
    def setUp(self):
        self.p = charger_profil_pilote()

    def test_marche_unique_intitule_multi_metiers(self):
        r = self.p.appliquer(cons(1, [], nb_lots=0, intitule="Plâtrerie, peinture, papier peint, carrelage, faïence & sols"), recherche_serveur=True)
        self.assertFalse(r["correspond"])
        self.assertEqual(r["raisons_rejet"], ["marché unique non répondable — carrelage, faïences, sols mélangé à plâtrerie + peinture + papier peint dans le même lot"])
        self.assertTrue(r["analyse_complete"])

    def test_marche_unique_objet_accessoire_ignore(self):
        # bloquants lus dans l'intitulé seulement : l'objet peut citer des prestations accessoires
        r = self.p.appliquer(cons(2, [], nb_lots=0, intitule="Réfection des salles d'eau", objet="Carrelage sol et murs, faïence, reprise de peinture des plafonds"))
        self.assertTrue(r["correspond"]); self.assertEqual(r["niveau_metier"], "confirme")
        r = self.p.appliquer(cons(3, [], nb_lots=0, intitule="Fourniture et pose de sols souples"), recherche_serveur=True)
        self.assertEqual((r["correspond"], r["rejet_metier"]), (False, "sol_hors_cible_seul"))
        r = self.p.appliquer(cons(4, [], nb_lots=0, intitule="Revêtements de sols du gymnase"))
        self.assertEqual((r["correspond"], r["niveau_metier"]), (True, "a_confirmer"))
        r = self.p.appliquer(cons(5, [], nb_lots=0, intitule="Travaux de dépollution des sols"), recherche_serveur=True)
        self.assertEqual((r["correspond"], r["rejet_metier"]), (False, "signal_conditionnel_seul"))

    def test_lots_non_lus(self):
        r = self.p.appliquer(cons(6, [], intitule="Construction de 30 logements - lot 9 carrelage faïence", nb_lots=15))
        self.assertEqual((r["correspond"], r["qualification"], r["analyse_complete"]), (True, "consultation", False))
        # nb_lots > 0 sans lots lus : aucun bloquant (le titre décrit toute l'opération)
        self.assertTrue(self.p.appliquer(cons(7, [], intitule="Rénovation de 18 logements : plâtrerie, peinture, carrelage", nb_lots=12))["correspond"])
        c = cons(8, [], intitule="Réfection des sols de la mairie")
        self.assertFalse(self.p.appliquer(c)["correspond"])
        r = self.p.appliquer(c, recherche_serveur=True)                                       # analyse incomplète : candidat serveur conservé
        self.assertEqual((r["correspond"], r["criteres"]), (True, ["recherche_serveur"]))
        self.assertTrue(r["decision"].startswith("Conservé par la recherche serveur seule (analyse locale incomplète)"))

    def test_lots_sans_signal_puis_intitule_et_lots_incomplets(self):
        r = self.p.appliquer(cons(9, [Lot(1, "Fournitures"), Lot(2, "Pose")], intitule="Marché de carrelage"))
        self.assertEqual((r["correspond"], r["qualification"]), (True, "consultation"))
        c = cons(10, [Lot(1, "Sol souple"), Lot(2, "Peinture")], nb_lots=6)                   # 2 lots lus sur 6
        self.assertFalse(self.p.appliquer(c)["correspond"])
        r = self.p.appliquer(c, recherche_serveur=True)
        self.assertEqual((r["correspond"], r["analyse_complete"]), (True, False))

    def test_profil_sans_mots_forts_garde_la_regle_v2(self):
        p = ProfilMetier(code="v2", libelle="v2", mots_cles=["carrelage", "sols"], cpv=["45430000"], champs=("intitule", "objet", "lots", "lots.description"))
        self.assertFalse(p.regle_lots)
        r = p.appliquer(cons(1, [Lot(1, "Plâtrerie, peinture, carrelage")]))
        self.assertTrue(r["correspond"]); self.assertNotIn("regle", r)
        self.assertTrue(p.appliquer(cons(2, [Lot(1, "Sol souple", cpv=["45432111"])]))["correspond"])


class TestExclusionEtZoneInchangees(unittest.TestCase):
    def test_accord_cadre_prime_toujours(self):
        p = charger_profil_pilote()
        r = p.appliquer(cons(1, [Lot(1, "Carrelage")], intitule="Accord-cadre de travaux"), recherche_serveur=True)
        self.assertFalse(r["correspond"])
        self.assertEqual(r["raisons_rejet"], ["exclusion : accord-cadre"])
        self.assertTrue(r["decision"].startswith("Non retenu : exclusion : accord-cadre — Retenu : lot 1 — Carrelage"))
        self.assertFalse(p.appliquer(cons(2, [Lot(1, "Carrelage")], lieux_execution=["75"]))["correspond"])
        self.assertFalse(p.appliquer(cons(3, [Lot(1, "Carrelage")], categorie="Fournitures"))["correspond"])


class TestSuiviHistoriqueConserve(unittest.TestCase):
    """Le suivi ne requalifie jamais rétroactivement un AO retenu avant la règle v3 : classement et détail d'origine conservés,
    verdict v3 rangé à part (``qualification_v3``) pour la comparaison ancien / nouveau."""

    def setUp(self):
        self.suivi = Suivi(":memory:")
        self.suivi.declarer_plateforme(PLATEFORME_AIN)
        self.v2 = ProfilMetier.charger("tests/fixtures/profils/carrelage-faiences-sols-chapes.json")
        self.v2.mots_forts, self.v2.hors_scope, self.v2.cpv_forts, self.v2.version = [], [], [], 2   # même profil, règle v2
        self.v3 = charger_profil_pilote()

    def _scan(self, cons_, quand, profil):
        cons_ = copy.deepcopy(cons_)
        for c in cons_:
            profil.appliquer(c)
            c.collecte_le = quand
            c.calculer_empreintes()
        res = ResultatCollecte(plateforme="ain", collecte_le=quand, consultations=cons_, stats={"liste_lignes": len(cons_)})
        return self.suivi.enregistrer_scan(res, "carrelage-faiences-sols-chapes")

    def _ligne(self, cle):
        return next(l for l in self.suivi.lister(plateforme="ain") if l["cle"] == cle)

    def test_ao_retenu_en_v2_garde_son_classement_et_son_detail(self):
        ancien_sols = cons(101, [Lot(1, "Sol souple", cpv=["45432111"]), Lot(2, "Peinture")], nb_lots=2, intitule="Réhabilitation — sols")
        ancien_mix = cons(102, [Lot(1, "Plâtrerie, peinture, carrelage, faïence & sols")], nb_lots=1, intitule="Menues réparations")
        toujours = cons(103, [Lot(1, "Carrelage - Faïence"), Lot(2, "Sols souples")], nb_lots=2, intitule="Construction")
        self._scan([ancien_sols, ancien_mix, toujours], T1, self.v2)                   # scan 1 : règle v2 (état de la base avant la v3)
        for cle in ("ain:101:x", "ain:102:x", "ain:103:x"):
            self.assertEqual(self._ligne(cle)["profil_correspond"], 1)
        detail_v2 = {cle: json.loads(self._ligne(cle)["profil_detail_json"]) for cle in ("ain:101:x", "ain:102:x", "ain:103:x")}
        bilan = self._scan([ancien_sols, ancien_mix, toujours], T2, self.v3)            # scan 2 : règle v3, mêmes AO
        self.assertEqual(len(bilan.identiques), 3)
        for cle in ("ain:101:x", "ain:102:x"):
            l = self._ligne(cle)
            self.assertEqual(l["profil_correspond"], 1)                                # classement conservé
            d = json.loads(l["profil_detail_json"])
            self.assertEqual((d["criteres"], d["lots_correspondants"]), (detail_v2[cle]["criteres"], detail_v2[cle]["lots_correspondants"]))
            self.assertNotIn("regle", d)
            self.assertEqual(d["regle_lots_ignoree"], "AO retenu avant la qualification par lot (v3) : classement conservé")
            self.assertEqual((d["qualification_v3"]["regle"], d["qualification_v3"]["correspond"]), ("lots-v3", False))
            self.assertTrue(d["qualification_v3"]["evalue_le"])
        self.assertEqual(json.loads(self._ligne("ain:101:x")["profil_detail_json"])["qualification_v3"]["rejet_metier"], "sol_hors_cible_seul")
        self.assertEqual(json.loads(self._ligne("ain:102:x")["profil_detail_json"])["qualification_v3"]["rejet_metier"], "lot_non_repondable")
        d = json.loads(self._ligne("ain:103:x")["profil_detail_json"])                  # toujours retenu : détail v2 conservé, verdict v3 à part
        self.assertNotIn("regle", d); self.assertNotIn("regle_lots_ignoree", d)
        self.assertEqual(d["qualification_v3"]["decision"], "Retenu : lot 1 — Carrelage - Faïence (carrelage, faïences)")
        self._scan([ancien_sols, ancien_mix, toujours], T2, self.v3)                    # scan 3 : stable
        self.assertEqual(self._ligne("ain:101:x")["profil_correspond"], 1)
        self.assertNotIn("regle", json.loads(self._ligne("ain:101:x")["profil_detail_json"]))

    def test_nouvel_ao_suit_la_regle_v3(self):
        self._scan([cons(201, [Lot(1, "Sol souple")], nb_lots=1), cons(202, [Lot(1, "Chape - carrelage")], nb_lots=1),
                    cons(203, [Lot(1, "Revêtements de sols")], nb_lots=1)], T2, self.v3)
        d = json.loads(self._ligne("ain:201:x")["profil_detail_json"])
        self.assertEqual((self._ligne("ain:201:x")["profil_correspond"], d["regle"], d["rejet_metier"]), (0, "lots-v3", "sol_hors_cible_seul"))
        self.assertNotIn("qualification_v3", d)
        self.assertEqual(self._ligne("ain:202:x")["profil_correspond"], 1)
        self.assertEqual(json.loads(self._ligne("ain:202:x")["profil_detail_json"])["decision"], "Retenu : lot 1 — Chape - carrelage (carrelage, chapes)")
        d3 = json.loads(self._ligne("ain:203:x")["profil_detail_json"])
        self.assertEqual((self._ligne("ain:203:x")["profil_correspond"], d3["niveau_metier"], d3["criteres"]), (1, "a_confirmer", ["a_confirmer"]))

    def test_ao_rejete_en_v2_suit_la_v3_normalement(self):
        hors = cons(301, [Lot(1, "Carrelage")], nb_lots=1, lieux_execution=["75"])
        self._scan([hors], T1, self.v2)
        self.assertEqual(self._ligne("ain:301:x")["profil_correspond"], 0)
        hors.lieux_execution = ["69"]
        self._scan([hors], T2, self.v3)
        l = self._ligne("ain:301:x")
        self.assertEqual((l["profil_correspond"], json.loads(l["profil_detail_json"])["regle"]), (1, "lots-v3"))


if __name__ == "__main__":
    unittest.main()
