"""Étape 4 (22/09/2026) : recherche B AWS Solutions (``must_CPV``) pilotée par le profil — ``aws_cpv_serveur`` — HORS LIGNE.

Sémantique : champ ABSENT (``None``) → liste historique de la plateforme (profil pilote entreprise pilote strictement inchangé) ;
``[]`` → aucune recherche CPV serveur (Helios v1 : mots seulement) ; liste non vide → exactement ces codes.
Le champ ne joue aucun rôle dans la qualification (mots, CPV métier, lots, exclusions). Client AWS factice : aucune requête réseau,
aucun jeton, aucun appel Keycloak.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from ao_collecte.aws import recherche as aws_recherche
from ao_collecte.aws.plateforme import PLATEFORME_AWS
from ao_collecte.aws.recherche import RechercheAws, criteres_depuis_profil
from ao_collecte.connecteurs import ain, aws
from ao_collecte.mpe.modele import Consultation, Lot
from ao_collecte.profil_metier import ProfilMetier

RACINE = Path(__file__).resolve().parents[1]
PILOTE_JSON = RACINE / "tests" / "fixtures" / "profils" / "carrelage-faiences-sols-chapes.json"
HELIOS_JSON = RACINE / "profils" / "metiers" / "photovoltaique-solaire.json"
CPV_HISTORIQUES = ["45430000", "45431000", "45262321", "44112200", "45432100"]       # valeurs RÉELLES de PlateformeAws.cpv_serveur (figées)
MOTS_PILOTE = ["carrelage", "faience", "sols", "chape"]


class ClientFactice:
    """Reçoit les corps de recherche (aucun réseau) et renvoie une page vide."""

    def __init__(self):
        self.corps: list[dict] = []

    def rechercher(self, corps: dict) -> dict:
        self.corps.append(corps)
        return {"content": [], "totalElements": 0, "totalPages": 1, "last": True}


def profil_fictif(**champs) -> ProfilMetier:
    d = {"code": "zz-fictif-aws", "libelle": "fictif", "mots_cles": ["testmotfictif"], "categorie": "Travaux", "departements": ["01"]}
    d.update(champs)
    chemin = Path(tempfile.mkdtemp(prefix="ao_profil_aws_")) / "zz-fictif-aws.json"
    chemin.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    return ProfilMetier.charger(chemin)


class TestChampAwsCpvServeur(unittest.TestCase):
    def test_chargement_absent_vide_liste(self):
        self.assertIsNone(ain.charger_profil_pilote().aws_cpv_serveur)                    # entreprise pilote : champ absent
        self.assertEqual(ProfilMetier.charger(HELIOS_JSON).aws_cpv_serveur, [])            # Helios : []
        self.assertIsNone(profil_fictif().aws_cpv_serveur)
        self.assertEqual(profil_fictif(aws_cpv_serveur=["12345678"]).aws_cpv_serveur, ["12345678"])
        self.assertNotIn("aws_cpv_serveur", PILOTE_JSON.read_text(encoding="utf-8"))       # JSON pilote non modifié

    def test_plateforme_historique_inchangee(self):
        self.assertEqual(list(PLATEFORME_AWS.cpv_serveur), CPV_HISTORIQUES)
        self.assertEqual((PLATEFORME_AWS.region_serveur, PLATEFORME_AWS.domaine_serveur), ("84", ("Travaux",)))

    # ---- 1. entreprise pilote : strictement identique à avant ------------------------------------------------------------------
    def test_pilote_criteres_aws_identiques(self):
        c = dataclasses.asdict(criteres_depuis_profil(ain.charger_profil_pilote()))
        self.assertEqual(c, {"mots": MOTS_PILOTE, "cpv": CPV_HISTORIQUES, "region": "84", "departements": [], "domaine": ("Travaux",),
                             "en_cours_seulement": True})
        self.assertEqual(criteres_depuis_profil(None).cpv, CPV_HISTORIQUES)                # sans profil : historique aussi
        self.assertEqual(aws.options_aws(ain.charger_profil_pilote()).criteres.cpv, CPV_HISTORIQUES)
        client = ClientFactice()
        RechercheAws(client).executer(criteres_depuis_profil(ain.charger_profil_pilote()))
        self.assertEqual([("must_CPV" in c["criteres"], c["criteres"].get("must_CPV")) for c in client.corps],
                         [(False, None), (True, CPV_HISTORIQUES)])                          # A (mots) puis B (5 CPV), comme avant
        self.assertEqual(client.corps[0]["criteres"]["objet"], MOTS_PILOTE)

    # ---- 2. Helios : aucune recherche CPV serveur -------------------------------------------------------------------------
    def test_helios_sans_recherche_cpv(self):
        h = ProfilMetier.charger(HELIOS_JSON)
        c = dataclasses.asdict(criteres_depuis_profil(h))
        self.assertEqual(c, {"mots": ["solaire", "photovoltaique"], "cpv": [], "region": "84", "departements": [], "domaine": ("Travaux",),
                             "en_cours_seulement": True})
        self.assertEqual(aws_recherche.mots_serveur(h), ["solaire", "photovoltaique"])    # normalisation réelle AWS (sans accent, singulier)
        for code in CPV_HISTORIQUES:
            self.assertNotIn(code, c["cpv"])
        self.assertNotIn("45432100", json.dumps(c))
        client = ClientFactice()
        RechercheAws(client).executer(criteres_depuis_profil(h))
        self.assertEqual(len(client.corps), 1)                                             # recherche A seulement
        crit = client.corps[0]["criteres"]
        self.assertEqual((crit["objet"], crit["domaine"], crit["localisation_region"], crit["localisation_pays"]),
                         (["solaire", "photovoltaique"], ["Travaux"], ["84"], ["FR"]))
        self.assertNotIn("must_CPV", crit)
        self.assertNotIn("4543", json.dumps(client.corps)); self.assertNotIn("45262321", json.dumps(client.corps))
        self.assertEqual(aws.options_aws(h).criteres.cpv, [])

    # ---- 3. profil fictif : exactement ses codes --------------------------------------------------------------------------
    def test_profil_fictif_cpv_personnalise(self):
        p = profil_fictif(aws_cpv_serveur=["12345678"])
        c = criteres_depuis_profil(p)
        self.assertEqual((c.cpv, c.mots), (["12345678"], ["testmotfictif"]))
        client = ClientFactice()
        RechercheAws(client).executer(c)
        self.assertEqual([c["criteres"].get("must_CPV") for c in client.corps], [None, ["12345678"]])
        self.assertNotIn("45431000", json.dumps(client.corps))
        p2 = profil_fictif(aws_cpv_serveur=["12345678", "87654321"])
        self.assertEqual(criteres_depuis_profil(p2).cpv, ["12345678", "87654321"])
        self.assertEqual(criteres_depuis_profil(profil_fictif()).cpv, CPV_HISTORIQUES)     # fictif sans champ : historique

    # ---- aucun effet sur la qualification ------------------------------------------------------------------------------
    def test_sans_effet_sur_la_qualification(self):
        def verdict(p):
            c = Consultation(plateforme="t", id=1, org="o", intitule="Réfection des sols", objet="Réfection des sols", categorie="Travaux",
                             lieux_execution=["01"], lots=[Lot(numero=1, intitule="Carrelage faïence", cpv=["45431000"])], sources=["lots"])
            c.nb_lots = 1
            return p.appliquer(c)
        base = json.loads(PILOTE_JSON.read_text(encoding="utf-8"))
        avec = profil_fictif(**{**base, "aws_cpv_serveur": []})
        sans = profil_fictif(**base)
        self.assertEqual(verdict(avec), verdict(sans))
        self.assertTrue(verdict(avec)["correspond"])
        self.assertEqual(hashlib.sha256(PILOTE_JSON.read_bytes()).hexdigest(), "115a321b5846284f8420501d2edda127f44ed07c93e799ae64a64153576d9537")


if __name__ == "__main__":
    unittest.main()
