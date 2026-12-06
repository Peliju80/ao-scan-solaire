"""Nom de répertoire proposé sur la fiche AO (21/09/2026) : règle déterministe « (JJ-MM) Acheteur - Projet - Ville », abréviations
du cahier des charges, ville non répétée, nom valide sous Windows, données manquantes, limite de longueur. Hors ligne, 0 token."""
import re
import shutil
import unittest
from pathlib import Path

try:
    from fastapi.testclient import TestClient
except ImportError:
    TestClient = None

from ao_app.persistance import ouvrir_app
from ao_app.services.nom_repertoire import (ABREVIATIONS, LONGUEUR_MAX, abreger, composer_nom_repertoire, extraire_ville,
                                            generer_nom_repertoire, nettoyer_acheteur, nettoyer_windows, prefixe_date,
                                            raccourcir_projet, ville_redondante)
from ao_app.services.orchestrateur import Orchestrateur
from ao_collecte.mpe.modele import Lot

from .util_app import LIMITE_LOIN, compte_test, config_temporaire, consultation, descripteur_simule, jeu_standard, resultat

PROFIL = "carrelage-faiences-sols-chapes"
DATE = "2026-09-21T12:00:00+02:00"
INTERDITS = '<>:"/\\|?*'


def fiche(acheteur=None, intitule=None, date_limite=DATE, ville=None, objet=None, donnees=None):
    return generer_nom_repertoire({"acheteur": acheteur, "intitule": intitule, "objet": objet, "date_limite": date_limite,
                                   "donnees": donnees or {}}, ville=ville)


class TestExemplesDuCahierDesCharges(unittest.TestCase):
    def test_a_ville_de_bourgoin_jallieu(self):
        nom = fiche("Ville de Bourgoin-Jallieu", "Réhabilitation d'un local commercial en Dojo", DATE, ville="Bourgoin-Jallieu")
        self.assertEqual(nom, "(21-09) Ville Bourgoin-Jallieu - Réhab local ccial en Dojo")
        self.assertEqual(nom.count("Bourgoin-Jallieu"), 1)                  # la ville n'est pas répétée à la fin
        self.assertTrue(nom.startswith("(21-09) "))
        self.assertNotIn("2026", nom)

    def test_a_ville_extraite_du_lieu_du_lot(self):
        """Données réelles AWS : lieu = département, ville dans l'adresse du 1er lot."""
        donnees = {"lieu_execution_libelle": "FRK24 - Isère", "lots": [{"lieu": "2-8 passage Dolbeau 38300 Bourgoin-jallieu"}]}
        nom = fiche("Ville de Bourgoin-Jallieu", "Réhabilitation d'un local commercial en Dojo", DATE, donnees=donnees)
        self.assertEqual(nom, "(21-09) Ville Bourgoin-Jallieu - Réhab local ccial en Dojo")

    def test_b_lyon_metropole_habitat(self):
        nom = fiche("Lyon Métropole Habitat",
                    "Restructuration d'un EHPAD en résidence senior de 38 logements avec création de 2 locaux d'activités",
                    "2026-09-21T17:00:00+02:00", ville="Lyon 3")
        for attendu in ("(21-09)", "Lyon Métropole Habitat", "Restruct", "EHPAD", "rés.", "38 lgt", "Lyon 3"):
            self.assertIn(attendu, nom)
        self.assertTrue(nom.endswith(" - Lyon 3"))
        self.assertLessEqual(len(nom), LONGUEUR_MAX)

    def test_b_intitule_reel_aws_avec_prefixes_de_localisation(self):
        """Intitulé réel : « Lyon (69003) - Résidence Villette d'Or - 34 avenue Georges Pompidou - Restructuration… » ;
        ville « Lyon 3 » déduite du code postal 69003 du lot."""
        intitule = ("Lyon (69003) - Résidence Villette d’Or - 34 avenue Georges Pompidou - Restructuration d'un EHPAD en résidence "
                    "senior de 38 logements avec création de 2 locaux d'activités")
        donnees = {"lots": [{"lieu": "34 avenue Georges Pompidou 69003 Lyon FRK26 - Rhône"}]}
        nom = fiche("Lyon Métropole Habitat", intitule, "2026-09-21T17:00:00+02:00", donnees=donnees)
        self.assertEqual(nom, "(21-09) Lyon Métropole Habitat - Restruct EHPAD en rés. senior 38 lgt avec création 2 locaux activités - Lyon 3")
        self.assertNotIn("Villette", nom)                                   # segments de localisation / sans action retirés
        self.assertNotIn("Pompidou", nom)


class TestVilleNonRepetee(unittest.TestCase):
    def test_c_mairie(self):
        nom = fiche("Mairie de Meyzieu", "Rénovation du groupe scolaire", DATE, ville="Meyzieu")
        self.assertEqual(nom, "(21-09) Mairie Meyzieu - Rénov GS")
        self.assertEqual(nom.count("Meyzieu"), 1)

    def test_d_commune(self):
        nom = fiche("Commune de Saint-Priest", "Extension du gymnase", DATE, ville="Saint-Priest")
        self.assertEqual(nom, "(21-09) Commune Saint-Priest - Ext. gymnase")
        self.assertEqual(nom.count("Saint-Priest"), 1)
        # variantes : sans « de », en capitales, apostrophe
        self.assertEqual(fiche("COMMUNE DE FRANCHEVILLE", "Aménagement de l'EAJE", DATE, ville="Francheville"),
                         "(21-09) COMMUNE FRANCHEVILLE - Aménagement EAJE")
        self.assertEqual(fiche("Commune d'Huez", "Extension des vestiaires", DATE, ville="Huez"), "(21-09) Commune Huez - Ext. vestiaires")
        self.assertEqual(fiche("Commune Amplepuis", "Agrandissement du centre de santé", DATE, ville="Amplepuis"),
                         "(21-09) Commune Amplepuis - Agrandissement centre santé")

    def test_d_acheteur_egal_a_la_ville(self):
        self.assertEqual(fiche("Les Haies", "Construction d'un restaurant multi services", DATE, ville="Les Haies"),
                         "(21-09) Les Haies - Construction resto multi services")

    def test_e_acheteur_prive_ou_institutionnel_conserve_la_ville(self):
        self.assertEqual(fiche("Lyon Métropole Habitat", "Réhabilitation de 80 logements", DATE, ville="Lyon"),
                         "(21-09) Lyon Métropole Habitat - Réhab 80 lgt - Lyon")
        self.assertEqual(fiche("OPHIS", "Construction d'une caserne de gendarmerie", DATE, ville="Romagnat"),
                         "(21-09) OPHIS - Construction caserne gendarmerie - Romagnat")
        self.assertTrue(fiche("Centre Hospitalier de Valence", "Réhabilitation du bâtiment V120", DATE, ville="Valence").endswith(" - Valence"))

    def test_ville_deja_citee_dans_le_projet(self):
        nom = fiche("Département de la Savoie", "Travaux de restructuration du collège de Bissy à Chambéry (73)", DATE, ville="Chambéry")
        self.assertEqual(nom, "(21-09) DPT Savoie - Restruct collège Bissy à Chambéry")

    def test_ville_redondante(self):
        self.assertTrue(ville_redondante("Ville Bourgoin-Jallieu", "Réhab local", "Bourgoin-Jallieu"))
        self.assertTrue(ville_redondante("VILLE DE MONTROND LES BAINS", "Construction préau", "Montrond-les-Bains"))
        self.assertFalse(ville_redondante("Lyon Métropole Habitat", "Restruct EHPAD", "Lyon 3"))
        self.assertFalse(ville_redondante("Ville de Lyon", "Restruct EHPAD", "Lyon 3"))         # l'arrondissement précise
        self.assertFalse(ville_redondante("Habitat et Métropole Saint-Etienne", "Réhab 11 lgt", "Saint-Etienne"))
        self.assertTrue(ville_redondante(None, "Réhab bât. V120 hôpital Villeneuve Berg", "Villeneuve-de-Berg"))


class TestNettoyageWindows(unittest.TestCase):
    def test_f_caracteres_interdits(self):
        nom = fiche('Acheteur: "Test" <SA>', 'Réfection des sols "cuisine" / réfectoire \\ salle ? * | fin<>', DATE, ville="Lyon")
        for c in INTERDITS:
            self.assertNotIn(c, nom, nom)
        self.assertNotIn("  ", nom)
        self.assertNotIn(" - - ", nom)
        self.assertFalse(nom.endswith((" ", ".")))
        self.assertIn("Réfection sols", nom)
        self.assertIn("cuisine - réfectoire - salle", nom)                   # « / » et « \ » deviennent un séparateur lisible

    def test_f_nettoyer_windows(self):
        self.assertEqual(nettoyer_windows(' Réhab  "Le Clos"  -  - Lyon . ', final=True), "Réhab Le Clos - Lyon")
        self.assertEqual(nettoyer_windows("Ext. bât.", final=True), "Ext. bât")   # jamais de point final (Windows le retire)
        self.assertEqual(nettoyer_windows("Ext. bât."), "Ext. bât.")                # composant intermédiaire : « bât. » conservé
        self.assertEqual(nettoyer_windows("a/b\\c<d>e:f|g?h*i"), "a - b - c d e f g h i")
        self.assertEqual(nettoyer_windows("Éléonore çà — è"), "Éléonore çà — è")   # accents conservés

    def test_accents_conserves(self):
        nom = fiche("Ville de Décines-Charpieu", "Réhabilitation du bâtiment de la crèche « Les Câlins »", DATE, ville="Décines-Charpieu")
        self.assertEqual(nom, "(21-09) Ville Décines-Charpieu - Réhab bât. crèche Les Câlins")


class TestDonneesManquantes(unittest.TestCase):
    INTERDITS_TEXTE = ("None", "null", "N/A", "inconnu", "—")

    def _verifier(self, nom):
        for mot in self.INTERDITS_TEXTE:
            self.assertNotIn(mot, nom, nom)
        self.assertFalse(nom.startswith((" ", "-")) or nom.endswith((" ", "-", ".")), nom)

    def test_g_sans_ville(self):
        nom = fiche("OPHIS", "Réhabilitation de 19 logements", DATE)
        self.assertEqual(nom, "(21-09) OPHIS - Réhab 19 lgt"); self._verifier(nom)

    def test_g_sans_acheteur(self):
        for acheteur in (None, "", "—"):
            nom = fiche(acheteur, "Réhabilitation de 19 logements", DATE, ville="Taulignan")
            self.assertEqual(nom, "(21-09) Réhab 19 lgt - Taulignan"); self._verifier(nom)

    def test_g_sans_date(self):
        for date in (None, "", "pas une date", "2026-13-45", "31/02/2026"):
            nom = fiche("OPHIS", "Réhabilitation de 19 logements", date, ville="Taulignan")
            self.assertEqual(nom, "OPHIS - Réhab 19 lgt - Taulignan", date); self._verifier(nom)
        self.assertIsNone(prefixe_date(None)); self.assertIsNone(prefixe_date("n/a"))
        self.assertEqual(prefixe_date("21/09/2026"), "(21-09)"); self.assertEqual(prefixe_date("2026-10-05T16:00:00+02:00"), "(05-10)")
        self.assertEqual(prefixe_date("2026-01-03"), "(03-01)")

    def test_g_sans_intitule(self):
        self.assertEqual(fiche("OPHIS", None, DATE, ville="Taulignan"), "(21-09) OPHIS - Taulignan")
        self.assertEqual(fiche("OPHIS", "(sans intitulé)", DATE, ville="Taulignan", objet="Rénovation du bâtiment"),
                         "(21-09) OPHIS - Rénov bât. - Taulignan")
        self.assertEqual(fiche(None, None, None), "")
        self.assertEqual(fiche(None, None, None, donnees={"lots": [{"lieu": None}]}), "")
        self.assertEqual(generer_nom_repertoire({}), "")

    def test_g_ville_jamais_inventee(self):
        self.assertIsNone(extraire_ville({"lieu_execution_libelle": "FRK24 - Isère"}, "Réhabilitation de 19 logements"))
        self.assertIsNone(extraire_ville({"lieu_execution_libelle": "38"}, None))
        self.assertIsNone(extraire_ville({"lieu_execution_libelle": "France Métropolitaine"}, None))
        self.assertIsNone(extraire_ville({"lieu_execution_libelle": "03100"}, None))
        self.assertIsNone(extraire_ville({"lieu_execution_libelle": None, "lots": [{"lieu": "9 Rue de l'Eglise"}]}, None))
        self.assertIsNone(extraire_ville({}, None))
        self.assertIsNone(extraire_ville(None, "Construction de 4 logements (38300)"))


class TestStructuresNormalisees(unittest.TestCase):
    """Le générateur reçoit le dictionnaire de ``normalisation.enrichir_consultation`` (ligne ``consultations`` → fiche) : pour chaque
    plateforme, un intitulé ou un objet suffit ; les autres champs manquants n'annulent jamais la génération."""

    @staticmethod
    def ligne(plateforme, intitule=None, organisme=None, date_limite=None, donnees=None):
        import json
        return {"cle": f"{plateforme}:1:org", "plateforme": plateforme, "intitule": intitule, "organisme": organisme, "date_limite": date_limite,
                "donnees_json": json.dumps(donnees or {}), "profil_detail_json": "{}", "etat": "active", "version_courante": 1}

    def test_partiel_par_plateforme(self):
        from ao_app.services.normalisation import enrichir_consultation
        for p in ("ain", "place", "achatpublic", "emp", "aws"):
            complet = enrichir_consultation(self.ligne(p, "Réhabilitation de 19 logements", "Ville de Vichy", DATE,
                                                       {"lieu_execution_libelle": "03200 VICHY"}))
            self.assertEqual(generer_nom_repertoire(complet), "(21-09) Ville Vichy - Réhab 19 lgt", p)
            self.assertEqual(generer_nom_repertoire(enrichir_consultation(self.ligne(p, "Réhabilitation de 19 logements", "OPHIS", DATE, {"lots": [{"lieu": "63000 Clermont-Ferrand"}]}))),
                             "(21-09) OPHIS - Réhab 19 lgt - Clermont-Ferrand", p)                    # date + acheteur + projet + ville
            self.assertEqual(generer_nom_repertoire(enrichir_consultation(self.ligne(p, "Réhabilitation de 19 logements", "OPHIS", DATE))),
                             "(21-09) OPHIS - Réhab 19 lgt", p)                                       # sans ville
            self.assertEqual(generer_nom_repertoire(enrichir_consultation(self.ligne(p, "Réhabilitation de 19 logements", "OPHIS"))),
                             "OPHIS - Réhab 19 lgt", p)                                               # sans date
            self.assertEqual(generer_nom_repertoire(enrichir_consultation(self.ligne(p, "Réhabilitation de 19 logements"))),
                             "Réhab 19 lgt", p)                                                       # projet seul (acheteur « — » ignoré)
            self.assertEqual(generer_nom_repertoire(enrichir_consultation(self.ligne(p, None, None, None, {"objet": "Rénovation du gymnase"}))),
                             "Rénov gymnase", p)                                                      # objet seul, intitulé absent
            self.assertEqual(generer_nom_repertoire(enrichir_consultation(self.ligne(p))), "", p)     # rien d'exploitable : vide, sans erreur

    def test_objet_administratif_et_lieu_dans_les_lots(self):
        """Structure de aws:MPI-1846826 : objet = texte administratif, ville uniquement dans l'adresse des lots."""
        from ao_app.services.normalisation import enrichir_consultation
        d = {"objet": "Le contrat comporte des tranches optionnelles.\nChaque lot fera l'objet d'une attribution séparée.\n- n° SIRET : 21380185500015",
             "lieu_execution_libelle": None, "lieux_execution": ["38"], "nb_lots": 11,
             "lots": [{"numero": 1, "intitule": "Désamiantage", "lieu": "10 rue du Repos 38100 GRENOBLE"}, {"numero": 8, "intitule": "Revêtements de sol", "lieu": "10 rue du Repos 38100 GRENOBLE"}]}
        e = enrichir_consultation(self.ligne("aws", "HALLE DU REPOS - Travaux de sauvegarde des réserves du Musée / Muséum", "VILLE DE GRENOBLE", "2026-09-21T20:00:00+02:00", d))
        self.assertEqual(generer_nom_repertoire(e), "(21-09) VILLE GRENOBLE - Sauvegarde réserves Musée - Muséum")
        self.assertEqual(extraire_ville(e["donnees"], e["intitule"]), "Grenoble")                     # omise : « VILLE DE GRENOBLE » la contient

    def test_departement_jamais_pris_pour_une_ville(self):
        """Achatpublic renseigne le département comme lieu d'exécution (consultation et lots)."""
        for lieu in ("Puy-de-Dôme", "Rhône", "Ain", "Haute-Savoie", "Bouches-du-Rhône", "Côte-d'Or", "France Métropolitaine", "Auvergne-Rhône-Alpes"):
            self.assertIsNone(extraire_ville({"lieu_execution_libelle": lieu, "lots": [{"lieu": lieu}]}, "Construction de la salle des fêtes"), lieu)
        self.assertIsNone(extraire_ville({}, "SAVOIE (73000) - Réhabilitation"))
        self.assertEqual(fiche("MAIRIE DE JOZERAND", "Construction de la salle des fêtes", DATE, donnees={"lieu_execution_libelle": "Puy-de-Dôme"}),
                         "(21-09) MAIRIE JOZERAND - Construction salle fêtes")

    def test_acheteur_mpe_avec_adresse(self):
        self.assertEqual(nettoyer_acheteur("Communauté de Communes de la Plaine de l'Ain (01150 - CHAZEY SUR AIN)"), "CC Plaine de l'Ain")
        self.assertEqual(nettoyer_acheteur("Logidia (01960 - PERONNAS)"), "Logidia")
        self.assertEqual(nettoyer_acheteur("Commune de Pérouges (01800)"), "Commune Pérouges")
        self.assertEqual(nettoyer_acheteur("SDIS 74 (Service Départemental)"), "SDIS 74 (Service Départemental)")    # parenthèse sans code postal : conservée


class TestExtractionVille(unittest.TestCase):
    def test_depuis_lieu_ou_lots(self):
        self.assertEqual(extraire_ville({"lieu_execution_libelle": "74000 ANNECY"}, None), "Annecy")
        self.assertEqual(extraire_ville({"lieu_execution_libelle": "231, route de La Bérarde 38520 Saint Christophe en Oisans"}, None),
                         "Saint Christophe en Oisans")
        self.assertEqual(extraire_ville({"lots": [{"lieu": None}, {"lieu": "55 rue Louis Plasse 69400 VILLEFRANCHE-SUR-SAONE"}]}, None),
                         "Villefranche-sur-Saone")
        self.assertEqual(extraire_ville({"lots": [{"lieu": "EHPAD LE GRAND MEGNAUD 18 Le Mont-Dore 63680 La Tour d'Auvergne"}]}, None),
                         "La Tour d'Auvergne")
        self.assertEqual(extraire_ville({"lots": [{"lieu": "GRENOBLE"}]}, None), "Grenoble")
        self.assertEqual(extraire_ville({"lots": [{"lieu": "Saint-Priest"}]}, None), "Saint-Priest")
        self.assertEqual(extraire_ville({"lots": [{"lieu": "Quartier des Alpins - Bourg Saint Maurice"}]}, None), "Bourg Saint Maurice")
        self.assertEqual(extraire_ville({"lots": [{"lieu": "Centre Hospitalier Pierre Oudot 30 Avenue du Médipôle 38300 BOURGOIN-JALLIEU EHPAD Delphine NEYRET 4 Place"}]}, None),
                         "Bourgoin-Jallieu")
        self.assertEqual(extraire_ville({"lots": [{"lieu": "8 - 10 rue du Fier 74960 ANNECY Copropriété \"Les Myrtilles\""}]}, None), "Annecy")
        self.assertEqual(extraire_ville({"lieu_execution_libelle": "FRK26 - Rhône", "lots": [{"lieu": "Commune de Décines-Charpieu 69150 Décines-Charpieu FRK26 - Rhône"}]}, None),
                         "Décines-Charpieu")

    def test_arrondissements(self):
        self.assertEqual(extraire_ville({"lots": [{"lieu": "34 avenue Georges Pompidou 69003 Lyon FRK26 - Rhône"}]}, None), "Lyon 3")
        self.assertEqual(extraire_ville({"lieu_execution_libelle": "75011 PARIS"}, None), "Paris 11")
        self.assertEqual(extraire_ville({"lieu_execution_libelle": "13008 Marseille"}, None), "Marseille 8")
        self.assertEqual(extraire_ville({"lieu_execution_libelle": "69218 Lyon"}, None), "Lyon")           # cedex : pas un arrondissement
        self.assertEqual(extraire_ville({"lieu_execution_libelle": "69400 Villefranche"}, None), "Villefranche")

    def test_depuis_intitule(self):
        self.assertEqual(extraire_ville({"lieu_execution_libelle": "FRK23 - Drôme"}, "TAULIGNAN (26770) Les Chênes Verts - Réhabilitation de 19 logements"),
                         "Taulignan")
        self.assertEqual(extraire_ville({}, "Lyon (69003) - Résidence Villette d'Or - Restructuration"), "Lyon 3")
        self.assertEqual(extraire_ville({}, "VILLEFRANCHE SUR SAONE (69400) - 55 rue Louis Plasse - Construction de 8 logements"),
                         "Villefranche sur Saone")
        self.assertIsNone(extraire_ville({}, "Réhabilitation de 19 logements (26770)"))                 # segment d'action : pas une ville


class TestAbreviations(unittest.TestCase):
    ATTENDUES = {"département": "DPT", "communauté de commune": "CC", "communauté de communes": "CC", "agglomération": "agglo.",
                 "réhabilitation": "Réhab", "restructuration": "Restruct", "requalification": "requalif", "extension": "ext.",
                 "rénovation": "rénov", "Réaménagement": "Réamngt", "programme": "prog", "immobilier": "immo", "logement": "lgt",
                 "logements": "lgt", "batiment": "bât.", "bâtiment": "bât.", "groupe scolaire": "GS", "nouveau": "nouv.",
                 "nouvelle": "nouv.", "nouveaux": "nouv.", "nouvelles": "nouv.", "restaurant": "resto", "commerce": "cce",
                 "commercial": "ccial", "commerciale": "ccial", "résidence": "rés."}

    def test_h_toutes_les_abreviations_du_cahier_des_charges(self):
        for mot, abrev in self.ATTENDUES.items():
            self.assertEqual(abreger(f"projet {mot} test"), f"projet {abrev} test", mot)
        self.assertEqual(len(ABREVIATIONS), 19)                                # 19 lignes du cahier des charges
        # chaque ligne du tableau est utilisée par au moins un mot attendu
        for motif, libelle, abrev in ABREVIATIONS:
            self.assertTrue(any(a == abrev for a in self.ATTENDUES.values()), libelle)

    def test_i_casse_et_accents(self):
        self.assertEqual(abreger("RÉHABILITATION"), "RÉHAB")                # titre en capitales → abréviation en capitales
        self.assertEqual(abreger("REHABILITATION"), "RÉHAB")
        self.assertEqual(abreger("Réhabilitation"), "Réhab")
        self.assertEqual(abreger("réhabilitation"), "Réhab")
        self.assertEqual(abreger("rehabilitation"), "Réhab")
        self.assertEqual(abreger("Rénovation"), "Rénov"); self.assertEqual(abreger("renovation"), "rénov"); self.assertEqual(abreger("RENOVATION"), "RÉNOV")
        self.assertEqual(abreger("Groupe Scolaire"), "GS"); self.assertEqual(abreger("DÉPARTEMENT"), "DPT")
        self.assertEqual(abreger("Bâtiment"), "Bât."); self.assertEqual(abreger("BATIMENTS"), "BÂT.")
        for variante in ("RÉHABILITATION du bâtiment", "Réhabilitation du bâtiment", "réhabilitation du bâtiment"):
            self.assertEqual(raccourcir_projet(variante).lower(), "réhab bât.")

    def test_j_jamais_dans_un_nom_propre(self):
        self.assertEqual(abreger("Bar-Restaurant-Epicerie"), "Bar-Restaurant-Epicerie")     # mot composé
        self.assertEqual(abreger("Saint-Restaurant"), "Saint-Restaurant")
        self.assertEqual(abreger("Nouveauville"), "Nouveauville")                           # sous-chaîne
        self.assertEqual(abreger("Programmeur"), "Programmeur")
        self.assertEqual(abreger("Commerces"), "Cce"); self.assertEqual(abreger("Commercialisation"), "Commercialisation")
        self.assertEqual(abreger("Résidences"), "Rés."); self.assertEqual(abreger("Résidentiel"), "Résidentiel")
        self.assertEqual(abreger("Immobilière"), "Immo"); self.assertEqual(abreger("Immobilisation"), "Immobilisation")
        nom = fiche("SA Le Nouveauville Immobilier", "Extension du gymnase", DATE, ville="Programmeville")
        self.assertEqual(nom, "(21-09) SA Le Nouveauville Immo - Ext. gymnase - Programmeville")

    def test_acheteur(self):
        self.assertEqual(nettoyer_acheteur("Ville de Bourgoin-Jallieu"), "Ville Bourgoin-Jallieu")
        self.assertEqual(nettoyer_acheteur("Département de la Savoie"), "DPT Savoie")
        self.assertEqual(nettoyer_acheteur("Communauté de communes LE GRESIVAUDAN"), "CC LE GRESIVAUDAN")
        self.assertEqual(nettoyer_acheteur("Communauté de Communes de la Vallée Verte"), "CC Vallée Verte")
        self.assertEqual(nettoyer_acheteur("Valence Romans Agglo"), "Valence Romans Agglo")
        self.assertEqual(nettoyer_acheteur("Communauté d'agglomération du Pays Voironnais"), "Communauté d'agglo. Pays Voironnais")
        self.assertEqual(nettoyer_acheteur("Grenoble-Alpes Métropole"), "Grenoble-Alpes Métropole")
        self.assertEqual(nettoyer_acheteur("Agglomération de Vichy"), "Agglo. Vichy")           # mot capitalisé → abréviation capitalisée
        self.assertEqual(nettoyer_acheteur("Assemblia agissant au nom et pour le compte de l'EHPAD"), "Assemblia")
        self.assertEqual(nettoyer_acheteur("Centre Hospitalier de Valence - Etablissement support GHT DAV"), "Centre Hospitalier de Valence")
        self.assertEqual(nettoyer_acheteur("Métropole de Lyon"), "Métropole de Lyon")     # nom propre : « de » conservé
        self.assertEqual(nettoyer_acheteur("Lyon Métropole Habitat"), "Lyon Métropole Habitat")
        self.assertIsNone(nettoyer_acheteur("—")); self.assertIsNone(nettoyer_acheteur(""))


class TestProjet(unittest.TestCase):
    def test_liaisons_et_prefixes(self):
        self.assertEqual(raccourcir_projet("Réhabilitation d'un local commercial en Dojo"), "Réhab local ccial en Dojo")
        self.assertEqual(raccourcir_projet("Travaux de réhabilitation d'un bâtiment en commerce et logement"), "Réhab bât. en cce et lgt")
        self.assertEqual(raccourcir_projet("Restructuration et extension de l'EHPAD \"Le Grand Megnaud\""), "Restruct et ext. EHPAD Le Grand Megnaud")
        self.assertEqual(raccourcir_projet("La présente consultation concerne la réhabilitation d'un bâtiment"), "Réhab bât.")
        self.assertEqual(raccourcir_projet("Departement de la savoie : travaux de restructuration du college de bissy"), "Restruct college bissy")
        self.assertEqual(raccourcir_projet("Les Chênes Verts"), "Les Chênes Verts")                    # premier mot conservé
        self.assertEqual(raccourcir_projet("REHABILITATION DE 11 LOGEMENTS"), "RÉHAB 11 LGT")
        self.assertEqual(raccourcir_projet("Aménagement de la cour de la crèche"), "Aménagement cour crèche")
        self.assertEqual(raccourcir_projet("193200 - aménagement de la cour de la crèche des Balives à VALENCE"),
                         "Aménagement cour crèche Balives à VALENCE")
        self.assertEqual(raccourcir_projet("Extension du centre hospitalier / EHPAD Lafont à LE CHEYLARD (07) --- LOTS 3-5-7"),
                         "Ext. centre hospitalier - EHPAD Lafont à LE CHEYLARD - LOTS 3-5-7")

    def test_segments_de_localisation(self):
        self.assertEqual(raccourcir_projet("TAULIGNAN (26770) Les Chênes Verts - Réhabilitation de 19 logements"), "Réhab 19 lgt")
        self.assertEqual(raccourcir_projet("BELLEY - Réhabilitation de 84 logements collectifs"), "Réhab 84 lgt collectifs")
        self.assertEqual(raccourcir_projet("LOT 3 : Carrelage"), "LOT 3 - Carrelage")                 # sans segment d'action : tout est gardé


class TestLongueur(unittest.TestCase):
    def test_k_limite_et_coupe_au_mot(self):
        projet = " ".join(["réhabilitation complète des bâtiments"] * 8)
        nom = fiche("Ville de Chambéry", projet, DATE, ville="Chambéry")
        self.assertLessEqual(len(nom), LONGUEUR_MAX)
        self.assertEqual(LONGUEUR_MAX, 120)
        self.assertTrue(nom.startswith("(21-09) Ville Chambéry - Réhab complète bât."))
        self.assertFalse(nom.endswith((" ", "-", "des", "de")), nom)
        mots = set(re.findall(r"[A-Za-zÀ-ÿ.]+", nom))
        self.assertTrue(mots <= {"Ville", "Chambéry", "Réhab", "complète", "bât."}, mots)     # aucun mot coupé au milieu

    def test_k_ville_et_acheteur_preserves(self):
        nom = fiche("OPHIS", "Construction " + "très " * 60 + "grande", DATE, ville="Clermont-Ferrand")
        self.assertLessEqual(len(nom), LONGUEUR_MAX)
        self.assertTrue(nom.startswith("(21-09) OPHIS - Construction très"))
        self.assertTrue(nom.endswith(" - Clermont-Ferrand"))

    def test_k_acheteur_trop_long(self):
        nom = composer_nom_repertoire(DATE, "Syndicat " + "intercommunal " * 12, "Réhab 19 lgt", "Vichy")
        self.assertLessEqual(len(nom), LONGUEUR_MAX)
        self.assertTrue(nom.endswith("Réhab 19 lgt - Vichy"), nom)
        self.assertNotIn("intercommuna ", nom)
        nom = composer_nom_repertoire(DATE, "X" * 200, "Réhab", "Vichy")
        self.assertLessEqual(len(nom), LONGUEUR_MAX)

    def test_k_parenthese_non_fermee_apres_coupe(self):
        nom = composer_nom_repertoire(DATE, "Métropole de Lyon", "Restruct bât. F1-F2 pour accueillir unité hébergement SAS à IDEF (Institut Départemental de l'Enfance)", "Bron")
        self.assertLessEqual(len(nom), LONGUEUR_MAX)
        self.assertEqual(nom.count("("), nom.count(")"))


@unittest.skipIf(TestClient is None, "fastapi non installé")
class TestFicheWeb(unittest.TestCase):
    """La fiche affiche le nom proposé + bouton Copier ; aucune route de modification, aucune persistance ; tableau inchangé."""

    @classmethod
    def setUpClass(cls):
        from ao_app.web.app import creer_app
        cls.cfg = config_temporaire()
        jeu = jeu_standard()
        c = consultation("aws", 1863337, "Réhabilitation d'un local commercial en Dojo", lots=["Chapes", "Carrelage - Faïence"],
                         cpv=["45431000"], lieux=["38"], organisme="Ville de Bourgoin-Jallieu", date_limite="2026-11-21T12:00:00+02:00")
        c.lieu_execution_libelle = "FRK24 - Isère"
        c.lots[0].lieu = "2-8 passage Dolbeau 38300 Bourgoin-jallieu"
        # structure réelle de aws:MPI-1846826 (bug du 21/09/2026 : champ vide sur la fiche) : objet = texte administratif multi-lignes,
        # lieu_execution_libelle absent, ville seulement dans l'adresse des lots, « / » dans l'intitulé
        halle = consultation("aws", 1846826, "HALLE DU REPOS - Travaux de sauvegarde des réserves du Musée / Muséum",
                             lots=["Désamiantage", "Gros-oeuvre", "Revêtements de sol", "Carrelage"], cpv=["45431000"], lieux=["38"],
                             organisme="VILLE DE GRENOBLE", date_limite="2026-11-21T20:00:00+02:00")
        halle.objet = ("Le contrat comporte des tranches optionnelles définies au cahier des charges.\nChaque lot fera l'objet d'une "
                       "attribution séparée.\n- n° opération GIMA : UR6644\n- n° SIRET Ville de Grenoble : 21380185500015")
        halle.lieu_execution_libelle = None
        for lot in halle.lots:
            lot.lieu = "10 rue du Repos 38100 GRENOBLE"
        jeu["aws"] = [c, halle]
        # structure Achatpublic : le lieu d'exécution est un département (jamais une ville) ; acheteur MPE avec adresse entre parenthèses
        jozerand = consultation("achatpublic", 77, "Construction de la salle des fêtes", lots=["Carrelage faïence"], cpv=["45431000"],
                                lieux=["63"], organisme="MAIRIE DE JOZERAND", date_limite="2026-11-21T12:00:00+02:00")
        jozerand.lieu_execution_libelle = "Puy-de-Dôme"
        jozerand.lots[0].lieu = "Puy-de-Dôme"
        jeu["achatpublic"] = [jozerand]
        jeu["ain"].append(consultation("ain", 509929, "Travaux de construction d'un office de tourisme sur la commune de Pérouges - Reconsultation (8 lots)",
                                       lots=["Carrelage"], cpv=["45431000"], organisme="Communauté de Communes de la Plaine de l'Ain (01150 - CHAZEY SUR AIN)",
                                       date_limite="2026-11-12T12:00:00+02:00"))
        desc = {code: descripteur_simule(code, lambda p, cl, s, code=code: resultat(code, jeu[code])) for code in jeu}
        cls.cfg.ordre_plateformes = list(desc)
        cls.orch = Orchestrateur(cls.cfg, desc)
        cls.orch.lancer(PROFIL, attendre=True)
        compte_test(cls.cfg)
        cls.app = creer_app(cls.cfg, cls.orch)

    def client(self):
        c = TestClient(self.app); c.__enter__(); self.addCleanup(c.__exit__, None, None, None)
        r = c.get("/connexion")
        csrf = re.search(r'name="csrf" value="([^"]+)"', r.text).group(1)
        c.post("/connexion", data={"email": "test@exemple.fr", "mot_de_passe": "motdepasse-test", "csrf": csrf, "suivant": "/"}, follow_redirects=False)
        return c

    def _etat_base(self):
        cnx = ouvrir_app(self.cfg.db)
        try:
            return {t: [tuple(r) for r in cnx.execute(f"SELECT * FROM {t} ORDER BY 1")]
                    for t in ("avis_utilisateur", "notes_ao", "telechargements_dce", "consultations", "suppressions")}
        finally:
            cnx.close()

    def test_fiche_affiche_le_nom_et_le_bouton_copier(self):
        c = self.client()
        avant = self._etat_base()
        html = c.get("/ao/aws:1863337:org").text
        self.assertIn("Nom du répertoire", html)
        self.assertIn('id="nom-repertoire-valeur"', html)
        self.assertIn('value="(21-11) Ville Bourgoin-Jallieu - Réhab local ccial en Dojo"', html)
        self.assertIn('id="nom-repertoire-copier"', html)
        self.assertIn(">Copier</button>", html)
        self.assertLess(html.index("Nom du répertoire"), html.index('id="form-note"'))       # placé dans la carte Commentaire / Note
        # readonly, aucun formulaire ni action serveur autour du champ
        bloc = re.search(r'<div class="nom-repertoire".*?</div>\s*</div>', html, re.S).group(0)
        self.assertIn("readonly", bloc)
        self.assertNotIn("<form", bloc)
        self.assertNotIn("action=", bloc)
        self.assertNotIn("nom_repertoire", " ".join(re.findall(r'action="([^"]+)"', html)))   # aucune route dédiée
        self.assertEqual(self._etat_base(), avant)                                            # rien n'est écrit en base
        # affichage répété : recalcul identique, toujours sans écriture
        self.assertIn('value="(21-11) Ville Bourgoin-Jallieu - Réhab local ccial en Dojo"', c.get("/ao/aws:1863337:org").text)
        self.assertEqual(self._etat_base(), avant)

    def test_regression_fiche_reelle_aws_mpi_1846826(self):
        """Bug du 21/09/2026 : champ vide sur /ao/aws:MPI-1846826. Le nom est calculé côté serveur par ``Catalogue.fiche()`` et rendu
        au chargement, sans bouton ni JavaScript."""
        from ao_app.services.catalogue import Catalogue
        fiche_ = Catalogue(self.cfg).fiche("aws:1846826:org")
        self.assertEqual(fiche_["nom_repertoire"], "(21-11) VILLE GRENOBLE - Sauvegarde réserves Musée - Muséum")
        c = self.client()
        html = c.get("/ao/aws:1846826:org").text
        self.assertIn('id="nom-repertoire-valeur" value="(21-11) VILLE GRENOBLE - Sauvegarde réserves Musée - Muséum"', html)
        self.assertNotIn('id="nom-repertoire-valeur" value=""', html)

    def test_toutes_les_plateformes_produisent_un_nom(self):
        """Même chemin que la fiche (``Catalogue.fiche()``) pour chaque AO de chaque plateforme simulée : jamais vide."""
        from ao_app.services.catalogue import Catalogue
        cat = Catalogue(self.cfg)
        cnx = ouvrir_app(self.cfg.db)
        try:
            cles = [(r["plateforme"], r["cle"]) for r in cnx.execute("SELECT plateforme, cle FROM consultations")]
        finally:
            cnx.close()
        self.assertEqual({p for p, _ in cles}, {"ain", "place", "emp", "aws", "achatpublic"})
        c = self.client()
        for plateforme, cle in cles:
            nom = cat.fiche(cle)["nom_repertoire"]
            self.assertTrue(nom, (plateforme, cle))
            self.assertIn(f'id="nom-repertoire-valeur" value="{nom}"', c.get(f"/ao/{cle}").text.replace("&#39;", "'"), (plateforme, cle))
        self.assertEqual(cat.fiche("achatpublic:77:org")["nom_repertoire"], "(21-11) MAIRIE JOZERAND - Construction salle fêtes")   # « Puy-de-Dôme » ≠ ville
        self.assertEqual(cat.fiche("ain:509929:org")["nom_repertoire"], "(12-11) CC Plaine de l'Ain - Construction office tourisme sur commune Pérouges")

    def test_bouton_copier_script_charge_et_relie(self):
        """La fiche charge le script dédié (app.js n'y est pas chargé : aucun autre comportement activé) ; le script cible le champ et le
        bouton par leurs identifiants, utilise navigator.clipboard puis execCommand en repli, affiche « Copié », sans alert ni rechargement."""
        c = self.client()
        html = c.get("/ao/aws:1863337:org").text
        self.assertIn('<script src="/static/nom_repertoire.js"></script>', html)
        self.assertNotIn("/static/app.js", html)
        self.assertIn('<button type="button" class="bouton" id="nom-repertoire-copier">Copier</button>', html)
        r = c.get("/static/nom_repertoire.js")
        self.assertEqual(r.status_code, 200)
        js = r.text
        for attendu in ('getElementById("nom-repertoire-copier")', 'getElementById("nom-repertoire-valeur")', 'getElementById("nom-repertoire-etat")',
                        "navigator.clipboard.writeText(texte)", 'document.execCommand("copy")', '"Copié"', "ev.preventDefault()", "preventScroll: true"):
            self.assertIn(attendu, js)
        for interdit in ("alert(", "location.reload", "fetch(", "XMLHttpRequest", "submit("):
            self.assertNotIn(interdit, js)

    @unittest.skipIf(shutil.which("node") is None, "node absent")
    def test_bouton_copier_execution_javascript(self):
        """Exécution réelle du script (Node + DOM minimal) : le texte EXACT du champ est transmis à navigator.clipboard.writeText, « Copié »
        s'affiche puis disparaît après 2 s, preventDefault posé, pas de focus/scroll ; repli execCommand si l'API refuse ou manque."""
        import json
        import subprocess
        racine = Path(__file__).resolve().parent
        script = racine.parent / "src" / "ao_app" / "web" / "static" / "nom_repertoire.js"
        valeur = "(21-09) VILLE GRENOBLE - Sauvegarde réserves Musée - Muséum"
        def lancer(mode):
            out = subprocess.run(["node", str(racine / "fixtures" / "nom_repertoire_harnais.js"), str(script), mode, valeur],
                                 capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(out.returncode, 0, out.stderr)
            return json.loads(out.stdout.strip().splitlines()[-1])
        r = lancer("clipboard")
        self.assertEqual(r["recu"], valeur)                                   # texte exact envoyé au presse-papiers
        self.assertEqual((r["etat_texte"], r["etat_classe"], r["execCopies"], r["defaut_empeche"], r["journal"]), ("Copié", "petit ok-txt", 0, True, []))
        self.assertEqual(r["etat_apres_2s"], "")                              # retour discret effacé après ~2 s
        r = lancer("clipboard-refus")
        self.assertEqual((r["recu"], r["execCopies"], r["etat_texte"]), (valeur, 1, "Copié"))
        self.assertIn('focus{"preventScroll":true}', r["journal"])
        r = lancer("sans-clipboard")
        self.assertEqual((r["recu"], r["execCopies"], r["etat_texte"]), (None, 1, "Copié"))

    def test_aucune_route_de_modification(self):
        chemins = [getattr(r, "path", "") for r in self.app.routes]
        self.assertFalse([p for p in chemins if "repertoire" in p or "dossier" in p], chemins)
        c = self.client()
        for chemin in ("/api/ao/aws:1863337:org/nom-repertoire", "/api/ao/aws:1863337:org/nom_repertoire", "/ao/nom-repertoire"):
            self.assertIn(c.post(chemin, data={"nom": "x"}, follow_redirects=False).status_code, (404, 405), chemin)

    def test_tableau_inchange(self):
        c = self.client()
        html = c.get("/ao?etat=tous").text
        self.assertIn('data-cle="aws:1863337:org"', html)
        self.assertIn("Réhabilitation d&#39;un local commercial en Dojo", html)
        self.assertNotIn("Nom du répertoire", html)
        self.assertNotIn("nom-repertoire", html)
        self.assertNotIn("(21-11)", html)
        self.assertNotIn("nom-repertoire", c.get("/ao/export.xlsx").headers.get("content-type", ""))
        self.assertNotIn("nom-repertoire", c.get("/").text)

    def test_statuts_et_note_preserves(self):
        """Le champ n'interfère pas avec les décisions ni la note (routes existantes inchangées)."""
        c = self.client()
        html = c.get("/ao/aws:1863337:org").text
        csrf = re.search(r'name="csrf" value="([^"]+)"', html).group(1)
        c.post("/ao/aws:1863337:org/note", data={"texte": "ma note", "couleur": "vert", "action": "enregistrer", "csrf": csrf, "retour": "/ao/aws:1863337:org"}, follow_redirects=False)
        c.post("/ao/aws:1863337:org/telecharge", data={"csrf": csrf}, follow_redirects=False)
        html = c.get("/ao/aws:1863337:org").text
        self.assertIn("ma note", html)
        self.assertIn('value="(21-11) Ville Bourgoin-Jallieu - Réhab local ccial en Dojo"', html)
        self.assertIn(">Téléchargé</span>", html)


if __name__ == "__main__":
    unittest.main()
