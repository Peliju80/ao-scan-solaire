"""Affichage du signal métier (22/09/2026) : « terme réellement retrouvé » vs « résultat de recherche plateforme » — HORS LIGNE.

Amélioration d'INTERFACE seulement : aucune règle de qualification, aucun profil, aucune donnée métier n'est touchée. Les tests
vérifient la distinction, le surlignage (sûr, échappé), la généricité (profil de l'entreprise, rien de codé en dur) et l'absence de
confusion entre « mots envoyés aux plateformes » et « mots détectés dans l'AO ».
"""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

try:
    from fastapi.testclient import TestClient
except ImportError:                      # pragma: no cover
    TestClient = None

from ao_app.services.entreprises import Central
from ao_app.services.normalisation import enrichir_consultation
from ao_app.services.orchestrateur import Orchestrateur
from ao_app.services.signal_metier import decouper, plages, signal, termes_confirmes
from ao_app.web.app import filtre_surligner

from .util_app import compte_test, config_temporaire

RACINE = Path(__file__).resolve().parents[1]
PILOTE_REEL = RACINE / "tests" / "fixtures" / "profils" / "carrelage-faiences-sols-chapes.json"
HELIOS_REEL = RACINE / "profils" / "metiers" / "photovoltaique-solaire.json"
MDP = "motdepasse-test"


def csrf_de(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def ligne(cle="t:1:o", intitule="AO", objet=None, lots=None, profil=None, retenu=True, plateforme="emp"):
    donnees = {"intitule": intitule, "objet": objet if objet is not None else intitule, "lots": lots or [],
               "lieux_execution": ["69"], "sources": ["liste"]}
    return {"cle": cle, "plateforme": plateforme, "intitule": intitule, "etat": "active", "version_courante": 1,
            "profil_correspond": int(retenu), "donnees_json": json.dumps(donnees),
            "profil_detail_json": json.dumps(profil or {})}


class TestDistinction(unittest.TestCase):
    """Règle d'affichage : termes/CPV réellement trouvés → confirmé ; « recherche_serveur » seul → à vérifier."""

    def test_a_terme_dans_l_objet(self):
        p = {"correspond": True, "criteres": ["mots_cles"], "mots_trouves": ["photovoltaïque"],
             "mots_forts_trouves": ["photovoltaïque"], "regle": "lots-v3"}
        e = enrichir_consultation(ligne(intitule="Installation de panneaux photovoltaïques", profil=p))
        s = e["signal"]
        self.assertEqual(s["code"], "confirme")
        self.assertEqual(s["libelle"], "Photovoltaïque confirmé")
        self.assertEqual(s["termes"], ["photovoltaïque"])
        self.assertFalse(s["serveur_seul"])
        self.assertIn("<mark", str(filtre_surligner(e["intitule"], s["formes"])))

    def test_b_terme_dans_un_intitule_de_lot(self):
        lots = [{"numero": 14, "intitule": "Couverture", "cpv": []}, {"numero": 15, "intitule": "PHOTOVOLTAÏQUE", "cpv": []}]
        p = {"correspond": True, "criteres": ["mots_cles"], "mots_trouves": ["photovoltaïque"], "mots_forts_trouves": ["photovoltaïque"],
             "lots_correspondants": ["PHOTOVOLTAÏQUE"], "regle": "lots-v3", "detail_lots_connu": True}
        e = enrichir_consultation(ligne(intitule="Construction d'un collège", lots=lots, profil=p))
        s = e["signal"]
        self.assertEqual((s["code"], s["libelle"]), ("confirme", "Photovoltaïque confirmé"))
        self.assertTrue(s["lots_disponibles"])
        lot = e["lots_pertinents"][0]
        self.assertEqual(str(filtre_surligner(lot["intitule"], s["formes"])), '<mark class="signal">PHOTOVOLTAÏQUE</mark>')
        self.assertNotIn("<mark", str(filtre_surligner("Couverture", s["formes"])))      # lot sans terme : jamais surligné

    def test_c_recherche_serveur_seule_sans_lot(self):
        p = {"correspond": True, "criteres": ["recherche_serveur"], "mots_trouves": [], "mots_forts_trouves": [],
             "niveau": "candidat_incomplet", "regle": "lots-v3", "detail_lots_connu": False}
        e = enrichir_consultation(ligne(intitule="Tp 2026- multi-lots -- travaux en sites occupes", profil=p))
        s = e["signal"]
        self.assertEqual(s["code"], "a_verifier_serveur")
        self.assertEqual(s["libelle"], "À vérifier — recherche plateforme")
        self.assertTrue(s["serveur_seul"])
        self.assertEqual(s["termes"], [])
        self.assertFalse(s["lots_disponibles"])
        self.assertIn("n'a pas retrouvé de signal métier", s["explication"])
        self.assertIn("ne peut pas confirmer sa pertinence", s["explication_longue"])
        for interdit in ("confirmé", "Photovoltaïque", "photovoltaïque"):
            self.assertNotIn(interdit, s["libelle"] + s["titre"] + s["explication"] + s["explication_longue"], interdit)
        self.assertEqual(str(filtre_surligner(e["intitule"], s["formes"])), e["intitule"])   # rien n'est surligné

    def test_a_confirmer_inchange(self):
        p = {"correspond": True, "criteres": ["a_confirmer"], "mots_trouves": [], "niveau_metier": "a_confirmer", "regle": "lots-v3"}
        self.assertEqual(enrichir_consultation(ligne(profil=p))["signal"]["code"], "a_confirmer")

    def test_cpv_seul_confirme(self):
        p = {"correspond": True, "criteres": ["cpv"], "mots_trouves": [], "cpv_trouves": [{"code": "45431000", "source": "lot 3"}]}
        s = enrichir_consultation(ligne(profil=p))["signal"]
        self.assertEqual((s["code"], s["libelle"], s["cpv"]), ("confirme", "CPV 45431000 confirmé", ["45431000"]))

    def test_non_retenu_aucun_signal(self):
        p = {"correspond": False, "criteres": [], "raisons_rejet": ["aucun mot-clé"]}
        s = enrichir_consultation(ligne(profil=p, retenu=False))["signal"]
        self.assertEqual((s["code"], s["libelle"]), ("aucun", ""))

    def test_correspondance_tolerante_surligne_le_jeton_reel(self):
        """« faïences≈falences » : le badge nomme le terme du profil, le surlignage vise la forme réellement présente."""
        p = {"correspond": True, "criteres": ["mots_cles"], "mots_trouves": ["faïences≈falences"], "mots_fuzzy": ["faïences"]}
        s = enrichir_consultation(ligne(intitule="Lot 9 falences et chapes", profil=p))["signal"]
        self.assertEqual((s["code"], s["termes"]), ("confirme", ["faïences"]))
        self.assertIn('<mark class="signal">falences</mark>', str(filtre_surligner("Lot 9 falences et chapes", s["formes"])))


class TestSurlignage(unittest.TestCase):
    def test_mots_entiers_casse_accents_pluriel(self):
        self.assertEqual(plages("Lot 15 PHOTOVOLTAÏQUE", ["photovoltaïque"]), [(7, 21)])
        self.assertEqual(plages("Panneaux Photovoltaïques", ["photovoltaïque"]), [(9, 24)])
        self.assertEqual(plages("Fourniture de PANNEAUX SOLAIRES", ["panneaux solaires"]), [(14, 31)])      # terme composé
        self.assertEqual(plages("groupe scolaire", ["solaire"]), [])                                        # jamais une sous-chaîne
        self.assertEqual(plages("isolation des combles", ["sol"]), [])
        self.assertEqual(plages("", ["photovoltaïque"]), [])
        self.assertEqual(plages("photovoltaïque", []), [])

    def test_plusieurs_occurrences_et_chevauchement(self):
        t = "Photovoltaïque en toiture et photovoltaïque au sol"
        self.assertEqual(len(plages(t, ["photovoltaïque"])), 2)
        self.assertEqual(plages("panneaux solaires", ["panneaux solaires", "solaire"]), [(0, 17)])           # fusionnées

    def test_e_echappement_html_et_xss(self):
        rendu = str(filtre_surligner('<img src=x onerror=alert(1)> photovoltaïque & "co"', ["photovoltaïque"]))
        # le texte de la plateforme reste du TEXTE : ses chevrons et son esperluette sont échappés, il ne peut plus former de balise
        self.assertNotIn("<img", rendu); self.assertIn("&lt;img", rendu); self.assertIn("&gt;", rendu); self.assertIn("&amp;", rendu)
        self.assertNotIn('"', rendu.replace('<mark class="signal">', "").replace("</mark>", ""))
        balises = re.findall(r"</?[a-zA-Z][^>]*>", rendu)
        self.assertEqual(balises, ['<mark class="signal">', "</mark>"])      # seules NOS balises sont présentes
        # une plateforme qui renverrait <mark> ne peut pas injecter de balise
        self.assertNotIn("<mark class=\"x\"", str(filtre_surligner('<mark class="x">a</mark> photovoltaïque', ["photovoltaïque"])))
        self.assertEqual(str(filtre_surligner(None, ["x"])), "")
        self.assertEqual(str(filtre_surligner("a & b", [])), "a &amp; b")

    def test_decouper_preserve_le_texte(self):
        t = "Lot 15 PHOTOVOLTAÏQUE — toiture"
        self.assertEqual("".join(m for m, _ in decouper(t, ["photovoltaïque"])), t)
        self.assertEqual([m for m, marque in decouper(t, ["photovoltaïque"]) if marque], ["PHOTOVOLTAÏQUE"])


@unittest.skipIf(TestClient is None, "fastapi / httpx non installés")
class TestAffichageWeb(unittest.TestCase):
    """Rendu réel des pages, avec les DEUX profils du projet (généricité) — bases temporaires, aucune donnée réelle touchée."""

    def setUp(self):
        from ao_app.web.app import creer_app
        self.cfg = config_temporaire()
        self.central = Central(self.cfg.central)
        self.ent_a, _ = compte_test(self.cfg, "a@test.invalid", MDP, "admin_site", "Entreprise carrelage (test)")
        self.ent_h, _ = compte_test(self.cfg, "h@test.invalid", MDP, "gerant", "Entreprise solaire (test)")
        self.central.definir_profil(self.ent_a, "carrelage-faiences-sols-chapes")
        self.central.definir_profil(self.ent_h, "photovoltaique-solaire")
        self.db_h = Path(self.cfg.racine) / "donnees" / "entreprises" / str(self.ent_h) / "ao.sqlite"
        self.central.definir_base_metier(self.ent_h, f"donnees/entreprises/{self.ent_h}/ao.sqlite")
        self.app = creer_app(self.cfg, Orchestrateur(self.cfg))
        from ao_app.persistance import ouvrir_app
        for db, lignes in ((self.cfg.db, self.lignes_carrelage()), (self.db_h, self.lignes_solaire())):
            cnx = ouvrir_app(db)
            cnx.execute("INSERT OR IGNORE INTO plateformes(code) VALUES ('emp')")
            for l in lignes:
                cnx.execute("INSERT INTO consultations(cle, plateforme, id_plateforme, org, intitule, etat, etat_depuis, premiere_detection_le, "
                            "derniere_observation_le, version_courante, profil_correspond, profil_detail_json, donnees_json) "
                            "VALUES (?,?,?,?,?,'active','t','t','t',1,?,?,?)",
                            (l["cle"], l["plateforme"], l["cle"].split(":")[1], "o", l["intitule"], l["profil_correspond"],
                             l["profil_detail_json"], l["donnees_json"]))
            cnx.commit(); cnx.close()

    @staticmethod
    def lignes_solaire():
        confirme = {"correspond": True, "criteres": ["mots_cles"], "mots_trouves": ["photovoltaïque"], "mots_forts_trouves": ["photovoltaïque"],
                    "lots_correspondants": ["15 PHOTOVOLTAÏQUE"], "detail_lots_connu": True, "regle": "lots-v3"}
        serveur = {"correspond": True, "criteres": ["recherche_serveur"], "mots_trouves": [], "niveau": "candidat_incomplet", "regle": "lots-v3"}
        return [ligne("emp:1:o", "Centrale photovoltaïque en toiture", lots=[{"numero": 15, "intitule": "15 PHOTOVOLTAÏQUE", "cpv": []}], profil=confirme),
                ligne("emp:2:o", "Tp 2026- multi-lots -- travaux en sites occupes", profil=serveur)]

    @staticmethod
    def lignes_carrelage():
        confirme = {"correspond": True, "criteres": ["mots_cles"], "mots_trouves": ["carrelage"], "mots_forts_trouves": ["carrelage"],
                    "lots_correspondants": ["Lot 9 carrelage faïence"], "detail_lots_connu": True, "regle": "lots-v3"}
        return [ligne("emp:10:o", "Réfection des sols — lot carrelage", lots=[{"numero": 9, "intitule": "Lot 9 carrelage faïence", "cpv": []}], profil=confirme)]

    def client(self, email):
        c = TestClient(self.app)
        c.__enter__(); self.addCleanup(c.__exit__, None, None, None)
        r = c.get("/connexion")
        r = c.post("/connexion", data={"email": email, "mot_de_passe": MDP, "csrf": csrf_de(r.text), "suivant": "/"}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        return c

    def test_liste_distingue_les_deux_cas(self):
        html = self.client("h@test.invalid").get("/ao?etat=tous").text
        self.assertIn("✓ Photovoltaïque confirmé", html)
        self.assertIn("? À vérifier — recherche plateforme", html)
        self.assertIn('<mark class="signal">photovoltaïque</mark>', html)            # intitulé de l'AO confirmé
        self.assertIn('<mark class="signal">PHOTOVOLTAÏQUE</mark>', html)            # lot pertinent
        self.assertIn("détail des lots non disponible", html)
        bloc_serveur = html.split("Tp 2026")[1][:1200]                                # la ligne « serveur seul »
        self.assertNotIn("confirmé", bloc_serveur)
        self.assertNotIn("<mark", bloc_serveur)

    def test_fiche_serveur_seul_explique_sans_faux_positif(self):
        html = self.client("h@test.invalid").get("/ao/emp:2:o").text
        self.assertIn("À vérifier — recherche plateforme", html)
        self.assertIn("Aucun dans les données disponibles", html)
        self.assertIn("Détail des lots non disponible", html)
        self.assertIn("ne peut pas confirmer sa pertinence", html)
        self.assertNotIn("confirmé", html.split("Historique")[0].replace("À confirmer", ""))
        self.assertNotIn("<mark", html)
        # D : les mots de recherche sont présentés comme tels, jamais comme des mots détectés
        self.assertIn("Mot(s) utilisé(s) pour la recherche", html)
        self.assertIn("ce ne sont pas des mots détectés dans cet AO", html)
        bloc = html.split("Mot(s) utilisé(s) pour la recherche")[1][:400]
        self.assertIn("solaire, photovoltaïque", bloc)
        detectes = html.split("Mots détectés")[1][:200]
        self.assertNotIn("photovoltaïque", detectes)                                   # « Mots détectés » reste vide

    def test_fiche_confirmee_met_le_terme_en_evidence(self):
        html = self.client("h@test.invalid").get("/ao/emp:1:o").text
        self.assertIn("✓ Photovoltaïque confirmé", html)
        self.assertIn('<mark class="signal">photovoltaïque</mark>', html)
        self.assertIn('<mark class="signal">PHOTOVOLTAÏQUE</mark>', html)
        self.assertIn("1 lot(s) connu(s)", html)

    def test_f_generique_selon_le_profil_de_l_entreprise(self):
        """Même code, autre métier : le badge et le surlignage suivent le profil de l'entreprise (rien n'est codé en dur)."""
        html = self.client("a@test.invalid").get("/ao?etat=tous").text
        self.assertIn("✓ Carrelage confirmé", html)
        self.assertNotIn("Photovoltaïque", html)
        self.assertIn('<mark class="signal">carrelage</mark>', html)
        for gabarit in ("ao_liste.html", "ao_fiche.html"):
            source = (RACINE / "src" / "ao_app" / "web" / "templates" / gabarit).read_text(encoding="utf-8").lower()
            for mot in ("photovolta", "carrelage", "solaire", "faïence", "chape"):
                self.assertNotIn(mot, source, f"{mot} codé en dur dans {gabarit}")

    def test_g_profils_reels_intacts(self):
        self.assertEqual(json.loads(PILOTE_REEL.read_text(encoding="utf-8"))["code"], "carrelage-faiences-sols-chapes")
        self.assertEqual(json.loads(HELIOS_REEL.read_text(encoding="utf-8"))["mots_forts"],
                         ["photovoltaïque", "panneau solaire", "panneaux solaires"])


class TestAucuneInfluenceSurLaQualification(unittest.TestCase):
    """H : l'affichage ne change ni la décision, ni le niveau, ni les champs du moteur."""

    def test_enrichissement_ne_touche_pas_le_detail_de_profil(self):
        p = {"correspond": True, "criteres": ["recherche_serveur"], "mots_trouves": [], "niveau": "candidat_incomplet"}
        avant = json.dumps(p, sort_keys=True)
        l = ligne(profil=p)
        e = enrichir_consultation(l)
        self.assertEqual(json.dumps(e["profil"], sort_keys=True), avant)
        self.assertEqual(json.loads(l["profil_detail_json"]), p)         # ligne d'origine inchangée
        self.assertTrue(e["retenu"])                                      # décision inchangée
        self.assertEqual(e["niveau"], "candidat_incomplet")
        self.assertEqual(e["raison"], "serveur seul")

    def test_signal_est_une_lecture_seule(self):
        p = {"correspond": True, "criteres": ["mots_cles"], "mots_trouves": ["photovoltaïque"]}
        copie = json.loads(json.dumps(p))
        signal(p, True, {"lots": []})
        self.assertEqual(p, copie)
        self.assertEqual(termes_confirmes({}), [])


if __name__ == "__main__":
    unittest.main()
