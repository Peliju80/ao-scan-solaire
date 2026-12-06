"""Décisions manuelles N/A et « Téléchargé » (21/09/2026) — HORS LIGNE : catalogue, migration v4, onglet Téléchargés, persistance après
scans (statut conservé + « modifié depuis »), API asynchrone (/api/ao/{cle}/marque), routes de repli sans JavaScript, CSRF, session."""
from __future__ import annotations

import json
import re
import sqlite3
import unittest

try:
    from fastapi.testclient import TestClient
except ImportError:                      # pragma: no cover
    TestClient = None

from ao_app.persistance import VERSION_SCHEMA, ouvrir_app
from ao_app.persistance.migrations import colonnes, version
from ao_app.services.catalogue import Catalogue, Filtres
from ao_app.services.orchestrateur import Orchestrateur

from .util_app import LIMITE_PASSEE, compte_test, config_temporaire, consultation, descripteur_simule, jeu_standard, resultat

PROFIL = "carrelage-faiences-sols-chapes"
CLE = "ain:1:org"                       # « Construction école — lot carrelage » du jeu standard (retenu, en cours)
CLE_2 = "place:10:x7c"                  # « Rénovation gymnase » (retenu)


def csrf_de(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


class Base(unittest.TestCase):
    def setUp(self):
        self.cfg = config_temporaire()
        self.jeu = jeu_standard()
        self.desc = {code: descripteur_simule(code, (lambda c: (lambda p, cl, s: resultat(c, self.jeu[c])))(code)) for code in self.jeu}
        self.cfg.ordre_plateformes = list(self.desc)
        self.orch = Orchestrateur(self.cfg, self.desc)
        self.orch.lancer(PROFIL, attendre=True)
        self.cat = Catalogue(self.cfg)

    def rescan(self):
        self.orch.lancer(PROFIL, attendre=True)

    def modifier_ao(self):
        """Le prochain scan renvoie l'AO avec une nouvelle date limite → MODIFIE (nouvelle version)."""
        self.jeu["ain"][0] = consultation("ain", 1, "Construction école — lot carrelage", lots=["Gros œuvre", "Carrelage faïence"],
                                          cpv=["45431000"], date_limite="2026-12-15T12:00:00+02:00")


class TestCatalogue(Base):
    def test_migration_v4(self):
        cnx = ouvrir_app(self.cfg.db)
        self.assertEqual(version(cnx), VERSION_SCHEMA)
        self.assertGreaterEqual(VERSION_SCHEMA, 4)
        self.assertTrue({"utilisateur_id", "entreprise_id"} <= colonnes(cnx, "telechargements_dce"))
        self.assertIn("entreprise_id", colonnes(cnx, "avis_utilisateur"))
        cnx.close()

    def test_na_et_telecharge_independants_et_persistants(self):
        self.assertTrue(self.cat.definir_telecharge(CLE, utilisateur_id=1, entreprise_id=1))
        self.assertTrue(self.cat.definir_na(CLE_2, utilisateur_id=1, entreprise_id=1))
        self.assertFalse(self.cat.definir_telecharge("ain:999:org"))                 # AO inconnu
        cat2 = Catalogue(self.cfg)                                                  # « redémarrage » : relecture en base
        m = cat2.marques(CLE)
        self.assertEqual((m["na"], m["telecharge"], m["telecharge_modifie_depuis"]), (False, True, False))
        self.assertEqual((cat2.marques(CLE_2)["na"], cat2.marques(CLE_2)["telecharge"]), (True, False))
        cnx = sqlite3.connect(self.cfg.db)
        cnx.row_factory = sqlite3.Row
        d = dict(cnx.execute("SELECT * FROM telechargements_dce WHERE cle=?", (CLE,)).fetchone())
        cnx.close()
        self.assertEqual((d["etat"], d["version_consultation"], d["utilisateur_id"], d["entreprise_id"]), ("telecharge", 1, 1, 1))
        self.assertTrue(d["mis_a_jour_le"])
        # les deux marques peuvent coexister ; retrait de chacune
        self.assertTrue(self.cat.definir_na(CLE))
        self.assertEqual((self.cat.marques(CLE)["na"], self.cat.marques(CLE)["telecharge"]), (True, True))
        self.assertTrue(self.cat.retirer_na(CLE))
        self.assertFalse(self.cat.retirer_na(CLE))
        self.assertTrue(self.cat.retirer_telecharge(CLE))
        self.assertFalse(self.cat.retirer_telecharge(CLE))
        self.assertEqual((self.cat.marques(CLE)["na"], self.cat.marques(CLE)["telecharge"]), (False, False))
        self.assertIsNone(self.cat.marques("inconnue:1:x"))

    def test_onglets_et_compteurs(self):
        self.cat.definir_telecharge(CLE)
        self.cat.definir_na(CLE_2)

        def cles(onglet):
            return {e["cle"] for e in self.cat.lister(Filtres(etat=onglet))["resultats"]}
        self.assertNotIn(CLE, cles("actifs")); self.assertNotIn(CLE, cles("nouveaux"))            # téléchargé : plus « à traiter »
        self.assertIn(CLE, cles("telecharges")); self.assertIn(CLE, cles("tous"))
        self.assertNotIn(CLE_2, cles("actifs")); self.assertIn(CLE_2, cles("na")); self.assertNotIn(CLE_2, cles("telecharges"))
        compteurs = self.cat.lister(Filtres(etat="actifs"))["compteurs"]
        self.assertEqual((compteurs["telecharges"], compteurs["na"]), (1, 1))
        self.assertEqual(compteurs["actifs"], compteurs["tous"] - 2 - len([e for e in self.cat.lister(Filtres(etat="tous"))["resultats"] if e["statut"] in ("EXPIRE", "CLOTURE", "DISPARU", "ANNULE")]))
        acc = self.cat.compteurs_accueil()
        self.assertEqual(acc["actifs"], compteurs["actifs"])

    def test_telecharge_conserve_apres_modification_et_signale(self):
        self.cat.definir_telecharge(CLE)
        self.modifier_ao()
        self.rescan()                                                               # le scan ne touche jamais la table
        m = self.cat.marques(CLE)
        self.assertEqual((m["telecharge"], m["telecharge_modifie_depuis"], m["statut"]), (True, True, "MODIFIE"))
        cles_modifies = {e["cle"] for e in self.cat.lister(Filtres(etat="modifies"))["resultats"]}
        self.assertIn(CLE, cles_modifies)                                           # reste visible dans Modifiés
        self.assertNotIn(CLE, {e["cle"] for e in self.cat.lister(Filtres(etat="actifs"))["resultats"]})
        e = next(x for x in self.cat.lister(Filtres(etat="telecharges"))["resultats"] if x["cle"] == CLE)
        self.assertTrue(e["telecharge_modifie_depuis"])
        fiche = self.cat.fiche(CLE)
        self.assertTrue(fiche["telecharge"] and fiche["telecharge_modifie_depuis"] and fiche["telecharge_depuis"])
        # re-marquer « Téléchargé » après avoir récupéré le nouveau dossier efface le signal
        self.cat.definir_telecharge(CLE)
        self.assertFalse(self.cat.marques(CLE)["telecharge_modifie_depuis"])
        # scan identique : statuts N/A et Téléchargé toujours là
        self.cat.definir_na(CLE_2)
        self.rescan()
        self.assertTrue(self.cat.marques(CLE)["telecharge"] and self.cat.marques(CLE_2)["na"])

    def test_dans_vue_selon_filtres(self):
        self.cat.definir_telecharge(CLE)
        self.assertFalse(self.cat.marques(CLE, Filtres(etat="actifs"))["dans_vue"])
        self.assertTrue(self.cat.marques(CLE, Filtres(etat="telecharges"))["dans_vue"])
        self.assertTrue(self.cat.marques(CLE, Filtres(etat="tous"))["dans_vue"])
        self.assertFalse(self.cat.marques(CLE, Filtres(etat="tous", plateforme="place"))["dans_vue"])
        self.assertFalse(self.cat.marques(CLE, Filtres(etat="tous", texte="introuvable-xyz"))["dans_vue"])
        self.assertTrue(self.cat.marques(CLE, Filtres(etat="tous", texte="carrelage"))["dans_vue"])

    def test_suppression_nettoie_le_statut(self):
        cle_close = "ain:3:org"                                                     # clôturée dans le jeu standard
        self.cat.definir_telecharge(cle_close)
        self.assertEqual(self.cat.supprimer([cle_close])["nombre"], 1)
        cnx = sqlite3.connect(self.cfg.db)
        self.assertEqual(cnx.execute("SELECT count(*) FROM telechargements_dce WHERE cle=?", (cle_close,)).fetchone()[0], 0)
        cnx.close()


@unittest.skipIf(TestClient is None, "fastapi / httpx non installés")
class TestWeb(Base):
    def setUp(self):
        super().setUp()
        from ao_app.web.app import creer_app
        compte_test(self.cfg, "test@exemple.fr", "motdepasse-test")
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

    def test_api_marque(self):
        c = self.client()
        r = self.marquer(c, CLE, "telecharge", "definir")
        self.assertEqual(r.status_code, 200, r.text)
        j = r.json()
        self.assertEqual((j["ok"], j["telecharge"], j["na"], j["dans_vue"]), (True, True, False, False))     # onglet Actifs : la ligne sort
        self.assertEqual(j["compteurs"]["telecharges"], 1)
        self.assertEqual(j["message"], "AO marqué Téléchargé.")
        j = self.marquer(c, CLE_2, "na", "definir", filtres="?etat=tous").json()
        self.assertEqual((j["na"], j["dans_vue"]), (True, True))                                              # onglet Tous : reste visible
        j = self.marquer(c, CLE_2, "na", "retirer").json()
        self.assertEqual((j["ok"], j["na"], j["dans_vue"]), (True, False, True))
        j = self.marquer(c, CLE, "telecharge", "retirer", filtres="?etat=telecharges").json()
        self.assertEqual((j["telecharge"], j["dans_vue"]), (False, False))
        # AO téléchargé puis modifié : signalé dans la réponse
        self.marquer(c, CLE, "telecharge", "definir")
        self.modifier_ao(); self.rescan()
        j = self.marquer(c, CLE, "na", "retirer", filtres="?etat=modifies").json()                          # simple relecture d'état
        self.assertEqual((j["telecharge"], j["telecharge_modifie_depuis"], j["dans_vue"]), (True, True, True))

    def test_api_erreurs_neutres(self):
        c = self.client()
        r = self.marquer(c, CLE, "telecharge", "definir", csrf="faux")
        self.assertEqual((r.status_code, r.json()["ok"]), (403, False))
        self.assertIn("expiré", r.json()["erreur"])
        self.assertEqual(self.marquer(c, CLE, "supprimer", "definir").status_code, 400)
        self.assertEqual(self.marquer(c, CLE, "na", "exploser").status_code, 400)
        r = self.marquer(c, "inconnue:1:x", "telecharge", "definir")
        self.assertEqual((r.status_code, r.json()["erreur"]), (404, "Appel d'offres inconnu."))
        self.assertFalse(self.cat.marques(CLE)["telecharge"])                                              # rien enregistré
        anonyme = TestClient(self.app)
        self.assertEqual(anonyme.post(f"/api/ao/{CLE}/marque", data={"statut": "na", "action": "definir", "csrf": "x"}).status_code, 401)
        for r in (self.marquer(c, CLE, "telecharge", "definir", csrf="faux"),):
            self.assertNotIn("Traceback", r.text); self.assertNotIn("sqlite", r.text.lower())

    def test_page_liste_et_fiche(self):
        c = self.client()
        html = c.get("/ao?etat=actifs").text
        self.assertIn('data-onglet="telecharges"', html)
        self.assertIn('id="tableau-ao" data-onglet="actifs" data-filtres="?etat=actifs"', html)
        self.assertIn(f'data-cle="{CLE}"', html)
        self.assertIn('class="lien-action js-marque" data-statut="telecharge" data-action="definir"', html)
        self.assertIn(f'formaction="/ao/{CLE}/telecharge"', html)
        # repli sans JavaScript : POST classique + redirection vers la page courante
        r = c.post(f"/ao/{CLE}/telecharge", data={"csrf": csrf_de(html), "retour": "/ao?etat=actifs"}, follow_redirects=False)
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/ao?etat=actifs"))
        html = c.get("/ao?etat=telecharges").text
        self.assertIn('<span class="badge telecharge"', html)
        self.assertIn(f'formaction="/ao/{CLE}/telecharge/retirer"', html)
        self.assertIn('class="lien-action js-marque actif" data-statut="telecharge" data-action="retirer" aria-pressed="true"', html)   # bouton compact (21/09)
        self.assertIn("récupéré", html)
        self.assertNotIn(f'data-cle="{CLE}"', c.get("/ao?etat=actifs").text)                                 # plus dans Actifs
        fiche = c.get(f"/ao/{CLE}").text
        self.assertIn("Retirer le statut Téléchargé", fiche)
        self.assertIn("Statut manuel Téléchargé depuis le", fiche)
        r = c.post(f"/ao/{CLE}/telecharge/retirer", data={"csrf": csrf_de(fiche)}, follow_redirects=True)
        self.assertIn("Marquer Téléchargé", r.text)
        # CSRF manquant sur le repli : rien n'est enregistré
        c.post(f"/ao/{CLE}/telecharge", data={"csrf": "faux"}, follow_redirects=False)
        self.assertFalse(self.cat.marques(CLE)["telecharge"])

    def test_marque_cliquable(self):
        html = self.client().get("/").text
        self.assertIn('<a class="marque" href="/" title="AO-SCAN — accueil / recherche" aria-label="AO-SCAN — accueil / recherche">', html)


if __name__ == "__main__":
    unittest.main()
