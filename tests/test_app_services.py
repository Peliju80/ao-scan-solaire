"""Normalisation (statistiques, statuts d'affichage, lieu, détection), nettoyage des secrets, authentification, isolation IA."""
import json
import os
import sys
import unittest

from ao_app.services import normalisation as n
from ao_app.services.auth import MAX_ECHECS, Utilisateurs, hacher, verifier
from ao_app.services.redaction import nettoyer, nettoyer_objet

from .util_app import config_temporaire

REF = "2026-09-19T14:00:00+02:00"


def ligne(**kw):
    base = {"cle": "ain:1:org", "plateforme": "ain", "id_plateforme": "1", "etat": "active", "date_limite": "2026-12-01T12:00:00+02:00",
            "profil_correspond": 1, "version_courante": 1, "premiere_detection_le": REF, "derniere_observation_le": REF,
            "donnees_json": json.dumps({"intitule": "École", "lieux_execution": ["01"], "lots": [{"numero": 2, "intitule": "Carrelage", "cpv": ["45431000"]}]}),
            "profil_detail_json": json.dumps({"correspond": True, "criteres": ["mots_cles", "cpv"], "mots_trouves": ["carrelage"], "lots_correspondants": ["Carrelage"], "zone": "certaine"})}
    base.update(kw)
    return base


class TestNormalisation(unittest.TestCase):
    def test_stats_scan(self):
        s = n.stats_scan({"examinees": 47, "retenues": 5, "requetes_http": 9, "duree_s": 31.2}, ["x"], {"nb_nouveau": 1, "nb_identique": 4, "nb_modifie": 0, "nb_cloture": 0, "nb_disparu": 0, "nb_reapparu": 0})
        self.assertEqual((s["examines"], s["retenus"], s["nouveaux"], s["identiques"], s["erreurs"], s["requetes"]), (47, 5, 1, 4, 1, 9))
        s = n.stats_scan({"candidats": 129}, [], None, retenus=87)
        self.assertEqual((s["examines"], s["retenus"], s["nouveaux"]), (129, 87, None))
        self.assertEqual(n.additionner_stats([{"nouveaux": 1, "duree_s": 1.5}, {"nouveaux": 2, "duree_s": None}])["nouveaux"], 3)

    def test_parser_erreur(self):
        e = n.parser_erreur("fiche ain:509921:ad_374: 500 Server Error: Internal Server Error for url: https://a.b/c?d=1")
        self.assertEqual((e["etape"], e["cle"], e["code_http"], e["url"]), ("fiche", "ain:509921:ad_374", 500, "https://a.b/c?d=1"))
        e = n.parser_erreur("liste authentification: ErreurAuthentification: identifiants absents")
        self.assertEqual((e["etape"], e["cle"], e["type_erreur"]), ("liste authentification", None, "ErreurAuthentification"))
        e = n.parser_erreur("rss: HTTPSConnectionPool timeout")
        self.assertEqual((e["etape"], e["cle"], e["code_http"]), ("rss", None, None))
        e = n.parser_erreur("avis aws:CG42-1: UrlInterdite: URL externe interdite")
        self.assertEqual((e["cle"], e["type_erreur"]), ("aws:CG42-1", "UrlInterdite"))

    def test_statut_affichage(self):
        self.assertEqual(n.statut_affichage(ligne(), "NOUVEAU", REF), "NOUVEAU")
        self.assertEqual(n.statut_affichage(ligne(), "MODIFIE", REF), "MODIFIE")
        self.assertEqual(n.statut_affichage(ligne(), "IDENTIQUE", REF), "EN_COURS")
        self.assertEqual(n.statut_affichage(ligne(), None, REF), "EN_COURS")
        self.assertEqual(n.statut_affichage(ligne(date_limite="2026-09-01T12:00:00+02:00"), "NOUVEAU", REF), "EXPIRE")
        self.assertEqual(n.statut_affichage(ligne(etat="cloturee"), None, REF), "CLOTURE")
        self.assertEqual(n.statut_affichage(ligne(etat="disparue"), None, REF), "DISPARU")
        self.assertEqual(n.statut_affichage(ligne(donnees_json=json.dumps({"complement": {"annule": True}})), "NOUVEAU", REF), "ANNULE")
        self.assertEqual(n.statut_affichage(ligne(date_limite=None), "REAPPARU", REF), "REAPPARU")

    def test_enrichir(self):
        e = n.enrichir_consultation(ligne(), "NOUVEAU", REF)
        self.assertEqual(e["statut_libelle"], "Nouveau")
        self.assertEqual(e["lieu"], "01 — Ain")
        self.assertEqual(e["raison"], "mot + CPV")
        self.assertEqual(e["niveau"], "confirme")
        self.assertEqual(e["jours_restants"], 73)
        self.assertEqual(e["lots_pertinents"][0]["numero"], 2)
        self.assertFalse(e["rectificatif"])
        self.assertEqual(e["dce_etat"], "non_telecharge")

    def test_lieu_jamais_invente(self):
        self.assertEqual(n.lieu_affichable({}), "—")
        self.assertEqual(n.lieu_affichable({"organisme_code_postal": "01130", "lieux_execution": []}), "—")     # CP acheteur ≠ lieu du chantier
        self.assertEqual(n.lieu_affichable({"lieu_execution_libelle": "63000 CLERMONT-FERRAND", "lieux_execution": ["63"]}), "63000 CLERMONT-FERRAND")
        self.assertEqual(n.lieu_affichable({"lots": [{"lieu": "Place Fouillat 42780 VIOLAY"}], "lieux_execution": ["42"]}), "Place Fouillat 42780 VIOLAY")
        self.assertEqual(n.lieu_affichable({"lieux_execution": ["FR"]}), "FR — France entière")

    def test_niveau_et_raison(self):
        self.assertEqual(n.niveau_confirmation({"correspond": True, "criteres": ["recherche_serveur"]}), "non_confirme")
        self.assertEqual(n.niveau_confirmation({"correspond": True, "criteres": ["recherche_serveur"], "niveau": "candidat_relaye"}), "candidat_relaye")
        self.assertEqual(n.niveau_confirmation({"correspond": False, "criteres": []}), "hors_profil")
        self.assertEqual(n.raison_detection({"criteres": ["recherche_serveur"]}), "serveur seul")
        self.assertEqual(n.raison_detection({"criteres": ["mots_cles"], "mots_fuzzy": ["faïences"], "sols_seulement": False}), "mot (fuzzy)")
        self.assertEqual(n.raison_detection({"criteres": ["mots_cles"], "sols_seulement": True}), "mot · sols seulement")
        self.assertEqual(n.raison_detection({}), "—")

    def test_rectificatif(self):
        self.assertTrue(n.rectificatif_annonce({"avis": [{"type": "Rectificatif", "numero": "2"}]}))
        self.assertTrue(n.rectificatif_annonce({"complement": {"rectifie": True}}))
        self.assertTrue(n.rectificatif_annonce({"complement": {"url_rectificatif": "https://x"}}))
        self.assertFalse(n.rectificatif_annonce({"avis": [{"type": "Avis initial"}], "complement": {}}))


class TestRedaction(unittest.TestCase):
    def test_motifs(self):
        # JWT synthétique ({"alg":"RS256"}.{"sub":"1234"}.signaturesignature) assemblé à l'exécution pour que le contrôle d'absence de
        # secrets (tests/test_aws.py) ne le prenne pas pour un vrai jeton dans les sources
        jwt_fictif = ".".join(("eyJhbGciOiJSUzI1NiJ9", "eyJzdWIiOiIxMjM0In0", "c2lnbmF0dXJlc2lnbmF0dXJl"))
        t = nettoyer("Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123456789 ; Cookie: PHPSESSID=abc123def456; SERVERID=s1 ; "
                     f"access_token={jwt_fictif} ; password=Sup3rSecret! ; api_key=AKIA1234567890")
        for secret in ("abcdefghijklmnopqrstuvwxyz", "abc123def456", "eyJhbGciOiJSUzI1NiJ9", "Sup3rSecret", "AKIA1234567890"):
            self.assertNotIn(secret, t)
        self.assertIn("***", t)

    def test_valeurs_environnement(self):
        os.environ["TEST_PLATEFORME_PASSWORD"] = "MonMotDePasse-2026"
        os.environ["TEST_PLATEFORME_LOGIN"] = "compte@exemple.fr"
        try:
            t = nettoyer("échec 401 pour compte@exemple.fr avec MonMotDePasse-2026 sur https://exemple")
            self.assertNotIn("MonMotDePasse-2026", t)
            self.assertNotIn("compte@exemple.fr", t)
            self.assertIn("https://exemple", t)
        finally:
            del os.environ["TEST_PLATEFORME_PASSWORD"], os.environ["TEST_PLATEFORME_LOGIN"]

    def test_objet(self):
        o = nettoyer_objet({"headers": {"Authorization": "Bearer x"}, "cookie": "a=b", "message": "token=abcdef123456", "liste": [{"password": "p", "ok": 1}]})
        self.assertNotIn("headers", o)
        self.assertNotIn("cookie", o)
        self.assertEqual(o["liste"], [{"ok": 1}])
        self.assertNotIn("abcdef123456", o["message"])
        self.assertEqual(nettoyer(None), "")


class TestAuth(unittest.TestCase):
    def test_hachage(self):
        h = hacher("mot-de-passe-test")
        self.assertTrue(h.startswith("scrypt$"))
        self.assertNotIn("mot-de-passe-test", h)
        self.assertTrue(verifier("mot-de-passe-test", h))
        self.assertFalse(verifier("autre", h))
        self.assertFalse(verifier("x", "n'importe quoi"))
        self.assertNotEqual(h, hacher("mot-de-passe-test"))      # sel aléatoire

    def test_utilisateurs(self):
        us = Utilisateurs(config_temporaire())
        self.assertEqual(us.nombre(), 0)
        with self.assertRaises(ValueError):
            us.creer("pasunemail", "motdepasse")
        with self.assertRaises(ValueError):
            us.creer("a@b.fr", "court")
        us.creer("Jeanne@Exemple.FR", "motdepasse-ok")
        with self.assertRaises(ValueError):
            us.creer("jeanne@exemple.fr", "motdepasse-ok")
        self.assertEqual(us.authentifier("jeanne@exemple.fr", "motdepasse-ok")["email"], "jeanne@exemple.fr")
        self.assertIsNone(us.authentifier("jeanne@exemple.fr", "faux"))
        self.assertIsNone(us.authentifier("inconnu@exemple.fr", "faux"))
        for _ in range(MAX_ECHECS):
            us.authentifier("jeanne@exemple.fr", "faux")
        self.assertTrue(us.bloque_jusqua("jeanne@exemple.fr"))
        self.assertIsNone(us.authentifier("jeanne@exemple.fr", "motdepasse-ok"))      # bloqué même avec le bon mot de passe
        self.assertTrue(us.changer_mot_de_passe("jeanne@exemple.fr", "nouveau-mot-de-passe"))
        self.assertEqual(us.lister()[0]["email"], "jeanne@exemple.fr")
        self.assertNotIn("mdp_hash", us.lister()[0])


class TestIsolationIA(unittest.TestCase):
    def test_aucun_import_ia_dans_la_collecte(self):
        for m in list(sys.modules):
            if m.startswith("ao_app.ia"):
                del sys.modules[m]
        import ao_app.services.orchestrateur  # noqa: F401
        import ao_app.services.catalogue  # noqa: F401
        import ao_collecte.connecteurs.aws  # noqa: F401
        self.assertFalse([m for m in sys.modules if m.startswith("ao_app.ia")])
        from ao_app.ia import FOURNISSEURS, fournisseur_actif
        self.assertEqual(FOURNISSEURS, {})
        self.assertIsNone(fournisseur_actif())


if __name__ == "__main__":
    unittest.main()
