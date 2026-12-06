"""Première migration réelle (19/09/2026) — répétition HORS LIGNE sur des bases temporaires : compte initial → base centrale,
entreprise 1, authentification Web branchée sur ``central.sqlite``, revalidation en base à chaque requête. La vraie base
``donnees/ao.sqlite`` et le vrai ``.env`` ne sont jamais touchés (``config_temporaire``)."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import sqlite3
import unittest
from pathlib import Path

try:
    from fastapi.testclient import TestClient
    import itsdangerous
except ImportError:                      # pragma: no cover
    TestClient = None

from ao_app.persistance import ouvrir_app
from ao_app.persistance.central import VERSION_CENTRAL
from ao_app.services.auth import Utilisateurs
from ao_app.services.entreprises import Central
from ao_app.services.migration_centrale import (MigrationRefusee, controles_base_metier, controles_central, migrer_compte_initial, resume,
                                                sauvegarder_base)
from ao_app.services.orchestrateur import Orchestrateur

from .util_app import config_temporaire, descripteur_simule, jeu_standard, resultat

EMAIL, MDP = "proprietaire@test.invalid", "mot-de-passe-legacy-test"
NOM = "Entreprise pilote test"


def csrf_de(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def empreinte(chemin: Path) -> str:
    """Empreinte du contenu logique de la base (dump SQL) — indépendante du WAL / des en-têtes de fichier."""
    cnx = sqlite3.connect(f"file:{chemin.as_posix()}?mode=ro", uri=True)
    try:
        return hashlib.sha256("\n".join(cnx.iterdump()).encode("utf-8")).hexdigest()
    finally:
        cnx.close()


class BaseMigration(unittest.TestCase):
    """Base métier temporaire « comme la vraie » : compte legacy (ancienne table ``utilisateurs``) + une campagne simulée (AO, scans…)."""

    def setUp(self):
        self.cfg = config_temporaire()
        self.jeu = jeu_standard()
        desc = {code: descripteur_simule(code, (lambda c: (lambda p, cl, s: resultat(c, self.jeu[c])))(code)) for code in self.jeu}
        self.cfg.ordre_plateformes = list(desc)
        self.orch = Orchestrateur(self.cfg, desc)
        self.orch.lancer("carrelage-faiences-sols-chapes", attendre=True)
        self.uid_legacy = Utilisateurs(self.cfg).creer(EMAIL, MDP)         # ancien chemin (table utilisateurs de la base métier)
        cnx = ouvrir_app(self.cfg.db)
        self.hash_legacy = cnx.execute("SELECT mdp_hash FROM utilisateurs WHERE id=?", (self.uid_legacy,)).fetchone()[0]
        cnx.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        cnx.close()
        self.avant = controles_base_metier(self.cfg.db)
        self.empreinte_avant = empreinte(self.cfg.db)
        self.assertGreater(self.avant["compteurs"]["consultations"], 0)
        self.assertEqual(self.avant["compteurs"]["campagnes"], 1)


# =============================================================================================================
class TestMigration(BaseMigration):
    def test_plan_n_ecrit_rien(self):
        r = migrer_compte_initial(self.cfg, NOM, executer=False)
        self.assertFalse(r.executee)
        self.assertFalse(self.cfg.central.exists())
        self.assertEqual(r.comptes_importes, ["p***@t***.invalid"])
        self.assertEqual(list(self.cfg.db.parent.glob("*.bak")), [])
        self.assertIn("PLAN", resume(r))
        self.assertNotIn(EMAIL, resume(r))
        with self.assertRaises(MigrationRefusee):
            migrer_compte_initial(self.cfg, " ", executer=False)         # nom jamais deviné : requis

    def test_migration_reelle_sur_copie_puis_rejeu(self):
        r = migrer_compte_initial(self.cfg, NOM, executer=True)
        self.assertTrue(r.executee)
        # sauvegarde créée et vérifiée
        self.assertTrue(r.sauvegarde.is_file())
        sb = controles_base_metier(r.sauvegarde)
        self.assertEqual((sb["integrite"], sb["compteurs"]), ("ok", self.avant["compteurs"]))
        # base centrale : 1 entreprise id 1, 1 utilisateur → entreprise 1, admin_site, hash identique, e-mail identique, actif
        c = controles_central(self.cfg.central)
        # schéma central : version courante (v2 depuis le 22/09/2026 : entreprises.profil_code, NULL pour l'entreprise migrée)
        self.assertEqual((c["integrite"], c["cles_etrangeres"], c["user_version"], c["comptes_plateformes"]), ("ok", [], VERSION_CENTRAL, 0))
        self.assertEqual([e.get("profil_code") for e in c["entreprises"]], [None])
        self.assertEqual([(e["id"], e["nom"], e["actif"]) for e in c["entreprises"]], [(1, NOM, 1)])
        self.assertEqual([(u["entreprise_id"], u["role"], u["actif"], u["hash_scrypt"]) for u in c["utilisateurs"]], [(1, "admin_site", 1, True)])
        cnx = sqlite3.connect(self.cfg.central)
        email, h, cree = cnx.execute("SELECT email, mdp_hash, cree_le FROM utilisateurs").fetchone()
        cnx.close()
        self.assertEqual((email, h), (EMAIL, self.hash_legacy))
        self.assertTrue(cree)
        # authentification centrale avec le même mot de passe (connu ici seulement parce que c'est un compte de test)
        central = Central(self.cfg.central)
        self.assertEqual(central.authentifier(EMAIL, MDP)["entreprise_id"], 1)
        self.assertIsNone(central.authentifier(EMAIL, "faux"))
        # base métier intacte : compteurs, empreinte logique, compte legacy toujours là
        apres = controles_base_metier(self.cfg.db)
        self.assertEqual(apres["compteurs"], self.avant["compteurs"])
        self.assertEqual(empreinte(self.cfg.db), self.empreinte_avant)
        self.assertEqual(r.metier_apres["compteurs"], r.metier_avant["compteurs"])
        cnx = ouvrir_app(self.cfg.db)
        self.assertEqual(cnx.execute("SELECT email, mdp_hash FROM utilisateurs WHERE id=?", (self.uid_legacy,)).fetchone()[1], self.hash_legacy)
        cnx.close()
        # rejeu : aucune duplication
        r2 = migrer_compte_initial(self.cfg, NOM, executer=True)
        self.assertEqual((r2.entreprise_creee, r2.comptes_importes, r2.comptes_deja_presents), (False, [], ["p***@t***.invalid"]))
        c2 = controles_central(self.cfg.central)
        self.assertEqual((len(c2["entreprises"]), len(c2["utilisateurs"])), (1, 1))
        self.assertEqual(empreinte(self.cfg.db), self.empreinte_avant)
        # autre nom alors que la base centrale existe : refus, rien n'est écrit
        with self.assertRaises(MigrationRefusee):
            migrer_compte_initial(self.cfg, "Autre entreprise", executer=True)
        self.assertEqual(len(controles_central(self.cfg.central)["entreprises"]), 1)
        # compte rendu sans e-mail en clair
        self.assertNotIn(EMAIL, resume(r) + resume(r2))
        self.assertIn("EXÉCUTÉE", resume(r))

    def test_sauvegarde_conforme_et_sans_ecrasement(self):
        s1 = sauvegarder_base(self.cfg.db)
        s2 = sauvegarder_base(self.cfg.db)
        self.assertNotEqual(s1, s2)
        for s in (s1, s2):
            self.assertEqual(controles_base_metier(s)["compteurs"], self.avant["compteurs"])
            self.assertEqual(empreinte(s), self.empreinte_avant)
        self.assertEqual(empreinte(self.cfg.db), self.empreinte_avant)

    def test_refus_si_base_metier_absente_ou_sans_compte(self):
        cfg2 = config_temporaire()
        with self.assertRaises(MigrationRefusee):
            migrer_compte_initial(cfg2, NOM, executer=False)               # base introuvable
        ouvrir_app(cfg2.db).close()
        with self.assertRaises(MigrationRefusee):
            migrer_compte_initial(cfg2, NOM, executer=False)               # aucun compte legacy
        self.assertFalse(cfg2.central.exists())


# =============================================================================================================
@unittest.skipIf(TestClient is None, "fastapi / httpx non installés (pip install -r requirements-web.txt)")
class TestWebApresMigration(BaseMigration):
    def setUp(self):
        super().setUp()
        from ao_app.web.app import creer_app
        migrer_compte_initial(self.cfg, NOM, executer=True)
        self.central = Central(self.cfg.central)
        self.app = creer_app(self.cfg, self.orch)

    def client(self, connecte=True, extra: dict | None = None) -> "TestClient":
        c = TestClient(self.app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        if connecte:
            r = c.get("/connexion")
            data = {"email": EMAIL, "mot_de_passe": MDP, "csrf": csrf_de(r.text), "suivant": "/", **(extra or {})}
            r = c.post("/connexion", data=data, follow_redirects=False)
            self.assertEqual(r.status_code, 303)
        return c

    def session(self, c: "TestClient") -> dict:
        """Décode le cookie de session signé (même secret que l'application) — lecture seule, pour vérifier son contenu."""
        brut = itsdangerous.TimestampSigner(str(self.cfg.secret)).unsign(c.cookies["ao_session"].encode("utf-8"), max_age=3600)
        return json.loads(base64.b64decode(brut))

    def test_session_contient_entreprise_et_role_depuis_la_base(self):
        c = self.client(extra={"entreprise_id": "2", "role": "admin_site"})      # champs falsifiés par le navigateur : ignorés
        s = self.session(c)["utilisateur"]
        self.assertEqual((s["id"], s["email"], s["entreprise_id"], s["role"]), (1, EMAIL, 1, "admin_site"))
        for chemin in ("/", "/ao", "/campagnes", "/controle", "/campagnes/1"):
            self.assertEqual(c.get(chemin, follow_redirects=False).status_code, 200, chemin)
        self.assertEqual(c.get("/api/campagnes/en-cours").json(), {"campagne_id": None})

    def test_cookie_falsifie_refuse(self):
        c = self.client()
        valeur = c.cookies["ao_session"]
        # altération d'un caractère du contenu signé → signature invalide → session vide → redirection connexion
        c.cookies.set("ao_session", ("A" if valeur[0] != "A" else "B") + valeur[1:])
        r = c.get("/", follow_redirects=False)
        self.assertEqual(r.status_code, 303)

    def test_desactivations_et_changement_d_entreprise(self):
        c = self.client()
        self.assertEqual(c.get("/", follow_redirects=False).status_code, 200)
        # utilisateur désactivé → déconnexion immédiate
        self.central.definir_utilisateur_actif(1, False)
        self.assertEqual(c.get("/", follow_redirects=False).status_code, 303)
        self.assertEqual(c.get("/api/campagnes/en-cours").status_code, 401)
        self.central.definir_utilisateur_actif(1, True)
        self.assertEqual(c.get("/", follow_redirects=False).status_code, 303)      # session effacée : reconnexion nécessaire
        # entreprise désactivée → déconnexion immédiate (et connexion refusée)
        c = self.client()
        self.central.definir_entreprise_active(1, False)
        self.assertEqual(c.get("/ao", follow_redirects=False).status_code, 303)
        r = c.get("/connexion")
        r = c.post("/connexion", data={"email": EMAIL, "mot_de_passe": MDP, "csrf": csrf_de(r.text), "suivant": "/"}, follow_redirects=False)
        self.assertEqual(r.status_code, 200)                                          # page de connexion avec erreur, pas de session
        self.assertIn("Identifiants invalides", r.text)
        self.central.definir_entreprise_active(1, True)
        # changement d'entreprise en base → la session (entreprise 1) n'est plus valide, reconnexion → entreprise 2
        c = self.client()
        e2 = self.central.creer_entreprise("Autre entreprise test")
        cnx = sqlite3.connect(self.cfg.central)
        cnx.execute("UPDATE utilisateurs SET entreprise_id=? WHERE id=1", (e2,))
        cnx.commit()
        cnx.close()
        self.assertEqual(c.get("/", follow_redirects=False).status_code, 303)
        c = self.client()
        self.assertEqual(self.session(c)["utilisateur"]["entreprise_id"], e2)
        self.assertIsNone(self.central.session_valide(1, 1))
        self.assertEqual(self.central.session_valide(1, e2)["entreprise_id"], e2)

    def test_bouton_recherche_sans_compte_ni_fallback(self):
        """Entreprise 1 sans compte dans le coffre et sans AO_APP_ENV_FALLBACK_ENTREPRISE : contexte explicite AWS absent / EMP public
        (jamais le .env) ; campagne rattachée au compte central."""
        c = self.client()
        r = c.get("/")
        r = c.post("/campagnes", data={"profil": "carrelage-faiences-sols-chapes", "csrf": csrf_de(r.text)}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.orch.attendre(10)
        cnx = sqlite3.connect(self.cfg.db)
        try:
            cid = cnx.execute("SELECT max(id) FROM campagnes").fetchone()[0]
            messages = [r[0] for r in cnx.execute("SELECT message FROM evenements WHERE campagne_id=?", (cid,))]
            utilisateur_id = cnx.execute("SELECT utilisateur_id FROM campagnes WHERE id=?", (cid,)).fetchone()[0]
        finally:
            cnx.close()
        self.assertTrue(any("contexte explicite, comptes fournis : aucun ; sans compte : aws (absent), emp (public)" in m for m in messages))
        self.assertFalse(any("mode par défaut" in m for m in messages))
        self.assertEqual(utilisateur_id, 1)                                          # id du compte central (= id legacy ici)

    def test_frein_force_brute_central(self):
        c = self.client(connecte=False)
        for _ in range(5):
            r = c.get("/connexion")
            c.post("/connexion", data={"email": "inconnu@test.invalid", "mot_de_passe": "x", "csrf": csrf_de(r.text)}, follow_redirects=False)
        central_app = self.app.state.ctx.central                  # instance de l'application (frein en mémoire du processus)
        self.assertTrue(central_app.bloque_jusqua("inconnu@test.invalid") > 0)
        self.assertEqual(central_app.bloque_jusqua(EMAIL), 0.0)
        r = c.get("/connexion")
        r = c.post("/connexion", data={"email": "inconnu@test.invalid", "mot_de_passe": "x", "csrf": csrf_de(r.text)}, follow_redirects=False)
        self.assertIn("Trop de tentatives", r.text)


if __name__ == "__main__":
    unittest.main()
