"""Refonte visuelle (21/09/2026) — HORS LIGNE : la nouvelle présentation (sidebar, cartes, badges, tableaux) ne retire aucun
contrôle fonctionnel. Vérifie la navigation (5 entrées existantes, rien de plus), le bloc session, les colonnes / filtres / actions de
la liste des AO, les blocs de la fiche, et l'absence de toute dépendance externe (CSS, scripts, polices). Connecteurs simulés."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

try:
    from fastapi.testclient import TestClient
except ImportError:                      # pragma: no cover
    TestClient = None

from ao_app.services.orchestrateur import Orchestrateur
from ao_app.web.app import creer_app

from .test_app_interface import CLE, PROFIL, jeu_interface
from .util_app import compte_test, config_temporaire, descripteur_simule, resultat

WEB = Path(__file__).resolve().parents[1] / "src" / "ao_app" / "web"
NAV_ATTENDUE = [("/", "Recherche"), ("/ao", "Appels d'offres"), ("/campagnes", "Campagnes"), ("/controle", "Contrôler un AO"),
                ("/compte/plateformes", "Mon compte")]
COLONNES_AO = ["Statut", "Objet", "Acheteur", "Plateforme", "Dép.", "Lieu", "Publié", "Clôture", "Lots pertinents", "Doublon possible",
               "Rect.", "DCE", "Décision"]


@unittest.skipIf(TestClient is None, "fastapi[testclient] absent")
class TestDesign(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = config_temporaire()
        jeu = jeu_interface()
        desc = {code: descripteur_simule(code, (lambda c: (lambda p, cl, s: resultat(c, jeu[c])))(code)) for code in jeu}
        cls.cfg.ordre_plateformes = list(desc)
        orch = Orchestrateur(cls.cfg, desc)
        orch.lancer(PROFIL, attendre=True)
        compte_test(cls.cfg)
        cls.app = creer_app(cls.cfg, orch)

    def client(self, connecte=True):
        c = TestClient(self.app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        if connecte:
            csrf = re.search(r'name="csrf" value="([^"]+)"', c.get("/connexion").text).group(1)
            c.post("/connexion", data={"email": "test@exemple.fr", "mot_de_passe": "motdepasse-test", "csrf": csrf, "suivant": "/"}, follow_redirects=False)
        return c

    def test_sidebar_navigation_inchangee(self):
        """Sidebar = exactement les 5 entrées existantes (aucune entrée inventée), état actif, session + déconnexion conservés."""
        html = self.client().get("/ao").text
        nav = re.search(r'<nav class="nav"[^>]*>(.*?)</nav>', html, re.S).group(1)
        liens = re.findall(r'<a href="([^"]+)" class="([^"]*)" title="[^"]*">.*?<span>([^<]+)</span></a>', nav, re.S)
        self.assertEqual([(h, t) for h, _, t in liens], NAV_ATTENDUE)
        self.assertEqual([h for h, cl, _ in liens if "actif" in cl], ["/ao"])
        self.assertIn('<aside class="sidebar"', html)
        self.assertIn('class="entreprise" title="Entreprise active (base centrale)"', html)
        self.assertIn("Entreprise test", html); self.assertIn("test@exemple.fr", html)
        self.assertIn('<form method="post" action="/deconnexion" class="inline"><input type="hidden" name="csrf"', html)
        self.assertIn("<span>Déconnexion</span></button>", html)
        # sidebar rétractable (21/09/2026) : bouton visuel + script dédié, aucune route ni requête réseau
        self.assertIn('<button type="button" class="sidebar-basculer" id="sidebar-basculer"', html)
        self.assertIn('<script src="/static/sidebar.js" defer></script>', html)
        js = self.client().get("/static/sidebar.js").text
        self.assertNotIn("fetch(", js); self.assertNotIn("XMLHttpRequest", js); self.assertIn("localStorage", js)
        for interdit in ("Tableau de bord", "Mes alertes", "Statistiques", "Paramètres", ">Aide<"):      # éléments de la maquette, absents d'AO-SCAN
            self.assertNotIn(interdit, html)

    def test_page_connexion_sans_navigation(self):
        html = self.client(connecte=False).get("/connexion").text
        self.assertIn('class="sans-sidebar"', html); self.assertNotIn('<nav class="nav"', html); self.assertNotIn("/deconnexion", html)
        self.assertNotIn("sidebar-basculer", html); self.assertNotIn("sidebar.js", html)
        self.assertIn('<a class="marque" href="/"', html)
        self.assertIn('<input type="email" name="email"', html); self.assertIn('<input type="password" name="mot_de_passe"', html)

    def test_liste_ao_controles_conserves(self):
        html = self.client().get("/ao?etat=tous").text
        entete = re.search(r"<thead><tr>(.*?)</tr></thead>", html, re.S).group(1)
        self.assertEqual(re.findall(r"<th>([^<]*)</th>", entete), COLONNES_AO)
        for champ in ('name="plateforme"', 'name="departement"', 'name="texte"', 'name="jours_min"', 'name="tri"',
                      'name="masquer_non_confirmes"', 'name="inclure_non_retenus"', 'name="etat" value="tous"'):
            self.assertIn(champ, html, champ)
        self.assertIn('id="export-excel" href="/ao/export.xlsx?etat=tous"', html)
        self.assertIn("réinitialiser</a>", html); self.assertIn("<noscript>", html)
        onglets = re.search(r'<div class="onglets">(.*?)</div>', html, re.S).group(1)
        self.assertEqual(len(re.findall(r'data-onglet="', onglets)), 10)                                        # 10 onglets, tous conservés
        self.assertIn('<div class="tableau-conteneur">', html)
        for fam in ("actifs", "nouveaux", "modifies", "clotures", "na", "a_repondre", "deposes", "telecharges", "marches_uniques", "tous"):
            self.assertRegex(onglets, rf'<a class="onglet-{fam}( actif)?" data-onglet="{fam}" href="/ao\?etat={fam}">')       # V2 : icône + couleur, mêmes liens
        self.assertIn('<a class="onglet-tous actif" data-onglet="tous"', onglets)
        for statut in ("na", "a_repondre", "depose", "telecharge"):
            self.assertIn(f'data-statut="{statut}"', html)
        # barre de défilement horizontale collante (21/09/2026) : script dédié à la liste, aucune requête
        self.assertIn('<script src="/static/tableau.js"></script>', html)
        js = self.client().get("/static/tableau.js").text
        self.assertNotIn("fetch(", js); self.assertNotIn("XMLHttpRequest", js); self.assertIn("defilement-h", js)
        clotures = self.client().get("/ao?etat=clotures").text
        self.assertIn('id="tout-cocher"', clotures); self.assertIn('id="bouton-supprimer"', clotures)

    def test_fiche_blocs_conserves(self):
        html = self.client().get(f"/ao/{CLE}").text
        for bloc in ("<p><a href=\"/ao\">", 'class="entete-fiche"', 'id="note-ao"', 'id="nom-repertoire-copier"', 'id="form-note"',
                     "<h2>Consultation</h2>", "Pourquoi cet AO est retenu", "<h2>Lots", "<h2>Rectificatifs et avis</h2>", "<h2>Historique</h2>",
                     "<h2>Diagnostic</h2>", 'class="bouton principal" href=', "Marquer N/A", "Marquer À répondre", "Marquer Déposé",
                     "Marquer Téléchargé", 'src="/static/nom_repertoire.js"'):
            self.assertIn(bloc, html, bloc)

    def test_aucune_dependance_externe(self):
        """CSS et pages sans ressource distante : pas de CDN, de police web ni de script externe."""
        css = (WEB / "static" / "style.css").read_text(encoding="utf-8")
        self.assertNotIn("@import", css); self.assertNotIn("url(http", css); self.assertNotIn("url(//", css)
        for gabarit in (WEB / "templates").glob("*.html"):
            t = gabarit.read_text(encoding="utf-8")
            self.assertNotRegex(t, r'(src|href)="(https?:)?//', gabarit.name)
        base = (WEB / "templates" / "base.html").read_text(encoding="utf-8")
        self.assertIn('<link rel="stylesheet" href="/static/style.css">', base)
        self.assertEqual(base.count("<script src="), 1); self.assertIn('src="/static/sidebar.js"', base)   # seul script commun : sidebar
        for ico in ("i-recherche", "i-ao", "i-campagnes", "i-controle", "i-compte", "i-deconnexion", "i-export"):
            self.assertIn(f'<symbol id="{ico}"', base)


if __name__ == "__main__":
    unittest.main()
