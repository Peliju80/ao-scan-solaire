"""Améliorations de l'interface (21/09/2026) — HORS LIGNE : regroupement visuel des doublons, export Excel de la vue courante,
fiche dans un nouvel onglet, exclusion « accord-cadre » (futurs résultats seulement), notes + couleur (échappées), décisions
À répondre / Déposé (exclusives avec N/A, Téléchargé indépendant), filtre « AURA hors 69 », onglet Marchés uniques, migration v5
additive (N/A et Téléchargé conservés), isolation par entreprise, CSRF / permissions. Connecteurs simulés, bases temporaires."""
from __future__ import annotations

import io
import re
import sqlite3
import unittest
from dataclasses import replace
from datetime import date

try:
    from fastapi.testclient import TestClient
except ImportError:                      # pragma: no cover
    TestClient = None
try:
    import openpyxl
except ImportError:                      # pragma: no cover
    openpyxl = None

from ao_app.persistance import VERSION_SCHEMA, ouvrir_app
from ao_app.persistance.migrations import MIGRATIONS, colonnes, migrer, version
from ao_app.services.catalogue import AURA_HORS_69, ONGLETS, Catalogue, Filtres, regrouper_doublons
from ao_app.services.export_excel import construire_xlsx, nom_fichier
from ao_app.services.orchestrateur import Orchestrateur
from ao_collecte.connecteurs.ain import charger_profil_pilote
from ao_collecte.profil_metier import ProfilMetier
from ao_collecte.suivi.base import ouvrir as ouvrir_moteur

from .util_app import (LIMITE_LOIN, LIMITE_PASSEE, compte_test, config_temporaire, consultation, descripteur_simule, jeu_standard,
                       resultat)

PROFIL = "carrelage-faiences-sols-chapes"
ISO_LOIN = LIMITE_LOIN[:10]                                   # échéance par défaut du jeu d'essai, « AAAA-MM-JJ » (export Excel)
FR_LOIN = "/".join(reversed(ISO_LOIN.split("-")))             # la même, en « JJ/MM/AAAA » (format affiché dans le tableau)
CLE = "ain:1:org"                       # « Construction école — lot carrelage » (retenu, en cours)
CLE_2 = "place:10:x7c"                  # « Rénovation gymnase » (retenu) — doublon possible avec emp:200 et ain:5 (même titre + date)
CLE_D1 = "emp:200:org"
CLE_D2 = "ain:5:org"
CLE_UNIQUE = "ain:4:org"                # marché unique (nb_lots = 0)
CLE_69 = "place:12:x7c"
CLE_38 = "place:13:x7c"
CLE_FR = "place:14:x7c"


def csrf_de(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def jeu_interface() -> dict:
    jeu = jeu_standard()
    jeu["ain"] += [consultation("ain", 4, "Réfection carrelage salle polyvalente", lots=[]),                      # nb_lots = 0 → marché unique
                   consultation("ain", 5, "Rénovation gymnase", lots=["Carrelage"])]                              # doublon de place:10
    jeu["place"] += [consultation("place", 12, "Carrelage lycée", lots=["Carrelage"], lieux=["69"], org="x7c"),
                     consultation("place", 13, "Carrelage collège", lots=["Carrelage"], lieux=["38"], org="x7c"),
                     consultation("place", 14, "Carrelage national", lots=["Carrelage"], lieux=["FR"], org="x7c")]
    jeu["emp"] += [consultation("emp", 200, "Rénovation gymnase", lots=["Carrelage"])]                            # doublon de place:10
    return jeu


class Base(unittest.TestCase):
    def setUp(self):
        self.cfg = config_temporaire()
        self.jeu = jeu_interface()
        self.desc = {code: descripteur_simule(code, (lambda c: (lambda p, cl, s: resultat(c, self.jeu[c])))(code)) for code in self.jeu}
        self.cfg.ordre_plateformes = list(self.desc)
        self.orch = Orchestrateur(self.cfg, self.desc)
        self.orch.lancer(PROFIL, attendre=True)
        self.cat = Catalogue(self.cfg)

    def rescan(self):
        self.orch.lancer(PROFIL, attendre=True)

    def cles(self, onglet="actifs", **f):
        return [e["cle"] for e in self.cat.lister(Filtres(etat=onglet, **f))["resultats"]]

    def compteurs_base(self) -> dict:
        cnx = sqlite3.connect(self.cfg.db)
        try:
            return {t: cnx.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                    for t in ("consultations", "versions", "scans", "campagnes", "observations", "avis_utilisateur", "telechargements_dce", "suppressions")}
        finally:
            cnx.close()


# ---------------------------------------------------------------------------------------------------------------------
class TestDoublons(Base):
    def test_regroupement_consecutif_sans_fusion(self):
        avant = self.compteurs_base()
        res = self.cat.lister(Filtres(etat="tous", tri="acheteur"))["resultats"]
        groupes = {e["cle"]: e["groupe_doublon"] for e in res}
        self.assertEqual(groupes[CLE_2], 1)                                       # premier groupe rencontré
        self.assertEqual(groupes[CLE_2], groupes[CLE_D1]); self.assertEqual(groupes[CLE_2], groupes[CLE_D2])
        self.assertIsNone(groupes[CLE])                                           # pas de doublon → pas de groupe
        positions = [i for i, e in enumerate(res) if e["groupe_doublon"] == 1]
        self.assertEqual(positions, list(range(positions[0], positions[0] + 3)))  # consécutifs
        self.assertEqual({e["cle"] for e in res}, set(groupes))                   # aucune ligne perdue
        self.assertEqual(len(res), len({e["cle"] for e in res}))                  # aucune ligne dupliquée
        self.assertEqual(self.compteurs_base(), avant)                            # rien fusionné, rien supprimé, rien modifié
        self.assertEqual(self.cat.lister(Filtres(etat="tous"))["nb_groupes_doublons"], 1)
        # motif inchangé : même intitulé et même date limite, autres plateformes
        e2 = next(e for e in res if e["cle"] == CLE_2)
        self.assertEqual({d["motif"] for d in e2["doublons"]}, {"même intitulé et même date limite"})
        self.assertEqual(e2["doublons_plateformes"], ["Ain", "e-marchespublics"])

    def test_partenaire_hors_vue_sans_groupe(self):
        res = self.cat.lister(Filtres(etat="tous", plateforme="place"))["resultats"]
        e2 = next(e for e in res if e["cle"] == CLE_2)
        self.assertTrue(e2["doublons"]); self.assertIsNone(e2["groupe_doublon"])   # partenaires filtrés : surligné mais pas de groupe

    def test_regrouper_doublons_pur(self):
        a = {"cle": "a", "doublons": [{"cle": "c"}]}; b = {"cle": "b", "doublons": []}; c = {"cle": "c", "doublons": [{"cle": "a"}, {"cle": "d"}]}
        d = {"cle": "d", "doublons": [{"cle": "c"}]}; e = {"cle": "e", "doublons": [{"cle": "zzz"}]}
        out = regrouper_doublons([a, b, c, d, e])
        self.assertEqual([x["cle"] for x in out], ["a", "c", "d", "b", "e"])       # groupe {a,c,d} consécutif à la place de a ; e sans groupe
        self.assertEqual([x["groupe_doublon"] for x in out], [1, 1, 1, None, None])
        self.assertEqual(regrouper_doublons([]), [])


# ---------------------------------------------------------------------------------------------------------------------
class TestExclusionAccordCadre(unittest.TestCase):
    def setUp(self):
        self.profil = charger_profil_pilote()

    def test_profil_pilote_exclut_accord_cadre(self):
        self.assertEqual(self.profil.exclusions, ["accord-cadre"])
        for titre in ("ACCORDS-CADRES TRAVAUX 2027-2030 POUR LE CENTRE HOSPITALIER", "Accord cadre de travaux de carrelage", "accords-cadre carrelage",
                      "Accord-Cadre", "ACCORD CADRE"):
            self.assertEqual(self.profil.chercher_exclusions(titre), ["accord-cadre"], titre)
        for titre in ("Accord de carrelage", "Cadre de vie — carrelage", "cadre accord", "Encadrement des accords", "", None):
            self.assertEqual(self.profil.chercher_exclusions(titre), [], titre)

    def test_jamais_retenu_meme_par_la_recherche_serveur(self):
        c = consultation("place", 900, "ACCORDS-CADRES TRAVAUX — lot carrelage", lots=["Carrelage faïence"], cpv=["45431000"], org="x7c")
        r = self.profil.appliquer(c, recherche_serveur=True)
        self.assertFalse(r["correspond"])
        self.assertEqual(r["exclusions"], ["accord-cadre"])
        self.assertIn("exclusion : accord-cadre", r["raisons_rejet"])
        self.assertIn("mots_cles", r["criteres"])                                  # le diagnostic garde ce qui avait matché
        # dans l'objet seulement
        c2 = consultation("place", 901, "Travaux de carrelage", lots=["Carrelage"], org="x7c"); c2.objet = "Accord-cadre à bons de commande"
        self.assertFalse(self.profil.appliquer(c2)["correspond"])
        # lots non concernés par la règle (intitulé / objet uniquement)
        c3 = consultation("place", 902, "Travaux de carrelage", lots=["Accord-cadre carrelage"], org="x7c")
        self.assertTrue(self.profil.appliquer(c3)["correspond"])

    def test_profil_sans_exclusion_inchange(self):
        p = replace(self.profil, exclusions=[])
        self.assertTrue(p.appliquer(consultation("ain", 1, "ACCORD-CADRE carrelage", lots=["Carrelage"]))["correspond"])


class TestExclusionCollecte(Base):
    def test_futur_resultat_non_retenu_et_historique_conserve(self):
        # 1. un AO « accord-cadre » retenu AVANT la règle (profil sans exclusion) : présent en base, retenu
        sans_regle = replace(charger_profil_pilote(), exclusions=[])
        ancien = consultation("ain", 50, "Accord-cadre de travaux de carrelage", lots=["Carrelage"])
        self.jeu["ain"].append(ancien)
        self.desc["ain"] = descripteur_simule("ain", lambda p, cl, s: resultat("ain", self.jeu["ain"], profil=sans_regle))
        self.orch = Orchestrateur(self.cfg, self.desc); self.orch.lancer(PROFIL, attendre=True)
        self.assertIn("ain:50:org", self.cles("tous"))
        avant = self.compteurs_base()
        # 2. la règle est en place (profil pilote) : nouveau résultat « accord-cadre » → jamais retenu ; l'ancien garde son classement
        self.jeu["ain"].append(consultation("ain", 51, "ACCORDS-CADRES TRAVAUX — carrelage", lots=["Carrelage"]))
        self.desc["ain"] = descripteur_simule("ain", lambda p, cl, s: resultat("ain", self.jeu["ain"]))
        self.orch = Orchestrateur(self.cfg, self.desc); self.orch.lancer(PROFIL, attendre=True)
        cles_tous = self.cles("tous")
        self.assertIn("ain:50:org", cles_tous)                                     # classement conservé
        self.assertNotIn("ain:51:org", cles_tous)                                  # futur résultat non retenu
        self.assertIn("ain:51:org", self.cles("tous", inclure_non_retenus=True))   # mais conservé pour le diagnostic (jamais supprimé)
        cnx = sqlite3.connect(self.cfg.db); cnx.row_factory = sqlite3.Row
        l50 = cnx.execute("SELECT profil_correspond, profil_detail_json FROM consultations WHERE cle='ain:50:org'").fetchone()
        l51 = cnx.execute("SELECT profil_correspond, profil_detail_json FROM consultations WHERE cle='ain:51:org'").fetchone()
        cnx.close()
        self.assertEqual((l50["profil_correspond"], l51["profil_correspond"]), (1, 0))
        self.assertIn("exclusion_ignoree", l50["profil_detail_json"])
        self.assertIn("exclusion : accord-cadre", l51["profil_detail_json"])
        apres = self.compteurs_base()
        self.assertEqual(apres["consultations"], avant["consultations"] + 1)      # +1 (le nouveau), aucun AO supprimé
        self.assertEqual(apres["suppressions"], avant["suppressions"])


# ---------------------------------------------------------------------------------------------------------------------
class TestDecisionsEtNotes(Base):
    def test_a_repondre_et_depose_definir_retirer(self):
        self.assertTrue(self.cat.definir_decision(CLE, "a_repondre", utilisateur_id=1, entreprise_id=1))
        m = self.cat.marques(CLE)
        self.assertEqual((m["a_repondre"], m["depose"], m["na"], m["decision"]), (True, False, False, "a_repondre"))
        self.assertIn(CLE, self.cles("a_repondre")); self.assertIn(CLE, self.cles("actifs"))          # à répondre reste à traiter
        self.assertTrue(self.cat.definir_decision(CLE, "depose"))                                      # remplace « à répondre »
        m = self.cat.marques(CLE)
        self.assertEqual((m["a_repondre"], m["depose"]), (False, True))
        self.assertIn(CLE, self.cles("deposes")); self.assertNotIn(CLE, self.cles("actifs")); self.assertNotIn(CLE, self.cles("nouveaux"))
        self.assertIn(CLE, self.cles("tous"))
        self.assertFalse(self.cat.retirer_decision(CLE, "a_repondre"))                                 # pas la décision en place : rien effacé
        self.assertTrue(self.cat.marques(CLE)["depose"])
        self.assertTrue(self.cat.retirer_decision(CLE, "depose")); self.assertFalse(self.cat.retirer_decision(CLE, "depose"))
        self.assertIsNone(self.cat.marques(CLE)["decision"])
        with self.assertRaises(ValueError):
            self.cat.definir_decision(CLE, "supprimer")
        self.assertFalse(self.cat.definir_decision("ain:999:org", "depose"))

    def test_na_et_telecharge_existants_conserves(self):
        self.cat.definir_na(CLE_2); self.cat.definir_telecharge(CLE_2)
        self.cat.definir_decision(CLE, "depose")                                                       # une autre décision, un autre AO
        self.rescan()
        m2 = self.cat.marques(CLE_2)
        self.assertEqual((m2["na"], m2["telecharge"], m2["decision"]), (True, True, "na"))
        self.assertIn(CLE_2, self.cles("na")); self.assertIn(CLE_2, self.cles("telecharges"))
        # Téléchargé est indépendant de la décision : déposé + téléchargé coexistent
        self.cat.definir_telecharge(CLE)
        self.assertEqual((self.cat.marques(CLE)["depose"], self.cat.marques(CLE)["telecharge"]), (True, True))
        self.assertIn(CLE, self.cles("modifies") + self.cles("deposes"))
        compteurs = self.cat.lister(Filtres())["compteurs"]
        self.assertEqual((compteurs["na"], compteurs["deposes"], compteurs["telecharges"], compteurs["a_repondre"]), (1, 1, 2, 0))
        self.assertEqual(set(compteurs), set(ONGLETS))

    def test_note_persistante_couleur_et_suppression(self):
        self.assertIsNone(self.cat.definir_note("ain:999:org", "x", "jaune"))
        n = self.cat.definir_note(CLE, "  Appeler l'acheteur lundi  ", "jaune", utilisateur_id=1, entreprise_id=1)
        self.assertEqual((n["texte"], n["couleur"]), ("Appeler l'acheteur lundi", "jaune")); self.assertTrue(n["mis_a_jour_le"])
        cat2 = Catalogue(self.cfg)                                                                     # relecture en base
        self.assertEqual((cat2.note(CLE)["texte"], cat2.note(CLE)["couleur"]), ("Appeler l'acheteur lundi", "jaune"))
        e = next(x for x in cat2.lister(Filtres(etat="tous"))["resultats"] if x["cle"] == CLE)
        self.assertEqual((e["note"], e["note_couleur"]), ("Appeler l'acheteur lundi", "jaune"))
        self.rescan()                                                                                  # jamais écrasée par un scan
        self.assertEqual(self.cat.note(CLE)["texte"], "Appeler l'acheteur lundi")
        n = self.cat.definir_note(CLE, "modifiée", "violet")                                           # couleur hors liste → aucune
        self.assertEqual((n["texte"], n["couleur"]), ("modifiée", ""))
        n = self.cat.definir_note(CLE, "", "rouge")                                                    # couleur seule : conservée
        self.assertEqual((n["texte"], n["couleur"]), ("", "rouge"))
        self.assertEqual(self.cat.definir_note(CLE, "", "")["couleur"], "")                            # vide + aucune couleur = supprimée
        self.assertIsNone(self.cat.note(CLE)["mis_a_jour_le"])
        self.cat.definir_note(CLE, "x" * 5000, "bleu")
        self.assertEqual(len(self.cat.note(CLE)["texte"]), 4000)
        self.assertTrue(self.cat.supprimer_note(CLE)); self.assertFalse(self.cat.supprimer_note(CLE))
        cnx = sqlite3.connect(self.cfg.db)
        d = cnx.execute("SELECT utilisateur_id, entreprise_id FROM notes_ao WHERE cle=?", (CLE_2,)).fetchone()
        self.assertIsNone(d)
        self.cat.definir_note(CLE_2, "note 2", "vert", utilisateur_id=7, entreprise_id=3)
        self.assertEqual(tuple(cnx.execute("SELECT utilisateur_id, entreprise_id FROM notes_ao WHERE cle=?", (CLE_2,)).fetchone()), (7, 3))
        cnx.close()

    def test_suppression_ao_nettoie_la_note(self):
        cle_close = "ain:3:org"
        self.cat.definir_note(cle_close, "à jeter", "rouge")
        self.assertEqual(self.cat.supprimer([cle_close])["nombre"], 1)
        self.assertIsNone(self.cat.note(cle_close)["mis_a_jour_le"])

    def test_isolation_entreprise_par_base(self):
        """Modèle G2 : une base métier par entreprise — les notes / décisions d'une entreprise n'existent pas dans la base d'une autre."""
        self.cat.definir_note(CLE, "confidentiel entreprise 1", "bleu", entreprise_id=1)
        self.cat.definir_decision(CLE, "a_repondre", entreprise_id=1)
        cfg2 = config_temporaire()
        cfg2.ordre_plateformes = list(self.desc)
        Orchestrateur(cfg2, self.desc).lancer(PROFIL, attendre=True)                                   # mêmes AO collectés pour l'entreprise 2
        cat2 = Catalogue(cfg2)
        self.assertEqual(cat2.note(CLE)["texte"], "")
        self.assertIsNone(cat2.marques(CLE)["decision"])
        self.assertEqual(self.cat.note(CLE)["texte"], "confidentiel entreprise 1")


# ---------------------------------------------------------------------------------------------------------------------
class TestFiltresEtOnglets(Base):
    def test_filtre_aura_hors_69(self):
        self.assertEqual(self.cat.zone_hors_69, ["01", "03", "07", "15", "26", "38", "42", "43", "63", "73", "74"])
        cles = self.cles("tous", departement=AURA_HORS_69)
        self.assertIn(CLE_38, cles); self.assertIn(CLE, cles)                                          # 38 et 01
        self.assertNotIn(CLE_69, cles); self.assertNotIn(CLE_FR, cles)                                 # 69 exclu ; « FR » non explicite
        self.assertIn(CLE_69, self.cles("tous", departement="69")); self.assertIn(CLE_69, self.cles("tous"))
        self.assertFalse(self.cat.marques(CLE_69, Filtres(etat="tous", departement=AURA_HORS_69))["dans_vue"])
        self.assertTrue(self.cat.marques(CLE_38, Filtres(etat="tous", departement=AURA_HORS_69))["dans_vue"])
        f = Filtres.depuis_requete({"etat": "tous", "departement": "aura_hors_69"})
        self.assertEqual(f.departement, AURA_HORS_69)

    def test_onglet_marches_uniques(self):
        cles = self.cles("marches_uniques")
        self.assertEqual(cles, [CLE_UNIQUE])                                                           # nb_lots == 0 explicite seulement
        self.assertIn(CLE_UNIQUE, self.cles("tous")); self.assertIn(CLE_UNIQUE, self.cles("actifs"))  # vue, pas une exclusion
        e = next(x for x in self.cat.lister(Filtres(etat="tous"))["resultats"] if x["cle"] == CLE_UNIQUE)
        self.assertTrue(e["marche_unique"]); self.assertEqual(e["nb_lots"], 0)
        self.assertFalse(next(x for x in self.cat.lister(Filtres(etat="tous"))["resultats"] if x["cle"] == CLE)["marche_unique"])
        # nb_lots inconnu (None) : jamais déduit « marché unique »
        cnx = sqlite3.connect(self.cfg.db)
        cnx.execute("UPDATE consultations SET donnees_json = json_set(donnees_json, '$.nb_lots', json('null')) WHERE cle=?", (CLE_UNIQUE,)); cnx.commit(); cnx.close()
        self.assertEqual(self.cles("marches_uniques"), [])
        self.assertTrue(self.cat.marques(CLE_UNIQUE, Filtres(etat="tous"))["dans_vue"])


# ---------------------------------------------------------------------------------------------------------------------
class TestMigrationV5(unittest.TestCase):
    def test_v4_vers_v5_additive_conserve_na_et_telecharge(self):
        cfg = config_temporaire()
        cfg.db.parent.mkdir(parents=True, exist_ok=True)
        cnx = ouvrir_moteur(cfg.db)
        for num, fonction in MIGRATIONS:
            if num <= 4:
                fonction(cnx)
        cnx.execute("PRAGMA user_version = 4")
        cnx.execute("INSERT OR IGNORE INTO plateformes(code, nom, base_url) VALUES ('ain','Ain','https://exemple.invalid')")
        cnx.execute("INSERT INTO consultations(cle, plateforme, id_plateforme, org, intitule, etat, etat_depuis, premiere_detection_le, derniere_observation_le, "
                    "version_courante, sources_json, profil_correspond, profil_detail_json, donnees_json) VALUES ('ain:1:o','ain','1','o','x','active','t','t','t',1,'[]',1,'{}','{}')")
        cnx.execute("INSERT INTO avis_utilisateur(cle, statut, defini_le, utilisateur_id) VALUES ('ain:1:o','na','t',1)")
        cnx.execute("INSERT INTO telechargements_dce(cle, etat, version_consultation, mis_a_jour_le) VALUES ('ain:1:o','telecharge',1,'t')")
        cnx.commit(); cnx.close()
        cnx = ouvrir_app(cfg.db)                                                                       # applique v5
        self.assertEqual(version(cnx), VERSION_SCHEMA); self.assertGreaterEqual(VERSION_SCHEMA, 5)
        self.assertEqual(colonnes(cnx, "notes_ao"), {"cle", "texte", "couleur", "mis_a_jour_le", "utilisateur_id", "entreprise_id"})
        self.assertEqual(cnx.execute("SELECT statut FROM avis_utilisateur WHERE cle='ain:1:o'").fetchone()[0], "na")
        self.assertEqual(cnx.execute("SELECT etat FROM telechargements_dce WHERE cle='ain:1:o'").fetchone()[0], "telecharge")
        self.assertEqual(cnx.execute("SELECT count(*) FROM consultations").fetchone()[0], 1)
        self.assertEqual(migrer(cnx), [])                                                              # idempotente
        self.assertEqual(cnx.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        cnx.close()
        cat = Catalogue(cfg)
        m = cat.marques("ain:1:o")
        self.assertEqual((m["na"], m["telecharge"], m["note"]), (True, True, ""))


# ---------------------------------------------------------------------------------------------------------------------
@unittest.skipIf(openpyxl is None, "openpyxl absent")
class TestExportExcel(Base):
    def lire(self, contenu: bytes):
        wb = openpyxl.load_workbook(io.BytesIO(contenu), read_only=True)
        ws = wb.active
        lignes = [list(r) for r in ws.iter_rows(values_only=True)]
        return ws.title, lignes[0], lignes[1:]

    def test_export_par_onglet_et_filtres(self):
        self.cat.definir_telecharge(CLE); self.cat.definir_telecharge(CLE_38); self.cat.definir_na(CLE_2)
        self.cat.definir_note(CLE, "=SOMME(A1)", "jaune")                                              # texte piégeux : jamais une formule
        for onglet in ("telecharges", "na", "actifs", "tous", "marches_uniques"):
            f = Filtres(etat=onglet)
            contenu, nom = construire_xlsx(self.cat, f, jour=date(2026, 9, 21))
            self.assertEqual(nom, f"AO-SCAN_{onglet}_2026-09-21.xlsx")
            titre, entete, lignes = self.lire(contenu)
            self.assertEqual(entete[:4], ["Statut", "Décision", "Téléchargé", "Objet"]); self.assertIn("URL de l'AO", entete); self.assertIn("Commentaire / note", entete)
            self.assertEqual([l[-1] for l in lignes], self.cles(onglet))                                # exactement la vue, même ordre
        # filtres combinés : onglet Téléchargés + département 38 → une seule ligne
        contenu, _ = construire_xlsx(self.cat, Filtres(etat="telecharges", departement="38"))
        _, entete, lignes = self.lire(contenu)
        self.assertEqual([l[-1] for l in lignes], [CLE_38])
        contenu, _ = construire_xlsx(self.cat, Filtres(etat="tous", texte="gymnase", plateforme="place"))
        self.assertEqual([l[-1] for l in self.lire(contenu)[2]], [CLE_2])
        contenu, _ = construire_xlsx(self.cat, Filtres(etat="tous", departement=AURA_HORS_69, jours_min=1000))
        self.assertEqual(self.lire(contenu)[2], [])
        # contenu d'une ligne
        contenu, _ = construire_xlsx(self.cat, Filtres(etat="telecharges"))
        _, entete, lignes = self.lire(contenu)
        l = dict(zip(entete, next(x for x in lignes if x[-1] == CLE)))
        self.assertEqual((l["Téléchargé"], l["Plateforme"], l["Département"], l["Acheteur"], l["Commentaire / note"], l["Couleur note"]),
                         ("oui", "Ain", "01", "Commune test", "=SOMME(A1)", "jaune"))
        self.assertEqual(l["Lots pertinents"], "1 Gros œuvre | 2 Carrelage faïence"); self.assertEqual(l["Date clôture"], ISO_LOIN)       # jeu : CPV fort 45431000 sur chaque lot
        self.assertEqual(l["URL de l'AO"], "https://exemple.invalid/ain/1")
        # doublons : plateformes + groupe ; aucune donnée technique / secret
        contenu, _ = construire_xlsx(self.cat, Filtres(etat="tous"))
        _, entete, lignes = self.lire(contenu)
        l2 = dict(zip(entete, next(x for x in lignes if x[-1] == CLE_2)))
        self.assertEqual((l2["Doublon possible"], l2["Décision"]), ("Ain, e-marchespublics (groupe 1)", "N/A"))
        for interdit in ("profil_detail", "donnees_json", "csrf", "mot de passe", "password", "secret"):
            self.assertNotIn(interdit, " ".join(entete).lower())
        self.assertEqual(nom_fichier(Filtres(etat="inconnu"), date(2026, 1, 2)), "AO-SCAN_tous_2026-01-02.xlsx")


# ---------------------------------------------------------------------------------------------------------------------
@unittest.skipIf(TestClient is None, "fastapi / httpx non installés")
class TestWeb(Base):
    def setUp(self):
        super().setUp()
        from ao_app.web.app import creer_app
        self.entreprise_id, self.utilisateur_id = compte_test(self.cfg, "test@exemple.fr", "motdepasse-test")
        self.app = creer_app(self.cfg, self.orch)

    def client(self, connecte=True):
        c = TestClient(self.app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        if connecte:
            r = c.get("/connexion")
            self.assertEqual(c.post("/connexion", data={"email": "test@exemple.fr", "mot_de_passe": "motdepasse-test", "csrf": csrf_de(r.text), "suivant": "/"}, follow_redirects=False).status_code, 303)
        return c

    def marquer(self, c, cle, statut, action, filtres="?etat=actifs", csrf=None):
        return c.post(f"/api/ao/{cle}/marque", data={"statut": statut, "action": action, "filtres": filtres, "csrf": csrf or csrf_de(c.get("/ao").text)})

    def noter(self, c, cle, texte, couleur, action="enregistrer", csrf=None):
        return c.post(f"/api/ao/{cle}/note", data={"texte": texte, "couleur": couleur, "action": action, "csrf": csrf or csrf_de(c.get("/ao").text)})

    def test_liste_nouvel_onglet_doublons_acheteur_cloture(self):
        c = self.client()
        html = c.get("/ao?etat=tous&tri=acheteur").text
        self.assertIn(f'<a href="/ao/{CLE}" target="_blank" rel="noopener"', html)                     # fiche dans un nouvel onglet
        for onglet in ONGLETS:
            self.assertIn(f'data-onglet="{onglet}"', html)
        self.assertIn('data-onglet="a_repondre"', html); self.assertIn('data-onglet="deposes"', html); self.assertIn('data-onglet="marches_uniques"', html)
        self.assertIn('<option value="aura_hors_69"', html); self.assertIn("AURA hors 69", html)
        self.assertIn('<td class="acheteur">Commune test</td>', html)
        self.assertIn(f'<td class="date cloture"><b>{FR_LOIN}</b><div class="petit discret">', html)    # gras + indication de jours conservée
        self.assertIn('href="/ao/export.xlsx?etat=tous&amp;tri=acheteur"', html)                       # même requête que la vue
        # doublons : trois lignes consécutives du même groupe, surlignées
        lignes = re.findall(r'<tr class="([^"]*)" data-cle="([^"]+)"( data-groupe="(\d+)")?', html)
        groupe = [(cl, g) for cl, cle, _, g in lignes if g]
        self.assertEqual(len(groupe), 3); self.assertTrue(all(g == "1" and "doublon" in cl for cl, g in groupe))
        idx = [i for i, l in enumerate(lignes) if l[3]]
        self.assertEqual(idx, list(range(idx[0], idx[0] + 3)))
        self.assertIn("groupe-debut", lignes[idx[0]][0]); self.assertIn("groupe-suite", lignes[idx[1]][0])
        self.assertIn('<span class="badge doublon"', html); self.assertIn("1 groupe(s) de doublons possibles", html)
        # boutons compacts : 3 décisions + Téléchargé par ligne, tous en « definir »
        self.assertEqual(html.count('data-statut="a_repondre" data-action="definir"'), len(lignes))
        self.assertEqual(html.count('data-statut="depose" data-action="definir"'), len(lignes))
        self.assertIn(f'formaction="/ao/{CLE}/decision/a_repondre"', html)
        self.assertIn('class="badge neutre" title="La plateforme indique un marché non alloti">marché unique</span>', html)
        self.assertIn("Filtre d'affichage <b>AURA hors 69</b>", c.get("/ao?etat=tous&departement=aura_hors_69").text)

    def test_api_decisions_ajax(self):
        c = self.client()
        j = self.marquer(c, CLE, "a_repondre", "definir").json()
        self.assertEqual((j["ok"], j["a_repondre"], j["decision"], j["dans_vue"], j["message"]), (True, True, "a_repondre", True, "AO marqué À répondre."))
        self.assertEqual(j["compteurs"]["a_repondre"], 1)
        j = self.marquer(c, CLE, "depose", "definir").json()                                           # remplace À répondre ; sort d'Actifs
        self.assertEqual((j["depose"], j["a_repondre"], j["dans_vue"], j["compteurs"]["deposes"], j["compteurs"]["a_repondre"]), (True, False, False, 1, 0))
        j = self.marquer(c, CLE, "depose", "definir", filtres="?etat=deposes").json()
        self.assertTrue(j["dans_vue"])
        j = self.marquer(c, CLE, "depose", "retirer", filtres="?etat=deposes").json()
        self.assertEqual((j["ok"], j["depose"], j["dans_vue"], j["message"]), (True, False, False, "Statut Déposé retiré."))
        # N/A existant : intact tant qu'on ne le remplace pas explicitement
        self.marquer(c, CLE_2, "na", "definir")
        self.marquer(c, CLE, "a_repondre", "definir")
        self.assertTrue(self.cat.marques(CLE_2)["na"])
        j = self.marquer(c, CLE_2, "a_repondre", "retirer").json()                                     # retirer une décision absente : rien ne change
        self.assertEqual((j["na"], j["message"]), (True, "Aucun changement."))
        # repli sans JavaScript
        html = c.get("/ao?etat=actifs").text
        r = c.post(f"/ao/{CLE}/decision/depose", data={"csrf": csrf_de(html), "retour": "/ao?etat=actifs"}, follow_redirects=False)
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/ao?etat=actifs"))
        self.assertTrue(self.cat.marques(CLE)["depose"])
        r = c.post(f"/ao/{CLE}/decision/depose/retirer", data={"csrf": csrf_de(html)}, follow_redirects=False)
        self.assertEqual(r.status_code, 303); self.assertIsNone(self.cat.marques(CLE)["decision"])
        c.post(f"/ao/{CLE}/decision/inconnue", data={"csrf": csrf_de(html)}, follow_redirects=False)
        self.assertIsNone(self.cat.marques(CLE)["decision"])
        # la page liste rend la ligne marquée
        self.marquer(c, CLE, "a_repondre", "definir")
        html = c.get("/ao?etat=a_repondre").text
        self.assertIn(f'data-cle="{CLE}"', html); self.assertIn('<span class="badge decision a_repondre">À répondre</span>', html)
        self.assertIn('class="lien-action js-marque actif" data-statut="a_repondre" data-action="retirer" aria-pressed="true"', html)

    def test_api_note_et_echappement(self):
        c = self.client()
        piege = '<script>alert("x")</script> & "note"'
        r = self.noter(c, CLE, piege, "rouge")
        self.assertEqual(r.status_code, 200, r.text)
        j = r.json()
        self.assertEqual((j["ok"], j["texte"], j["couleur"], j["message"]), (True, piege, "rouge", "Note enregistrée."))
        self.assertTrue(j["mis_a_jour_le"])
        fiche = c.get(f"/ao/{CLE}").text
        self.assertNotIn("<script>alert", fiche)
        self.assertIn("&lt;script&gt;alert(&#34;x&#34;)&lt;/script&gt; &amp; &#34;note&#34;", fiche)                # échappé dans le textarea
        self.assertIn('<span class="badge note rouge"', fiche); self.assertIn('value="rouge" checked', fiche)
        self.assertIn('id="form-note" data-cle="', fiche); self.assertIn("Supprimer la note", fiche)
        liste = c.get("/ao?etat=actifs").text
        self.assertNotIn("<script>alert", liste)
        self.assertIn('<span class="note-pastille rouge" title="Note : &lt;script&gt;alert(&#34;x&#34;)&lt;/script&gt; &amp; &#34;note&#34;"></span>', liste)
        j = self.noter(c, CLE, "peu importe", "vert", action="supprimer").json()
        self.assertEqual((j["ok"], j["texte"], j["couleur"], j["message"]), (True, "", "", "Note supprimée."))
        self.assertNotIn("note-pastille", c.get("/ao?etat=actifs").text)
        self.assertEqual(self.noter(c, CLE, "x", "violet").status_code, 400)
        self.assertEqual(self.noter(c, "inconnue:1:x", "x", "").status_code, 404)
        # repli sans JavaScript
        fiche = c.get(f"/ao/{CLE}").text
        r = c.post(f"/ao/{CLE}/note", data={"texte": "sans js", "couleur": "bleu", "csrf": csrf_de(fiche)}, follow_redirects=True)
        self.assertIn("Note enregistrée.", r.text); self.assertEqual(self.cat.note(CLE)["couleur"], "bleu")
        r = c.post(f"/ao/{CLE}/note", data={"action": "supprimer", "csrf": csrf_de(fiche)}, follow_redirects=True)
        self.assertIn("Note supprimée.", r.text)
        # fiche : boutons de décision
        self.assertIn("Marquer À répondre", fiche); self.assertIn("Marquer Déposé", fiche); self.assertIn("Marquer N/A", fiche)

    def test_export_route(self):
        c = self.client()
        self.cat.definir_telecharge(CLE)
        r = c.get("/ao/export.xlsx?etat=telecharges&departement=01")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["content-type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.assertEqual(r.headers["content-disposition"], f'attachment; filename="AO-SCAN_telecharges_{date.today().isoformat()}.xlsx"')
        if openpyxl:
            ws = openpyxl.load_workbook(io.BytesIO(r.content), read_only=True).active
            self.assertEqual([l[-1] for l in list(ws.iter_rows(values_only=True))[1:]], [CLE])
        self.assertEqual(TestClient(self.app).get("/ao/export.xlsx?etat=tous", follow_redirects=False).status_code, 303)   # connexion requise
        self.assertNotIn("session", r.text.lower()[:0])

    def test_csrf_permissions_et_erreurs_neutres(self):
        c = self.client()
        self.assertEqual(self.marquer(c, CLE, "depose", "definir", csrf="faux").status_code, 403)
        self.assertEqual(self.noter(c, CLE, "x", "jaune", csrf="faux").status_code, 403)
        self.assertEqual(self.marquer(c, CLE, "supprimer", "definir").status_code, 400)
        self.assertIsNone(self.cat.marques(CLE)["decision"]); self.assertEqual(self.cat.note(CLE)["texte"], "")
        anonyme = TestClient(self.app)
        self.assertEqual(anonyme.post(f"/api/ao/{CLE}/marque", data={"statut": "depose", "action": "definir", "csrf": "x"}).status_code, 401)
        self.assertEqual(anonyme.post(f"/api/ao/{CLE}/note", data={"texte": "x", "couleur": "", "csrf": "x"}).status_code, 401)
        self.assertEqual(anonyme.post(f"/ao/{CLE}/decision/depose", data={"csrf": "x"}, follow_redirects=False).status_code, 303)
        self.assertIsNone(self.cat.marques(CLE)["decision"])
        # la note appartient à l'entreprise de la session (jamais un champ du formulaire)
        self.noter(c, CLE, "n", "jaune")
        cnx = sqlite3.connect(self.cfg.db)
        ent = cnx.execute("SELECT entreprise_id, utilisateur_id FROM notes_ao WHERE cle=?", (CLE,)).fetchone()
        cnx.close()
        self.assertEqual(tuple(ent), (self.entreprise_id, self.utilisateur_id))
        for r in (self.marquer(c, CLE, "depose", "definir", csrf="faux"), self.noter(c, CLE, "x", "violet")):
            self.assertNotIn("Traceback", r.text); self.assertNotIn("sqlite", r.text.lower())

    def test_app_js_couvre_notes_et_decisions(self):
        js = self.client(connecte=False).get("/static/app.js").text
        self.assertIn('"/api/ao/" + form.dataset.cle + "/note"', js); self.assertIn("form-note", js)
        self.assertIn("/decision/", js); self.assertIn("a_repondre", js); self.assertIn("textContent", js)
        self.assertNotIn("innerHTML = j.", js)                                                        # jamais de contenu utilisateur en HTML


if __name__ == "__main__":
    unittest.main()
