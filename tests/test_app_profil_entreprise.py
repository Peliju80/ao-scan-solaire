"""Multi-entreprise — étape 1 (22/09/2026) : rattachement ENTREPRISE → PROFIL MÉTIER — HORS LIGNE, connecteurs simulés.

- migration centrale v2 (``entreprises.profil_code``, additive, NULL pour les entreprises existantes) ;
- résolution centralisée ``profils.pour_entreprise`` : NULL → comportement historique (premier profil du dossier), code → ce profil,
  code inconnu → ``ProfilIntrouvable`` ;
- pages et campagnes Web : le profil vient de l'entreprise de la session ; le champ ``profil`` du formulaire est ignoré (falsification
  sans effet) ; filtre « AURA hors 69 » = profil de l'entreprise seulement (jamais l'union du dossier) ; fiche ``/profil/<code>`` limitée
  au profil de l'entreprise.

Le dossier de profils des tests est TEMPORAIRE : copie octet à octet du profil pilote réel + un profil FICTIF de test (aucun profil
n'est ajouté au projet, aucune entreprise réelle n'est créée). entreprise pilote = entreprise « A » avec ``profil_code = NULL``.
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

from ao_app.persistance.central import VERSION_CENTRAL, _migration_1, migrer_central, ouvrir_central, version_centrale
from ao_app.services import profils as svc_profils
from ao_app.services.catalogue import Catalogue
from ao_app.services.entreprises import Central
from ao_app.services.orchestrateur import Orchestrateur
from ao_app.services.profils import ProfilIntrouvable

from .util_app import compte_test, config_temporaire, descripteur_simule, jeu_standard, resultat

RACINE = Path(__file__).resolve().parents[1]
PILOTE_REEL = RACINE / "tests" / "fixtures" / "profils" / "carrelage-faiences-sols-chapes.json"
PILOTE = "carrelage-faiences-sols-chapes"
LIBELLE_PILOTE = "Profil pilote interne"
AUTRE = "zz-test-autre-metier"                      # profil FICTIF de test (dossier temporaire uniquement)
LIBELLE_AUTRE = "Profil de test fictif"
AURA_SANS_69 = ["01", "03", "07", "15", "26", "38", "42", "43", "63", "73", "74"]
MDP = "motdepasse-test"


def csrf_de(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def dossier_profils_temporaire() -> Path:
    """Dossier temporaire : le profil pilote réel (copie) + un profil fictif trié APRÈS lui."""
    d = Path(tempfile.mkdtemp(prefix="ao_profils_test_")) / "metiers"
    d.mkdir(parents=True)
    shutil.copyfile(PILOTE_REEL, d / PILOTE_REEL.name)
    (d / f"{AUTRE}.json").write_text(json.dumps({
        "code": AUTRE, "libelle": f"{LIBELLE_AUTRE} — autre métier, jamais utilisé en production", "mots_cles": ["testmotfictif"],
        "categorie": "Travaux", "departements": ["69", "75"], "version": 1}, ensure_ascii=False), encoding="utf-8")
    return d


class TestMigrationCentraleV2(unittest.TestCase):
    def test_base_v1_existante_migre_sans_toucher_les_lignes(self):
        chemin = Path(tempfile.mkdtemp(prefix="ao_central_v1_")) / "central.sqlite"
        cnx = sqlite3.connect(chemin)
        cnx.execute("BEGIN"); _migration_1(cnx); cnx.execute("PRAGMA user_version = 1"); cnx.execute("COMMIT")
        cnx.execute("INSERT INTO entreprises(nom, actif, cree_le) VALUES ('Entreprise historique', 1, '2026-09-19T20:24:50')")
        cnx.commit(); cnx.close()
        cnx = ouvrir_central(chemin)                      # migration v2 appliquée à l'ouverture
        try:
            self.assertEqual(version_centrale(cnx), VERSION_CENTRAL)
            self.assertEqual(VERSION_CENTRAL, 3)                    # v2 = profil_code (étape 1), v3 = base_metier (étape 2)
            colonnes = [r[1] for r in cnx.execute("PRAGMA table_info(entreprises)")]
            self.assertEqual(colonnes, ["id", "nom", "actif", "cree_le", "profil_code", "base_metier"])
            self.assertEqual([tuple(r) for r in cnx.execute("SELECT id, nom, actif, cree_le, profil_code, base_metier FROM entreprises")],
                             [(1, "Entreprise historique", 1, "2026-09-19T20:24:50", None, None)])
            self.assertEqual(migrer_central(cnx), [])     # idempotente
            self.assertEqual(cnx.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        finally:
            cnx.close()

    def test_definir_profil(self):
        central = Central(Path(tempfile.mkdtemp(prefix="ao_central_")) / "c.sqlite")
        e = central.creer_entreprise("Entreprise test")
        self.assertIsNone(central.entreprise(e)["profil_code"])
        self.assertTrue(central.definir_profil(e, PILOTE))
        self.assertEqual(central.entreprise(e)["profil_code"], PILOTE)
        self.assertEqual(central.entreprises()[0]["profil_code"], PILOTE)
        self.assertTrue(central.definir_profil(e, "  "))              # vide → retour à NULL (historique)
        self.assertIsNone(central.entreprise(e)["profil_code"])
        self.assertFalse(central.definir_profil(999, PILOTE))


class TestResolutionProfil(unittest.TestCase):
    def setUp(self):
        self.cfg = config_temporaire()
        self.cfg.profils = dossier_profils_temporaire()

    def test_null_comportement_historique_premier_profil(self):
        self.assertEqual([f.code for f in svc_profils.lister(self.cfg)], [PILOTE, AUTRE])
        for code in (None, "", "   "):
            f = svc_profils.pour_entreprise(self.cfg, code)
            self.assertEqual((f.code, f.libelle_court, f.version), (PILOTE, LIBELLE_PILOTE, 3))
            self.assertEqual(f.chemin.read_bytes(), PILOTE_REEL.read_bytes())

    def test_code_renseigne(self):
        f = svc_profils.pour_entreprise(self.cfg, AUTRE)
        self.assertEqual((f.code, f.departements), (AUTRE, ["69", "75"]))
        self.assertEqual(svc_profils.pour_entreprise(self.cfg, PILOTE).code, PILOTE)

    def test_code_inconnu_jamais_de_repli(self):
        with self.assertRaises(ProfilIntrouvable):
            svc_profils.pour_entreprise(self.cfg, "profil-inexistant")

    def test_dossier_vide(self):
        self.cfg.profils = Path(tempfile.mkdtemp(prefix="ao_profils_vide_"))
        self.assertIsNone(svc_profils.pour_entreprise(self.cfg, None))
        self.assertEqual(svc_profils.zone_hors_69(None), [])

    def test_zone_hors_69_par_profil_jamais_union(self):
        self.assertEqual(svc_profils.zone_hors_69(svc_profils.pour_entreprise(self.cfg, None)), AURA_SANS_69)
        self.assertEqual(svc_profils.zone_hors_69(svc_profils.pour_entreprise(self.cfg, AUTRE)), ["75"])
        # propriété historique du catalogue (hors session) : profil historique, pas l'union des deux fichiers (75 absent)
        self.assertEqual(Catalogue(self.cfg).zone_hors_69, AURA_SANS_69)

    def test_profils_reels_du_projet(self):
        """Dossier réel : profil pilote (premier, = comportement NULL) + profil Helios v1 (étape 3, 22/09/2026)."""
        reel = config_temporaire()
        self.assertEqual([f.code for f in svc_profils.lister(reel)], [PILOTE, "photovoltaique-solaire"])
        self.assertEqual(svc_profils.pour_entreprise(reel, None).code, PILOTE)


@unittest.skipIf(TestClient is None, "fastapi / httpx non installés")
class TestWebProfilEntreprise(unittest.TestCase):
    def setUp(self):
        from ao_app.web.app import creer_app
        self.cfg = config_temporaire()
        self.cfg.profils = dossier_profils_temporaire()
        self.central = Central(self.cfg.central)
        self.ent_a, _ = compte_test(self.cfg, "a@test.invalid", MDP, "admin_site", "Entreprise A (profil NULL)")
        self.ent_b, _ = compte_test(self.cfg, "b@test.invalid", MDP, "gerant", "Entreprise B (profil fictif)")
        self.central.definir_profil(self.ent_b, AUTRE)
        self.recus: list[str] = []                        # codes de profil reçus par les connecteurs simulés
        jeu = jeu_standard()

        def fabrique(code):
            def f(p, c, s):
                self.recus.append(p.code)
                return resultat(code, jeu[code], profil=p)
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

    def campagne(self, c, profil_envoye: str | None) -> tuple[str, str]:
        r = c.get("/")
        data = {"csrf": csrf_de(r.text)}
        if profil_envoye is not None:
            data["profil"] = profil_envoye
        r = c.post("/campagnes", data=data, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.orch.attendre(15)
        cnx = sqlite3.connect(self.cfg.db)
        try:
            profil, entreprise = cnx.execute("SELECT profil, entreprise_id FROM campagnes ORDER BY id DESC LIMIT 1").fetchone()
        finally:
            cnx.close()
        return profil, entreprise

    def test_accueil_entreprise_a_meme_metier_quavant_sans_selecteur(self):
        html = self.client("a@test.invalid").get("/").text
        self.assertIn(LIBELLE_PILOTE, html)
        self.assertIn("carrelage, faïences, sols, chapes", html)
        self.assertNotIn(LIBELLE_AUTRE, html)
        self.assertNotIn('<select name="profil"', html)            # plus aucun choix de profil, même avec 2 fichiers dans le dossier
        self.assertIn(f'name="profil" value="{PILOTE}"', html)

    def test_accueil_entreprise_b_son_profil(self):
        html = self.client("b@test.invalid").get("/").text
        self.assertIn(LIBELLE_AUTRE, html)
        self.assertNotIn(LIBELLE_PILOTE, html)

    def test_campagne_a_transmet_le_profil_pilote(self):
        profil, entreprise = self.campagne(self.client("a@test.invalid"), PILOTE)
        self.assertEqual((profil, entreprise), (PILOTE, self.ent_a))
        self.assertEqual(self.recus, [PILOTE, PILOTE])

    def test_formulaire_falsifie_sans_effet(self):
        c = self.client("a@test.invalid")
        profil, entreprise = self.campagne(c, AUTRE)                  # A tente le profil de B
        self.assertEqual((profil, entreprise), (PILOTE, self.ent_a))
        self.assertEqual(self.recus, [PILOTE, PILOTE])
        self.recus.clear()
        profil, entreprise = self.campagne(self.client("b@test.invalid"), PILOTE)   # B tente le profil pilote
        self.assertEqual((profil, entreprise), (AUTRE, self.ent_b))
        self.assertEqual(self.recus, [AUTRE, AUTRE])
        self.recus.clear()
        profil, _ = self.campagne(c, None)                            # champ absent : profil de l'entreprise
        self.assertEqual(profil, PILOTE)

    def test_aura_hors_69_par_entreprise(self):
        ca, cb = self.client("a@test.invalid"), self.client("b@test.invalid")
        ha = ca.get("/ao?etat=tous&departement=aura_hors_69").text
        self.assertIn("départements " + ", ".join(AURA_SANS_69) + " (Rhône exclu)", ha)
        self.assertNotIn("75", ha.split("Rhône exclu")[0].rsplit("départements", 1)[1])
        hb = cb.get("/ao?etat=tous&departement=aura_hors_69").text
        self.assertIn("départements 75 (Rhône exclu)", hb)
        # API marque : « dans_vue » évalué avec la zone de l'entreprise de la session
        self.campagne(ca, PILOTE)                                     # ain:1 (dép. 01) retenu par le profil pilote
        cle = "ain:1:org"
        for c, attendu in ((ca, True), (cb, False)):
            r = c.get("/")
            j = c.post(f"/api/ao/{cle}/marque", data={"statut": "na", "action": "retirer", "csrf": csrf_de(r.text),
                                                    "filtres": "etat=tous&departement=aura_hors_69"}).json()
            self.assertEqual(j["dans_vue"], attendu, j)

    def test_export_excel_zone_entreprise(self):
        try:
            import openpyxl  # noqa: F401
        except ImportError:                                           # pragma: no cover
            self.skipTest("openpyxl absent")
        ca = self.client("a@test.invalid")
        self.campagne(ca, PILOTE)
        r = ca.get("/ao/export.xlsx?etat=tous&departement=aura_hors_69")
        self.assertEqual(r.status_code, 200)
        rb = self.client("b@test.invalid").get("/ao/export.xlsx?etat=tous&departement=aura_hors_69")
        self.assertEqual(rb.status_code, 200)
        from io import BytesIO
        from openpyxl import load_workbook
        nb = lambda contenu: load_workbook(BytesIO(contenu), read_only=True).active.max_row - 1   # noqa: E731
        self.assertGreater(nb(r.content), 0)                          # A : AO en 01 visibles
        self.assertEqual(nb(rb.content), 0)                           # B : zone 75 → aucun

    def test_fiche_profil_limitee_a_l_entreprise(self):
        ca, cb = self.client("a@test.invalid"), self.client("b@test.invalid")
        self.assertIn(LIBELLE_PILOTE, ca.get(f"/profil/{PILOTE}").text)
        self.assertIn("introuvable", ca.get(f"/profil/{AUTRE}").text.lower())
        self.assertIn(LIBELLE_AUTRE, cb.get(f"/profil/{AUTRE}").text)
        self.assertIn("introuvable", cb.get(f"/profil/{PILOTE}").text.lower())

    def test_profil_code_introuvable_message_sans_campagne(self):
        self.central.definir_profil(self.ent_a, "profil-inexistant")
        c = self.client("a@test.invalid")
        html = c.get("/").text
        self.assertIn("Configuration", html)
        self.assertIn("profil-inexistant", html)
        r = c.post("/campagnes", data={"profil": PILOTE, "csrf": csrf_de(html)}, follow_redirects=True)
        self.assertIn("Configuration", r.text)
        cnx = sqlite3.connect(self.cfg.db)
        self.assertEqual(cnx.execute("SELECT count(*) FROM campagnes").fetchone()[0], 0)
        cnx.close()
        self.assertEqual(self.recus, [])


if __name__ == "__main__":
    unittest.main()
