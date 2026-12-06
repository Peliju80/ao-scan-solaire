"""Profil métier photovoltaïque v1 — ``profils/metiers/photovoltaique-solaire.json`` (étape 3, 22/09/2026) — HORS LIGNE.

Règle métier : Helios répond à un MARCHÉ UNIQUE clairement photovoltaïque, ou à un LOT DÉDIÉ clairement photovoltaïque d'un marché
multi-lots (règle par lot v3 du moteur, inchangée : chaque lot est évalué seul). « solaire » seul (protection solaire, chauffe-eau
solaire, solaire thermique) n'est qu'un signal conditionnel : jamais suffisant. Aucune modification de ``profil_metier.py``.

Seconde partie : avec DEUX fichiers JSON réels dans ``profils/metiers/``, la session entreprise pilote (``profil_code = NULL``) reste sur son
profil historique, sans sélecteur, formulaire falsifié sans effet, « AURA hors 69 » identique ; une entreprise rattachée au profil
Helios voit le sien.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import unittest
from pathlib import Path

try:
    from fastapi.testclient import TestClient
except ImportError:                      # pragma: no cover
    TestClient = None

from ao_collecte.achatpublic import collecte as achatpublic_collecte
from ao_collecte.aws import recherche as aws_recherche
from ao_collecte.connecteurs import place
from ao_collecte.emp import recherche as emp_recherche
from ao_collecte.mpe.modele import Consultation, Lot
from ao_collecte.profil_metier import ProfilMetier
from ao_app.services import profils as svc_profils
from ao_app.services.entreprises import Central
from ao_app.services.orchestrateur import Orchestrateur

from .util_app import compte_test, config_temporaire, descripteur_simule, jeu_standard, resultat

RACINE = Path(__file__).resolve().parents[1]
HELIOS = RACINE / "profils" / "metiers" / "photovoltaique-solaire.json"
PILOTE_JSON = RACINE / "tests" / "fixtures" / "profils" / "carrelage-faiences-sols-chapes.json"
PILOTE = "carrelage-faiences-sols-chapes"
CODE = "photovoltaique-solaire"
AURA = ["01", "03", "07", "15", "26", "38", "42", "43", "63", "69", "73", "74"]
AURA_SANS_69 = [d for d in AURA if d != "69"]
MDP = "motdepasse-test"


def csrf_de(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def ao(intitule: str, lots: list[str] | None = None, nb_lots: int | None = None, objet: str | None = None, lieux=("69",),
       categorie: str = "Travaux", descriptions: list[str | None] | None = None) -> Consultation:
    lots = lots or []
    c = Consultation(plateforme="test", id=1, org="o", intitule=intitule, objet=objet if objet is not None else intitule, categorie=categorie,
                     lieux_execution=list(lieux), sources=["lots"] if lots else ["liste"],
                     lots=[Lot(numero=i + 1, intitule=l, description=(descriptions or [None] * len(lots))[i]) for i, l in enumerate(lots)])
    c.nb_lots = nb_lots if nb_lots is not None else len(lots)
    return c


class TestProfilHeliosV1(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p = ProfilMetier.charger(HELIOS)

    def verdict(self, c: Consultation) -> dict:
        return self.p.appliquer(c)

    # ---- contenu du profil -------------------------------------------------------------------------------------------
    def test_contenu_v1(self):
        p = self.p
        self.assertEqual((p.code, p.version, p.categorie), (CODE, 1, "Travaux"))
        self.assertEqual(p.mots_cles, ["solaire", "photovoltaïque"])
        self.assertEqual(p.mots_forts, ["photovoltaïque", "panneau solaire", "panneaux solaires"])
        self.assertEqual((p.cpv, p.cpv_forts, p.hors_scope, p.sols_hors_cible, p.motifs_a_confirmer, p.forts_a_nuancer, p.aws_cpv_serveur), ([], [], [], [], [], [], []))
        self.assertEqual(p.exclusions, ["accord-cadre"])
        self.assertEqual(p.departements, AURA)
        self.assertEqual((p.logique, p.combinaison, p.zone_nationale, p.tolerance_fautes), ("OU", "OU", "possible", False))
        self.assertEqual(p.champs, ("intitule", "objet", "lots"))        # intitulés de lots seulement, pas les descriptions (V1)
        self.assertTrue(p.regle_lots and p.cherche_dans_lots and not p.cherche_descriptions_lots and not p.necessite_detail_lots)
        self.assertEqual(p.mots_conditionnels(), ["solaire"])            # « solaire » seul = conditionnel, jamais suffisant
        self.assertEqual(svc_profils.trouver(config_temporaire(), CODE).libelle_court, "Photovoltaïque / Panneaux solaires")

    # ---- cas imposés ----------------------------------------------------------------------------------------------
    def test_cas_1_marche_unique_panneaux_photovoltaiques(self):
        r = self.verdict(ao("Installation de panneaux photovoltaïques"))
        self.assertTrue(r["correspond"]); self.assertEqual((r["niveau_metier"], r["qualification"]), ("confirme", "consultation"))
        self.assertEqual(r["mots_forts_trouves"], ["photovoltaïque"])

    def test_cas_2_marche_unique_panneaux_solaires_photovoltaiques(self):
        r = self.verdict(ao("Installation de panneaux solaires photovoltaïques"))
        self.assertTrue(r["correspond"]); self.assertEqual(r["niveau_metier"], "confirme")
        self.assertEqual(r["mots_forts_trouves"], ["photovoltaïque", "panneaux solaires"])

    def test_cas_3_multi_lots_lot_dedie(self):
        r = self.verdict(ao("Rénovation d'un gymnase", ["Couverture", "Électricité", "Installation photovoltaïque"]))
        self.assertTrue(r["correspond"]); self.assertEqual((r["niveau_metier"], r["qualification"]), ("confirme", "lots"))
        self.assertEqual(r["lots_repondables"], ["Installation photovoltaïque"])
        self.assertEqual([e["statut"] for e in r["lots_evalues"]], ["sans_signal", "sans_signal", "repondable"])
        self.assertIn("lot 3", r["decision"])

    def test_cas_4_protection_solaire_et_peinture(self):
        r = self.verdict(ao("Réhabilitation d'une école", ["Protection solaire", "Peinture"]))
        self.assertFalse(r["correspond"]); self.assertEqual(r["rejet_metier"], "signal_conditionnel_seul")
        self.assertEqual([e["statut"] for e in r["lots_evalues"]], ["conditionnel", "sans_signal"])
        self.assertEqual(r["conditionnels_trouves"], ["solaire"]); self.assertEqual(r["mots_forts_trouves"], [])

    def test_cas_5_brise_soleil(self):
        for t in ("Installation de brise-soleil", "Pose de brise soleil orientables"):
            r = self.verdict(ao(t))
            self.assertFalse(r["correspond"], t); self.assertEqual(r["mots_trouves"], [])       # « soleil » ≠ « solaire »

    def test_cas_6_protections_solaires(self):
        r = self.verdict(ao("Remplacement des protections solaires"))
        self.assertFalse(r["correspond"]); self.assertEqual(r["rejet_metier"], "signal_conditionnel_seul")
        self.assertFalse(self.verdict(ao("Fourniture et pose de stores et protections solaires de bâtiment"))["correspond"])

    def test_cas_7_chauffe_eau_solaire_thermique(self):
        r = self.verdict(ao("Installation d'un chauffe-eau solaire thermique"))
        self.assertFalse(r["correspond"]); self.assertEqual(r["conditionnels_trouves"], ["solaire"])
        self.assertFalse(self.verdict(ao("Remplacement du chauffe-eau solaire"))["correspond"])

    def test_cas_8_installation_solaire_thermique(self):
        r = self.verdict(ao("Installation solaire thermique"))
        self.assertFalse(r["correspond"]); self.assertEqual(r["rejet_metier"], "signal_conditionnel_seul")

    def test_cas_9_lot_hors_metier_plus_lot_photovoltaique(self):
        r = self.verdict(ao("Extension de la mairie", ["Plâtrerie peinture", "Panneaux photovoltaïques en toiture"]))
        self.assertTrue(r["correspond"]); self.assertEqual(r["lots_repondables"], ["Panneaux photovoltaïques en toiture"])
        self.assertEqual(r["lots_non_repondables"], []); self.assertEqual(r["lots_conditionnels"], [])
        self.assertEqual(r["lots_correspondants"], ["Panneaux photovoltaïques en toiture"])

    def test_cas_10_aucune_contamination_entre_lots(self):
        c = ao("Construction d'une salle", ["Couverture", "Centrale photovoltaïque", "Protection solaire"])
        evals = [self.p.evaluer_lot(l) for l in c.lots]
        self.assertEqual([e["statut"] for e in evals], ["sans_signal", "repondable", "conditionnel"])
        self.assertEqual(evals[0]["forts"], []); self.assertEqual(evals[2]["forts"], [])     # le mot fort du lot 2 n'apparaît nulle part ailleurs
        r = self.verdict(c)
        self.assertEqual((r["lots_repondables"], r["lots_conditionnels"]), (["Centrale photovoltaïque"], ["Protection solaire"]))

    # ---- normalisation : accents, casse, pluriels ----------------------------------------------------------------------
    def test_variantes_normalisation(self):
        retenus = ["Centrale PHOTOVOLTAIQUE en toiture", "Panneaux Photovoltaïques", "Fourniture et pose de PANNEAUX SOLAIRES",
                   "Pose d'un panneau solaire", "Installations photovoltaïques sur 3 bâtiments", "Ombrières photovoltaiques de parking"]
        for t in retenus:
            self.assertTrue(self.verdict(ao(t))["correspond"], t)
        self.assertEqual(self.verdict(ao("Fourniture et pose de PANNEAUX SOLAIRES"))["mots_forts_trouves"], ["panneaux solaires"])
        self.assertEqual(self.verdict(ao("Pose d'un panneau solaire"))["mots_forts_trouves"], ["panneau solaire"])
        # tolérance aux fautes désactivée : « scolaire » / « salaire » ne sont pas « solaire »
        for t in ("Extension du groupe scolaire", "Restaurant scolaire — cuisine", "Révision des salaires"):
            r = self.verdict(ao(t))
            self.assertFalse(r["correspond"], t); self.assertEqual(r["mots_trouves"], [], t)

    def test_exclusion_accord_cadre_et_zone_et_categorie(self):
        r = self.verdict(ao("Accord-cadre : installations photovoltaïques"))
        self.assertFalse(r["correspond"]); self.assertEqual(r["exclusions"], ["accord-cadre"])
        self.assertFalse(self.verdict(ao("Installation photovoltaïque", lieux=["75"]))["correspond"])              # hors zone
        self.assertEqual(self.verdict(ao("Installation photovoltaïque", lieux=["FR"]))["zone"], "possible")
        self.assertFalse(self.verdict(ao("Installation photovoltaïque", categorie="Services"))["correspond"])       # catégorie
        self.assertTrue(self.verdict(ao("Installation photovoltaïque", lieux=["01"]))["correspond"])

    def test_limites_documentees_v1(self):
        """Comportement RÉEL du moteur sur les cas signalés au propriétaire (pas une règle voulue : à arbitrer plus tard)."""
        r = self.verdict(ao("Panneaux solaires thermiques"))                                   # terme fort « panneaux solaires » présent
        self.assertTrue(r["correspond"]); self.assertEqual(r["niveau_metier"], "confirme")
        r = self.verdict(ao("Rénovation", ["Installation photovoltaïque et solaire thermique"]))    # même lot : retenu confirmé
        self.assertTrue(r["correspond"]); self.assertEqual(r["lots_repondables"], ["Installation photovoltaïque et solaire thermique"])
        # descriptions de lots non lues en V1 : un lot « Électricité » dont seule la description cite le photovoltaïque n'est pas retenu
        r = self.verdict(ao("Rénovation", ["Électricité", "Couverture"], descriptions=["y compris raccordement des panneaux photovoltaïques", None]))
        self.assertFalse(r["correspond"])

    # ---- critères serveur dérivés du profil (sans modification des connecteurs — couplage AWS CPV connu, étape séparée) ----
    def test_criteres_serveur_helios(self):
        self.assertEqual(aws_recherche.mots_serveur(self.p), ["solaire", "photovoltaique"])
        self.assertEqual(aws_recherche.criteres_depuis_profil(self.p).cpv, [])                      # étape 4 : aws_cpv_serveur = [] → pas de recherche CPV
        self.assertEqual(self.p.aws_cpv_serveur, [])
        self.assertEqual(place.criteres_depuis_profil(self.p).mots_cles, ["solaire", "photovoltaïque"])
        self.assertEqual(place.criteres_depuis_profil(self.p).departements, AURA)
        self.assertEqual(emp_recherche.criteres_depuis_profil(self.p).mots, ["solaire", "solaires", "photovoltaique", "photovoltaiques"])
        self.assertEqual(achatpublic_collecte.mots_serveur(self.p), ["solaire", "photovoltaique"])


@unittest.skipIf(TestClient is None, "fastapi / httpx non installés")
class TestSessionsAvecDeuxProfilsReels(unittest.TestCase):
    """Dossier ``profils/metiers/`` RÉEL (2 fichiers) : entreprise pilote (profil_code NULL) ne voit que le pilote ; Helios ne voit que le sien."""

    def setUp(self):
        from ao_app.web.app import creer_app
        self.cfg = config_temporaire()                                   # profils = dossier réel du projet (lecture seule)
        self.assertEqual([f.code for f in svc_profils.lister(self.cfg)], [PILOTE, CODE])
        self.central = Central(self.cfg.central)
        self.ent_a, _ = compte_test(self.cfg, "a@test.invalid", MDP, "admin_site", "Entreprise pilote (test)")
        self.ent_h, _ = compte_test(self.cfg, "h@test.invalid", MDP, "gerant", "Helios (test, profil seulement)")
        self.central.definir_profil(self.ent_h, CODE)                   # rattachement de test uniquement (base centrale temporaire)
        self.recus: list[str] = []
        jeu = jeu_standard()

        def fabrique(code):
            def f(p, c, s):
                self.recus.append(p.code)
                return resultat(code, jeu[code], profil=p)
            return f
        self.cfg.ordre_plateformes = ["ain"]
        self.orch = Orchestrateur(self.cfg, {"ain": descripteur_simule("ain", fabrique("ain"))})
        self.app = creer_app(self.cfg, self.orch)

    def client(self, email: str) -> "TestClient":
        c = TestClient(self.app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        r = c.get("/connexion")
        r = c.post("/connexion", data={"email": email, "mot_de_passe": MDP, "csrf": csrf_de(r.text), "suivant": "/"}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        return c

    def test_entreprise_1_profil_null_reste_sur_le_pilote(self):
        ca = self.client("a@test.invalid")
        html = ca.get("/").text
        self.assertIn("Profil pilote interne", html)
        self.assertNotIn("Photovoltaïque", html); self.assertNotIn(CODE, html)
        self.assertNotIn("<select name=\"profil\"", html)
        self.assertEqual(svc_profils.pour_entreprise(self.cfg, None).chemin.read_bytes(), PILOTE_JSON.read_bytes())
        # formulaire falsifié avec le code Helios → campagne entreprise pilote avec le profil carrelage
        r = ca.post("/campagnes", data={"profil": CODE, "csrf": csrf_de(html)}, follow_redirects=True)
        self.assertEqual(r.status_code, 200); self.orch.attendre(15)
        cnx = sqlite3.connect(self.cfg.db)
        self.assertEqual(cnx.execute("SELECT profil, entreprise_id FROM campagnes").fetchall(), [(PILOTE, self.ent_a)])
        self.assertEqual(cnx.execute("SELECT DISTINCT profil FROM scans").fetchall(), [(PILOTE,)]); cnx.close()
        self.assertEqual(self.recus, [PILOTE])
        # AURA hors 69 et fiche profil inchangées
        self.assertIn("départements " + ", ".join(AURA_SANS_69) + " (Rhône exclu)", ca.get("/ao?etat=tous&departement=aura_hors_69").text)
        self.assertIn("introuvable", ca.get(f"/profil/{CODE}").text.lower())
        self.assertIn("carrelage", ca.get(f"/profil/{PILOTE}").text)

    def test_entreprise_helios_voit_son_profil(self):
        ch = self.client("h@test.invalid")
        html = ch.get("/").text
        self.assertIn("Photovoltaïque / Panneaux solaires", html); self.assertNotIn("Carrelage", html)
        self.assertIn("solaire, photovoltaïque", html)
        self.assertIn("départements " + ", ".join(AURA_SANS_69) + " (Rhône exclu)", ch.get("/ao?etat=tous&departement=aura_hors_69").text)
        self.assertIn("introuvable", ch.get(f"/profil/{PILOTE}").text.lower())
        self.assertEqual(svc_profils.zone_hors_69(svc_profils.pour_entreprise(self.cfg, CODE)), AURA_SANS_69)

    def test_profil_pilote_intact(self):
        self.assertEqual(hashlib.sha256(PILOTE_JSON.read_bytes()).hexdigest(), "115a321b5846284f8420501d2edda127f44ed07c93e799ae64a64153576d9537")


if __name__ == "__main__":
    unittest.main()
