"""Multi-entreprise — étape 2 (22/09/2026) : routage d'UNE base métier PAR ENTREPRISE — COCON hors ligne (connecteurs simulés).

Cocon = dossier temporaire complet : base centrale temporaire (entreprise A = ``base_metier`` NULL → base historique ``Config.db`` ;
entreprise B = ``donnees/entreprises/2/ao.sqlite`` relatif à la racine temporaire), dossier de profils temporaire (copie du profil pilote
+ profil FICTIF de B), deux comptes. Aucune base réelle n'est lue ni écrite.

Tests de destruction / contamination volontaires : même clé d'AO dans A et B avec des contenus différents, AO uniquement dans A, uniquement
dans B, statuts et notes différents sur la même clé, historiques différents, AO disparu dans B mais toujours actif dans A, arrêt d'une
campagne d'une autre entreprise, lanceur cron multi-bases, sauvegarde de toutes les bases. Après chaque opération B : **digest logique
de A strictement identique** (et réciproquement).
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

try:
    from fastapi.testclient import TestClient
except ImportError:                      # pragma: no cover
    TestClient = None

from ao_app.persistance import ouvrir_app
from ao_app.services.catalogue import Catalogue, Filtres
from ao_app.services.deploiement import campagne_active, sauvegarder_bases
from ao_app.services.diagnostic import Diagnostic
from ao_app.services.entreprises import Central
from ao_app.services.espaces import BaseMetierInvalide, bases_metier, chemin_base_metier, espace_pour_entreprise, sorties_pour, valider_base_metier
from ao_app.services.orchestrateur import CampagneEnCours, Orchestrateur

from .util_app import compte_test, config_temporaire, consultation, descripteur_simule, resultat

RACINE = Path(__file__).resolve().parents[1]
PILOTE_REEL = RACINE / "tests" / "fixtures" / "profils" / "carrelage-faiences-sols-chapes.json"
PILOTE = "carrelage-faiences-sols-chapes"
AUTRE = "zz-test-autre-metier"
MDP = "motdepasse-test"
CLE_COMMUNE = "ain:1:org"                 # même clé dans A et B, contenus différents
CLE_A_SEULE = "ain:2:org"
CLE_B_SEULE = "ain:50:org"


def csrf_de(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def digest(db: Path) -> str:
    """Digest logique de TOUTES les tables (lecture seule) — la moindre ligne modifiée change la valeur."""
    cnx = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    h = hashlib.sha256()
    try:
        for (t,) in cnx.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
            for row in cnx.execute(f"SELECT * FROM {t} ORDER BY 1"):
                h.update(repr(row).encode())
    finally:
        cnx.close()
    return h.hexdigest()


def lire(db: Path, sql: str, params=()) -> list[tuple]:
    cnx = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    try:
        return [tuple(r) for r in cnx.execute(sql, params)]
    finally:
        cnx.close()


def jeu_a() -> dict[str, list]:
    return {"ain": [consultation("ain", 1, "Construction école — lot carrelage (version A)", lots=["Gros œuvre", "Carrelage faïence"], cpv=["45431000"]),
                    consultation("ain", 2, "Réfection des sols — chape et carrelage", lots=["Chape et carrelage"]),
                    consultation("ain", 3, "Voirie et réseaux", lots=["Enrobés"], cpv=["45233140"])],
            "place": [consultation("place", 10, "Rénovation gymnase", lots=["Charpente", "Carrelage"], org="x7c")]}


def jeu_b(avec_50: bool = True) -> dict[str, list]:
    b = {"ain": [consultation("ain", 1, "Chantier testmotfictif — même clé que A, contenu B", lots=["Lot testmotfictif"])],
         "place": [consultation("place", 20, "Marché testmotfictif B seul", lots=["testmotfictif"], org="x7c")]}
    if avec_50:
        b["ain"].append(consultation("ain", 50, "AO testmotfictif présent seulement chez B", lots=["testmotfictif"]))
    return b


@unittest.skipIf(TestClient is None, "fastapi / httpx non installés")
class Cocon(unittest.TestCase):
    """Cocon complet : central temporaire (A historique, B routée), profils temporaires, application Web + orchestrateur simulés."""

    def setUp(self):
        from ao_app.web.app import creer_app
        self.cfg = config_temporaire()
        self.racine = self.cfg.racine
        profils = self.racine / "profils" / "metiers"
        profils.mkdir(parents=True)
        shutil.copyfile(PILOTE_REEL, profils / PILOTE_REEL.name)
        (profils / f"{AUTRE}.json").write_text(json.dumps({"code": AUTRE, "libelle": "Profil fictif B", "mots_cles": ["testmotfictif"],
                                                            "categorie": "Travaux", "departements": ["01", "69"], "version": 1}), encoding="utf-8")
        self.cfg.profils = profils
        self.central = Central(self.cfg.central)
        self.ent_a, _ = compte_test(self.cfg, "a@test.invalid", MDP, "admin_site", "Entreprise A (historique)")
        self.ent_b, _ = compte_test(self.cfg, "b@test.invalid", MDP, "gerant", "Entreprise B (routée)")
        self.central.definir_profil(self.ent_b, AUTRE)
        self.central.definir_base_metier(self.ent_b, "donnees/entreprises/2/ao.sqlite")       # relatif à la racine (temporaire)
        self.db_a = Path(self.cfg.db)
        self.db_b = self.racine / "donnees" / "entreprises" / "2" / "ao.sqlite"
        self.jeux = {PILOTE: jeu_a(), AUTRE: jeu_b()}
        self.recus: list[tuple[str, str]] = []                       # (profil, chemin de base du suivi) reçus par les connecteurs
        self.bloque: threading.Event | None = None

        def fabrique(code):
            def f(p, c, s):
                self.recus.append((p.code, str(Path(s.cnx.execute("PRAGMA database_list").fetchone()[2]).resolve())))
                if self.bloque is not None:
                    self.bloque.wait(10)
                return resultat(code, self.jeux[p.code].get(code, []), profil=p)
            return f
        self.cfg.ordre_plateformes = ["ain", "place"]
        self.orch = Orchestrateur(self.cfg, {c: descripteur_simule(c, fabrique(c)) for c in ("ain", "place")})
        self.app = creer_app(self.cfg, self.orch)

    def client(self, email: str) -> "TestClient":
        c = TestClient(self.app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        r = c.get("/connexion")
        r = c.post("/connexion", data={"email": email, "mot_de_passe": MDP, "csrf": csrf_de(r.text), "suivant": "/"}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        return c

    def campagne(self, c, attendre: bool = True) -> str:
        r = c.get("/")
        r = c.post("/campagnes", data={"csrf": csrf_de(r.text)}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        if attendre:
            self.orch.attendre(15)
        return r.text

    def marque(self, c, cle: str, statut: str, action: str = "definir") -> dict:
        r = c.get("/")
        return c.post(f"/api/ao/{cle}/marque", data={"statut": statut, "action": action, "csrf": csrf_de(r.text), "filtres": "etat=tous"}).json()

    def note(self, c, cle: str, texte: str) -> dict:
        r = c.get("/")
        return c.post(f"/api/ao/{cle}/note", data={"texte": texte, "couleur": "jaune", "action": "enregistrer", "csrf": csrf_de(r.text)}).json()

    # ---- résolution des espaces ---------------------------------------------------------------------------------
    def test_espaces_et_bases_connues(self):
        a, b = self.central.entreprise(self.ent_a), self.central.entreprise(self.ent_b)
        ea, eb = espace_pour_entreprise(self.cfg, a), espace_pour_entreprise(self.cfg, b)
        self.assertEqual((ea.db, ea.sorties, ea.historique, ea.profil_code), (self.db_a, Path(self.cfg.sorties), True, None))
        self.assertEqual((eb.db, eb.sorties, eb.historique, eb.profil_code), (self.db_b, self.db_b.parent / "sorties", False, AUTRE))
        self.assertEqual(chemin_base_metier(self.cfg, None), self.db_a)
        self.assertEqual(chemin_base_metier(self.cfg, "  "), self.db_a)
        with self.assertRaises(BaseMetierInvalide):                                            # absolu refusé (étape 2B)
            chemin_base_metier(self.cfg, str(self.db_b))
        self.assertEqual(sorties_pour(self.cfg, self.db_a), Path(self.cfg.sorties))
        self.assertEqual(bases_metier(self.cfg), [self.db_a, self.db_b])
        self.assertFalse(self.db_b.exists())                                                   # rien n'est créé par la résolution
        self.assertIsNone(campagne_active(self.cfg))
        self.assertFalse(self.db_b.exists())                                                   # ni par un contrôle en lecture

    # ---- étape 2B : validation du chemin base_metier (règle unique, jamais de repli) ---------------------------------
    def test_validation_base_metier(self):
        racine = self.racine
        interdits = (self.db_a, Path(self.cfg.central))
        # accepté : forme canonique (et variantes équivalentes), NULL / vide = historique
        self.assertEqual(valider_base_metier("donnees/entreprises/2/ao.sqlite", racine, interdits), Path("donnees/entreprises/2/ao.sqlite"))
        self.assertEqual(valider_base_metier(r"donnees\entreprises\3\ao.sqlite", racine, interdits), Path("donnees/entreprises/3/ao.sqlite"))
        self.assertEqual(chemin_base_metier(self.cfg, "donnees/entreprises/2/ao.sqlite"), self.db_b)
        for variante in ("donnees/entreprises//2/ao.sqlite", "donnees/entreprises/./2/ao.sqlite", " donnees/entreprises/2/ao.sqlite "):
            self.assertEqual(chemin_base_metier(self.cfg, variante), self.db_b)             # normalisé, toujours sous entreprises/
        self.assertIsNone(valider_base_metier(None)); self.assertIsNone(valider_base_metier("   "))
        self.assertEqual(chemin_base_metier(self.cfg, None), self.db_a)                        # entreprise pilote : NULL → Config.db
        # refusés
        exterieur = str(Path(tempfile.gettempdir()) / "ailleurs.sqlite")
        for valeur in ("../ao.sqlite", "donnees/ao.sqlite", "donnees/central.sqlite", exterieur, str(self.db_b),
                       "donnees/entreprises/../ao.sqlite", "donnees/entreprises/2/../../ao.sqlite", "donnees/entreprises/2/../../central.sqlite",
                       "/donnees/entreprises/2/ao.sqlite", "C:/donnees/entreprises/2/ao.sqlite", "donnees/entreprises/ao.sqlite",
                       "donnees/entreprises/2/ao.db", "entreprises/2/ao.sqlite"):
            with self.assertRaises(BaseMetierInvalide, msg=valeur):
                chemin_base_metier(self.cfg, valeur)
            with self.assertRaises(BaseMetierInvalide, msg=valeur):
                self.central.definir_base_metier(self.ent_b, valeur)                          # refus AVANT écriture
        self.assertEqual(self.central.entreprise(self.ent_b)["base_metier"], "donnees/entreprises/2/ao.sqlite")   # valeur intacte
        # résolution finale hors du répertoire autorisé (sans « .. » syntaxique) : lien symbolique / jonction sortant du dossier
        cible = racine / "donnees" / "entreprises" / "lien"
        try:
            cible.symlink_to(Path(tempfile.gettempdir()), target_is_directory=True)
        except (OSError, NotImplementedError):                                                 # pragma: no cover — droits Windows
            cible = None
        if cible is not None:
            with self.assertRaises(BaseMetierInvalide):
                chemin_base_metier(self.cfg, "donnees/entreprises/lien/ao.sqlite")
        # valeur invalide glissée directement en base (hors service) : l'entreprise ne se rabat JAMAIS sur la base historique,
        # les traitements globaux l'ignorent, A n'est pas bloquée
        cnx = sqlite3.connect(self.cfg.central); cnx.execute("UPDATE entreprises SET base_metier='../ao.sqlite' WHERE id=?", (self.ent_b,)); cnx.commit(); cnx.close()
        with self.assertRaises(BaseMetierInvalide):
            espace_pour_entreprise(self.cfg, self.central.entreprise(self.ent_b))
        self.assertEqual(bases_metier(self.cfg), [self.db_a])
        ca = self.client("a@test.invalid")
        self.campagne(ca)
        self.assertEqual(self.recus, [(PILOTE, str(self.db_a.resolve()))] * 2)
        cb = self.client("b@test.invalid")
        with self.assertRaises(BaseMetierInvalide):
            cb.get("/ao?etat=tous")                                                             # aucune page, aucune donnée de A
        self.assertFalse(self.db_b.exists())

    # ---- contamination : A puis B, même clé, clés exclusives, statuts, notes, historique, disparition ---------------
    def test_isolation_complete_a_et_b(self):
        ca, cb = self.client("a@test.invalid"), self.client("b@test.invalid")
        # 1. campagne A dans la base historique
        self.campagne(ca)
        self.assertEqual(self.recus, [(PILOTE, str(self.db_a.resolve()))] * 2)
        self.assertEqual(lire(self.db_a, "SELECT count(*) FROM consultations"), [(4,)])
        self.assertFalse(self.db_b.exists())                                                   # B n'existe toujours pas
        d_a1 = digest(self.db_a)

        # 2. campagne B : base B créée, A byte-identique (logiquement)
        self.recus.clear()
        html = self.campagne(cb)
        self.assertEqual(self.recus, [(AUTRE, str(self.db_b.resolve()))] * 2)
        self.assertTrue(self.db_b.is_file())
        self.assertEqual(digest(self.db_a), d_a1, "la campagne B a modifié la base A")
        self.assertEqual(lire(self.db_b, "SELECT count(*) FROM consultations"), [(3,)])
        self.assertEqual(lire(self.db_b, "SELECT count(*), max(id) FROM campagnes"), [(1, 1)])        # ids indépendants par base
        self.assertEqual(lire(self.db_a, "SELECT count(*), max(id) FROM campagnes"), [(1, 1)])
        self.assertEqual(lire(self.db_b, "SELECT DISTINCT profil FROM scans"), [(AUTRE,)])
        self.assertEqual(lire(self.db_a, "SELECT DISTINCT profil FROM scans"), [(PILOTE,)])
        # sorties JSON de B à côté de sa base, jamais dans sorties/ de A
        self.assertTrue(any((self.db_b.parent / "sorties" / "ain").glob("*.json")))
        self.assertEqual(lire(self.db_b, "SELECT fichier_sortie FROM scans WHERE plateforme='ain'")[0][0].replace("\\", "/").count("entreprises/2/sorties"), 1)

        # 3. même clé, contenus différents ; clés exclusives ; aucun DISPARU croisé
        self.assertIn("(version A)", lire(self.db_a, "SELECT intitule FROM consultations WHERE cle=?", (CLE_COMMUNE,))[0][0])
        self.assertIn("contenu B", lire(self.db_b, "SELECT intitule FROM consultations WHERE cle=?", (CLE_COMMUNE,))[0][0])
        self.assertEqual(lire(self.db_b, "SELECT count(*) FROM consultations WHERE cle=?", (CLE_A_SEULE,)), [(0,)])
        self.assertEqual(lire(self.db_a, "SELECT count(*) FROM consultations WHERE cle=?", (CLE_B_SEULE,)), [(0,)])
        self.assertEqual(lire(self.db_a, "SELECT etat FROM consultations WHERE cle=?", (CLE_A_SEULE,)), [("active",)])
        self.assertEqual(lire(self.db_a, "SELECT count(*) FROM observations WHERE statut IN ('DISPARU','CLOTURE')"), [(0,)])
        self.assertEqual(lire(self.db_a, "SELECT profil_correspond FROM consultations WHERE cle=?", (CLE_COMMUNE,)), [(1,)])

        # 4. statuts et notes différents sur la même clé
        d_a2 = digest(self.db_a)
        self.assertTrue(self.marque(cb, CLE_COMMUNE, "na")["ok"])
        self.assertTrue(self.note(cb, CLE_COMMUNE, "note de B")["ok"])
        self.assertEqual(digest(self.db_a), d_a2, "une décision / note B a modifié la base A")
        d_b1 = digest(self.db_b)
        self.assertTrue(self.marque(ca, CLE_COMMUNE, "a_repondre")["ok"])
        self.assertTrue(self.note(ca, CLE_COMMUNE, "note de A")["ok"])
        self.assertTrue(self.marque(ca, CLE_A_SEULE, "telecharge")["ok"])
        self.assertEqual(digest(self.db_b), d_b1, "une décision / note A a modifié la base B")
        self.assertEqual(lire(self.db_a, "SELECT statut FROM avis_utilisateur WHERE cle=?", (CLE_COMMUNE,)), [("a_repondre",)])
        self.assertEqual(lire(self.db_b, "SELECT statut FROM avis_utilisateur WHERE cle=?", (CLE_COMMUNE,)), [("na",)])
        self.assertEqual(lire(self.db_a, "SELECT texte FROM notes_ao WHERE cle=?", (CLE_COMMUNE,)), [("note de A",)])
        self.assertEqual(lire(self.db_b, "SELECT texte FROM notes_ao WHERE cle=?", (CLE_COMMUNE,)), [("note de B",)])
        self.assertEqual(lire(self.db_b, "SELECT count(*) FROM telechargements_dce"), [(0,)])
        ma, mb = Catalogue(self.cfg, self.db_a).marques(CLE_COMMUNE), Catalogue(self.cfg, self.db_b).marques(CLE_COMMUNE)
        self.assertEqual((ma["decision"], ma["note"]), ("a_repondre", "note de A"))
        self.assertEqual((mb["decision"], mb["note"]), ("na", "note de B"))
        # B ne peut pas marquer un AO qui n'existe que chez A (et réciproquement)
        self.assertEqual(self.marque(cb, CLE_A_SEULE, "na")["ok"], False)
        self.assertEqual(self.marque(ca, CLE_B_SEULE, "na")["ok"], False)

        # 5. historique différent : 2e campagne B sans ain:50 → DISPARU chez B seulement ; A intacte
        d_a3 = digest(self.db_a)
        self.jeux[AUTRE] = jeu_b(avec_50=False)
        self.jeux[AUTRE]["ain"][0] = consultation("ain", 1, "Chantier testmotfictif — contenu B modifié (v2)", lots=["Lot testmotfictif"])
        self.campagne(cb)
        self.assertEqual(digest(self.db_a), d_a3, "la 2e campagne B a modifié la base A")
        self.assertEqual(lire(self.db_b, "SELECT etat FROM consultations WHERE cle=?", (CLE_B_SEULE,)), [("disparue",)])
        self.assertEqual(lire(self.db_b, "SELECT version_courante FROM consultations WHERE cle=?", (CLE_COMMUNE,)), [(2,)])
        self.assertEqual(lire(self.db_a, "SELECT version_courante FROM consultations WHERE cle=?", (CLE_COMMUNE,)), [(1,)])
        self.assertEqual(lire(self.db_a, "SELECT etat FROM consultations WHERE cle=?", (CLE_A_SEULE,)), [("active",)])
        self.assertEqual(lire(self.db_b, "SELECT count(*) FROM versions"), [(4,)])
        self.assertEqual(lire(self.db_a, "SELECT count(*) FROM versions"), [(4,)])

        # 6. pages Web : chaque entreprise ne voit que sa base (liste, fiche, campagnes, rapport, export, API)
        la, lb = ca.get("/ao?etat=tous").text, cb.get("/ao?etat=tous").text
        self.assertIn(CLE_A_SEULE, la); self.assertNotIn(CLE_B_SEULE, la); self.assertIn("(version A)", la); self.assertNotIn("contenu B", la)
        self.assertIn(CLE_B_SEULE, lb); self.assertNotIn(CLE_A_SEULE, lb); self.assertIn("contenu B", lb); self.assertNotIn("(version A)", lb)
        self.assertIn("introuvable", cb.get(f"/ao/{CLE_A_SEULE}").text.lower())
        self.assertIn("introuvable", ca.get(f"/ao/{CLE_B_SEULE}").text.lower())
        self.assertIn("note de A", ca.get(f"/ao/{CLE_COMMUNE}").text); self.assertNotIn("note de B", ca.get(f"/ao/{CLE_COMMUNE}").text)
        self.assertIn("note de B", cb.get(f"/ao/{CLE_COMMUNE}").text); self.assertNotIn("note de A", cb.get(f"/ao/{CLE_COMMUNE}").text)
        self.assertEqual(ca.get("/api/campagnes/1").json()["profil"], PILOTE)
        self.assertEqual(cb.get("/api/campagnes/1").json()["profil"], AUTRE)
        self.assertEqual(ca.get("/campagnes/1/rapport.json").json()["campagne"]["profil"], PILOTE)
        self.assertEqual(cb.get("/campagnes/1/rapport.json").json()["campagne"]["profil"], AUTRE)
        self.assertEqual(cb.get("/campagnes/2/rapport.json").status_code, 200)
        self.assertEqual(ca.get("/campagnes/2/rapport.json").status_code, 404)                # A n'a qu'une campagne
        self.assertEqual(len(Diagnostic(self.cfg, self.db_b).campagnes()), 2)
        self.assertEqual(len(Diagnostic(self.cfg, self.db_a).campagnes()), 1)
        self.assertIn(CLE_A_SEULE, ca.get("/controle?reference=2&plateforme=ain").text)          # contrôle « AO manquant » : base de A
        self.assertNotIn(CLE_A_SEULE, cb.get("/controle?reference=2&plateforme=ain").text)
        try:
            from io import BytesIO
            from openpyxl import load_workbook
            cles = lambda contenu: {row[-1] for row in load_workbook(BytesIO(contenu), read_only=True).active.iter_rows(min_row=2, values_only=True)}  # noqa: E731
            xa, xb = cles(ca.get("/ao/export.xlsx?etat=tous").content), cles(cb.get("/ao/export.xlsx?etat=tous").content)
            self.assertIn(CLE_A_SEULE, xa); self.assertNotIn(CLE_B_SEULE, xa)
            self.assertIn(CLE_B_SEULE, xb); self.assertNotIn(CLE_A_SEULE, xb)
        except ImportError:                                                                    # pragma: no cover
            pass

        # 7. suppression d'un clôturé chez B n'existe pas chez A : suppressions séparées
        self.assertEqual(lire(self.db_a, "SELECT count(*) FROM suppressions"), [(0,)])
        self.assertEqual(lire(self.db_b, "SELECT count(*) FROM suppressions"), [(0,)])

    # ---- exclusivité globale, arrêt, lanceur cron multi-bases ----------------------------------------------------------
    def test_une_seule_campagne_a_la_fois_toutes_bases(self):
        ca, cb = self.client("a@test.invalid"), self.client("b@test.invalid")
        self.bloque = threading.Event()
        self.campagne(ca, attendre=False)                                                      # A en cours (bloquée)
        try:
            self.assertTrue(self.orch.active)
            hb = cb.get("/").text
            self.assertIn("disabled", hb); self.assertIn("autre entreprise", hb)
            self.assertNotIn("Campagne #1 en cours", hb)                                       # aucun lien vers la campagne de A
            self.assertIn("Campagne #1 en cours", ca.get("/").text)
            r = cb.post("/campagnes", data={"csrf": csrf_de(hb)}, follow_redirects=True)
            self.assertIn("autre entreprise", r.text)
            self.assertFalse(self.db_b.exists() and lire(self.db_b, "SELECT count(*) FROM campagnes") != [(0,)])
            with self.assertRaises(CampagneEnCours):
                self.orch.lancer(AUTRE, db=self.db_b)
            # B ne peut pas arrêter la campagne de A (ni par l'API, ni par la page)
            self.assertFalse(self.orch.demander_arret(1, db=self.db_b))
            r = cb.post("/campagnes/1/arreter", data={"csrf": csrf_de(hb)}, follow_redirects=True)
            self.assertIn("Aucune campagne en cours", r.text)
            self.assertEqual(lire(self.db_a, "SELECT arret_demande, etat FROM campagnes WHERE id=1"), [(0, "en_cours")])
            self.assertIsNone(cb.get("/api/campagnes/en-cours").json()["campagne_id"])
            self.assertEqual(ca.get("/api/campagnes/en-cours").json()["campagne_id"], 1)
        finally:
            self.bloque.set()
            self.orch.attendre(15)
        self.bloque = None
        self.assertEqual(lire(self.db_a, "SELECT etat FROM campagnes WHERE id=1"), [("terminee",)])
        self.campagne(cb)                                                                      # plateformes libres → B passe
        self.assertEqual(lire(self.db_b, "SELECT etat FROM campagnes"), [("terminee",)])

    def test_lanceur_cron_parcourt_les_bases(self):
        self.cfg.lanceur = "cron"
        ca, cb = self.client("a@test.invalid"), self.client("b@test.invalid")
        self.campagne(cb, attendre=False)                                                      # B demande d'abord
        self.assertEqual(lire(self.db_b, "SELECT etat, entreprise_id FROM campagnes"), [("demandee", self.ent_b)])
        r = ca.post("/campagnes", data={"csrf": csrf_de(ca.get("/").text)}, follow_redirects=True)
        self.assertIn("autre entreprise", r.text)                                              # une seule demande à la fois, toutes bases
        self.assertEqual(lire(self.db_a, "SELECT count(*) FROM campagnes"), [(0,)])
        self.assertEqual(campagne_active(self.cfg), {"id": 1, "etat": "demandee"})           # vue par le déployeur (base B)
        d_a = digest(self.db_a) if self.db_a.is_file() else None
        fabrique = lambda entreprise_id: __import__("ao_app.services.contexte_connexion", fromlist=["ContexteConnexion"]).ContexteConnexion.explicite_avec()  # noqa: E731
        self.assertEqual(self.orch.executer_prochaine(fabrique_contexte=fabrique), 1)          # exécutée dans la base B
        self.assertEqual(self.recus, [(AUTRE, str(self.db_b.resolve()))] * 2)
        self.assertEqual(lire(self.db_b, "SELECT etat FROM campagnes"), [("terminee",)])
        if d_a is not None:
            self.assertEqual(digest(self.db_a), d_a)
        self.assertIsNone(self.orch.executer_prochaine(fabrique_contexte=fabrique))
        self.recus.clear()
        self.campagne(ca, attendre=False)                                                      # puis A
        self.assertEqual(self.orch.executer_prochaine(fabrique_contexte=fabrique), 1)          # id 1 aussi : bases indépendantes
        self.assertEqual(self.recus, [(PILOTE, str(self.db_a.resolve()))] * 2)
        self.assertEqual(lire(self.db_a, "SELECT etat, profil FROM campagnes"), [("terminee", PILOTE)])
        self.assertEqual(lire(self.db_b, "SELECT etat, profil FROM campagnes"), [("terminee", AUTRE)])

    def test_reprise_interrompues_et_sauvegarde_toutes_bases(self):
        ca, cb = self.client("a@test.invalid"), self.client("b@test.invalid")
        self.campagne(ca); self.campagne(cb)
        # campagne orpheline « en_cours » dans B seulement → marquée interrompue au démarrage ; A intacte
        cnx = sqlite3.connect(self.db_b); cnx.execute("UPDATE campagnes SET etat='en_cours' WHERE id=1"); cnx.commit(); cnx.close()
        d_a = digest(self.db_a)
        self.assertEqual(self.orch.reprendre_interrompues(role="web"), [1])
        self.assertEqual(digest(self.db_a), d_a)
        self.assertEqual(lire(self.db_b, "SELECT etat FROM campagnes WHERE id=1"), [("interrompue",)])
        # sauvegarde : les deux bases métier + la centrale, sans collision de nom
        r = sauvegarder_bases(self.cfg, conserver=2)
        noms = sorted(str(f.relative_to(r["dossier"])).replace("\\", "/") for f in r["fichiers"])
        self.assertEqual(noms, ["central_test.sqlite", "entreprises/2/ao.sqlite", "test.sqlite"])
        self.assertEqual(digest(r["dossier"] / "entreprises" / "2" / "ao.sqlite"), digest(self.db_b))
        self.assertEqual(digest(r["dossier"] / "test.sqlite"), digest(self.db_a))

    def test_base_b_absente_ne_bloque_rien_pour_a(self):
        """Tant que B n'a jamais ouvert sa base : A fonctionne, la base B n'est créée par aucun traitement global."""
        ca = self.client("a@test.invalid")
        self.campagne(ca)
        self.assertIsNone(self.orch.occupee())
        self.assertEqual(self.orch.reprendre_interrompues(role="web"), [])
        self.assertIsNone(campagne_active(self.cfg))
        r = sauvegarder_bases(self.cfg, conserver=1)
        self.assertEqual(sorted(f.name for f in r["fichiers"]), ["central_test.sqlite", "test.sqlite"])
        self.assertFalse(self.db_b.exists())
        cb = self.client("b@test.invalid")
        self.assertEqual(cb.get("/ao?etat=tous").status_code, 200)                            # première ouverture : base B créée vide
        self.assertTrue(self.db_b.is_file())
        self.assertEqual(lire(self.db_b, "SELECT count(*) FROM consultations"), [(0,)])
        self.assertEqual(lire(self.db_b, "PRAGMA user_version"), [(5,)])                      # schéma v5 dès la création


if __name__ == "__main__":
    unittest.main()
