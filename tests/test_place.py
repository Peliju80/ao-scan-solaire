"""Connecteur PLACE et corrections du moteur MPE commun — hors ligne, fixtures = échantillons de l'audit PLACE
(18/09/2026, ``tests/fixtures/place/``, PRADO_PAGESTATE masqué, aucune donnée personnelle).

Couvre : écarts n° 1 à 5 de l'audit (mois « Fév./Avril », « Entité d'Achat », CPV secondaires « ; », case cochée
sans value, « FRANCE » → FR), profil métier v2 (mots-clés OU CPV, descriptions de lots, zone certaine/possible/
inconnue), critères de la recherche temporaire, collecte simulée en mode « recherche filtrée », suivi SQLite.
"""
import unittest

from ao_collecte.connecteurs.place import (PLATEFORME_PLACE, charger_profil_pilote, collecter_place,
                                           criteres_depuis_profil, options_place)
from ao_collecte.mpe import dates, prado
from ao_collecte.mpe.collecte import CollecteurMpe, OptionsCollecte, _depuis_rss
from ao_collecte.mpe.modele import Consultation, Lot
from ao_collecte.mpe.parse_fiche import parser_fiche
from ao_collecte.mpe.parse_liste import parser_liste
from ao_collecte.mpe.parse_lots import parser_lots
from ao_collecte.mpe.parse_rss import parser_rss
from ao_collecte.mpe.recherche import CIBLE_LANCER_RECHERCHE, CriteresRecherche, PREFIXE_FORMULAIRE
from ao_collecte.profil_metier import ProfilMetier, correspondance, distance_dl, jetons, prefixe_cpv
from ao_collecte.suivi import Suivi

from .util import lire

P = PREFIXE_FORMULAIRE
# Résultats réels de la recherche temporaire du 18/09/2026 (mots-clés + Travaux + 12 dép. AURA) — audit §3.4
IDS_RECHERCHE_SERVEUR = {3050139, 3063094, 3069284, 3059854, 3038274, 3060889, 3024629, 3058679, 3026369, 3046579}
# Résultats réels de la recherche sauvegardée 754423 (4 CPV sur les lots) — audit §10.3 ; 3069284 hors RSS du matin
IDS_RECHERCHE_754423 = {3069284, 3059854, 3038274, 3024629, 3058679, 3046579}
REFERENCES_754423 = {"26LM08MP", "26GHTA0014", "22022T04TRA_MS4", "INSERM-ARA-2026-05", "2026-SANI-PREF-03", "T26_4005"}
# Exclusion métier « accord-cadre » (profil pilote, 21/09/2026) : ces résultats serveur réels ne sont plus retenus
# (« ACCORDS-CADRES TRAVAUX 2027-2030 … LE VINATIER » = 3046579 / T26_4005 ; « ACCORD-CADRE TOUT CORPS D'ÉTAT … » = 3055119)
IDS_ACCORD_CADRE = {3046579, 3055119}
REFERENCES_ACCORD_CADRE = {"T26_4005"}
# Qualification par lot (profil v3, arbitrages du 21/09/2026) : résultats serveur réels désormais rejetés localement (analyse des lots
# complète) — 3063094 « encapsulage des sols par résine » (sol hors cible), 3038274 « Plâtrerie – Peinture – Doublage » (+ sols en
# description) et 3060889 « Plâtrerie Peinture Carrelage Faïence Sols Souples » (lot indivisible mêlant carrelage et métiers hors scope) ;
# 3059854 « REVETEMENTS DE SOLS » (type non précisé) reste retenu, niveau « À confirmer »
IDS_REJETES_V3 = {3063094, 3038274, 3060889}
IDS_A_CONFIRMER_V3 = {3059854}
REFERENCES_REJETEES_V3 = {"22022T04TRA_MS4"}


def popup_simulee(intitules):
    """Popup lots minimale (même gabarit que PLACE) pour les popups non capturées : reprend les intitulés connus
    (RSS) ou des lots neutres, avec un CPV neutre (hors profil)."""
    return "".join(
        f'<div class="panel-heading collapsed clearfix" role="button" href="#collapse_{i}">Lot {i} : {t}</div>'
        f'<div id="collapse_{i}">Catégorie : Travaux Description : {t} CPV : <span style="display: block">45223220</span></div>'
        for i, t in enumerate(intitules, 1))


def fx(nom, binaire=False):
    return lire("place/" + nom, binaire)


# ---- corrections du moteur commun (écarts de l'audit PLACE) ----------------------------------------------
class TestCorrectionsMoteur(unittest.TestCase):
    def test_ecart1_mois_fev_et_avril(self):
        self.assertEqual(dates.depuis_liste("3", "Fév.", "2026", "12:00"), "2026-02-03T12:00:00+01:00")
        self.assertEqual(dates.depuis_liste("14", "Avril", "2026"), "2026-04-14")
        self.assertEqual(dates.depuis_liste("14", "Avr.", "2026"), "2026-04-14")   # forme déjà connue (Ain)

    def test_ecart1_liste_allcons_place_toutes_les_dates_lues(self):
        page = parser_liste(fx("liste_allcons_p1_20.html"))
        self.assertEqual((page.nb_resultats, page.nb_pages, page.taille_page, len(page.lignes)), (2083, 105, 20, 20))
        sans_date = [l.id for l in page.lignes if not l.publie_le or not l.date_limite]
        self.assertEqual(sans_date, [])          # 13 « Fév. » + 7 « Avril » manquaient avant la correction
        l = next(l for l in page.lignes if l.id == 2940332)
        self.assertEqual((l.publie_le, l.date_limite), ("2026-02-10", "2038-02-15T12:00:00+01:00"))   # SAD : date réelle

    def test_ecart5_france_entiere_liste_et_fiche(self):
        page = parser_liste(fx("liste_allcons_p1_20.html"))
        self.assertEqual(next(l for l in page.lignes if l.id == 2938232).lieux_execution, ["FR"])
        self.assertEqual(next(l for l in page.lignes if l.id == 2858009).lieux_execution[:4], ["03", "15", "43", "63"])
        self.assertEqual(parser_liste(fx("ligne_3060889.html")).lignes[0].lieux_execution, ["69"])   # « (69) Rhône, FRANCE » → 69

    def test_ecart2_fiche_entite_achat(self):
        f = parser_fiche(fx("fiche_3069284.html"))
        self.assertEqual(f.entite_publique, "Chambres de Commerce et d'Industrie (CCI)")
        self.assertEqual(f.entite_achat, "CCI / Lyon Métropole - Saint-Etienne - Roanne - Lyon Métropole")
        self.assertIsNone(f.service)
        self.assertEqual((f.date_limite, f.reference, f.nb_lots, f.lieux_execution), ("2026-10-12T12:00:00+02:00", "26LM08MP", 4, ["69"]))
        self.assertEqual(f.cpv, ["45453000", "45410000", "45421150", "45432100"])
        self.assertEqual((f.taille_rc, f.taille_dce, f.taille_complement, f.nb_questions), ("372,55Ko", "18,86Mo", None, 0))

    def test_ecart2_fiche_ain_service_inchangee(self):
        f = parser_fiche(lire("fiche_509921.html"))
        self.assertTrue(f.service)
        self.assertIsNone(f.entite_achat)

    def test_ecart3_cpv_secondaires_concatenes(self):
        lots = parser_lots(fx("lots_3024629.html"))
        self.assertEqual([l.cpv for l in lots], [["45442100", "44112300", "45421146"], ["45431100"], ["45431000"],
                                                 ["45421000", "44112240", "44316500"]])
        lots = parser_lots(fx("lots_3038274.html"))
        self.assertEqual(len(lots), 10)
        self.assertEqual(lots[5].cpv, ["45421146", "45410000", "45432111", "45442100"])
        self.assertEqual(sum(len(l.cpv) for l in lots), 15)
        # fixture Ain : le lot 3 portait « 45422000;45262650;45261213 » → 4 codes au lieu de 2
        self.assertEqual(parser_lots(lire("lots_509921.html"))[2].cpv, ["45261000", "45422000", "45262650", "45261213"])

    def test_ecart4_case_cochee_sans_value(self):
        champs = prado.champs_formulaire(fx("formulaire_recherche.html"))
        self.assertEqual(champs[P + "inclureConsultationExterieur"], "on")
        self.assertNotIn(P + "sauvegardeRecherche", champs)      # décochée → non envoyée
        self.assertNotIn(P + "sauvegardeAlerte", champs)
        self.assertEqual(champs[P + "rechercheName"], "")

    def test_garde_fou_champ_de_sauvegarde_renseigne(self):
        html = fx("formulaire_recherche.html")
        with self.assertRaises(prado.CibleInterdite):
            prado.charge_postback(html, CIBLE_LANCER_RECHERCHE, {P + "rechercheName": "ma recherche"})
        piege = html.replace('name="ctl0$CONTENU_PAGE$AdvancedSearch$rechercheName" type="text"',
                             'name="ctl0$CONTENU_PAGE$AdvancedSearch$rechercheName" type="text" value="x"')
        self.assertNotEqual(piege, html)
        with self.assertRaises(prado.CibleInterdite):
            prado.charge_postback(piege, CIBLE_LANCER_RECHERCHE, {})


# ---- profil métier v2 ---------------------------------------------------------------------------------------
def cons(i, **kw):
    base = dict(plateforme="place", id=i, org="x", categorie="Travaux", lieux_execution=["69"])
    base.update(kw)
    return Consultation(**base)


class TestProfilV2(unittest.TestCase):
    def setUp(self):
        self.profil = charger_profil_pilote()

    def test_profil_pilote(self):
        p = self.profil
        self.assertEqual(p.version, 3)
        self.assertEqual(p.mots_cles, ["carrelage", "faïences", "sols", "chapes"])
        self.assertEqual(p.cpv, ["45430000", "45431000", "45262321", "44112200"])       # inchangés (v3 : pondération, pas de retrait)
        self.assertEqual(p.mots_forts, ["carrelage", "faïences", "chapes", "sols durs"])
        self.assertEqual(p.cpv_forts, ["45431000", "45262321"])
        self.assertEqual(p.hors_scope, ["plâtrerie", "plaquisterie", "doublage", "peinture", "papier peint", "cloisons", "cloisonnement", "plafonds"])
        self.assertEqual(p.mots_conditionnels(), ["sols"])
        self.assertTrue(p.regle_lots)
        self.assertEqual((p.combinaison, p.logique, p.categorie, p.zone_nationale), ("OU", "OU", "Travaux", "possible"))
        self.assertEqual(len(p.departements), 12)
        self.assertIn("15", p.departements)
        self.assertIn("lots.description", p.champs)
        self.assertTrue(p.necessite_detail_lots)

    def test_prefixes_arborescence(self):
        self.assertEqual([prefixe_cpv(c) for c in self.profil.cpv], ["4543", "45431", "45262321", "441122"])

    def test_cpv_lots_reproduit_les_cas_de_754423(self):
        c = cons(3024629, intitule="TRAVAUX D'ENTRETIEN DES SITES INSERM", lots=parser_lots(fx("lots_3024629.html")), sources=["lots"])
        r = self.profil.appliquer(c)
        self.assertTrue(r["correspond"])
        self.assertEqual(r["criteres"], ["mots_cles", "cpv"])
        self.assertEqual(set(r["mots_trouves"]), {"carrelage", "faïences", "sols"})
        codes = {(x["code"], x["source"]) for x in r["cpv_trouves"]}
        self.assertEqual(codes, {("45431100", "lot 2"), ("45431000", "lot 3"), ("44112240", "lot 4")})
        self.assertIn("Sols souples", r["lots_correspondants"])                             # CPV fort 45431100 posé par l'acheteur sur ce lot
        # v3 : « Menuiseries bois, parquet, serrurerie » (44112240 = CPV générique, menuiserie non bloquant) → conditionnel, listé
        self.assertIn("Menuiseries bois, parquet, serrurerie", r["lots_conditionnels"])
        self.assertIn("Cloisons - peinture - plafonds suspendus", [e["intitule"] for e in r["lots_evalues"] if e["statut"] == "sans_signal"])
        self.assertTrue(r["decision"].startswith("Retenu : lot 3 — Carrelages et faIences (carrelage, faïences)"), r["decision"])
        self.assertTrue(r["detail_lots_connu"])
        # 3038274 : aucun mot dans les intitulés ; CPV 45432111 en position secondaire (après « ; ») + « sols » en description
        # → v2 : retenu (CPV 4543*) ; v3 : lot « Plâtrerie – Peinture – Doublage » non répondable, CPV 45432111 générique → rejeté
        c = cons(3038274, intitule="Travaux de rénovation énergétique du bâtiment A", lots=parser_lots(fx("lots_3038274.html")), sources=["lots"])
        r = self.profil.appliquer(c)
        self.assertFalse(r["correspond"])
        self.assertEqual(r["criteres"], [])
        self.assertEqual([x["code"] for x in r["cpv_trouves"]], ["45432111"])              # trace CPV conservée
        self.assertEqual(r["cpv_trouves"][0]["criteres"], ["45430000"])
        self.assertEqual(r["rejet_metier"], "signal_conditionnel_seul")            # aucun terme fort nulle part : seul « sols » (+ CPV générique)
        self.assertTrue(r["raisons_rejet"][0].startswith("lot non répondable : lot 6 — Plâtrerie – Peinture – Doublage"))
        self.assertEqual(r["decision"], "Non retenu : seul signal métier = sols, 45432111 (lot 10 — Paysage / VRD ; "
                                        "lot 6 — Plâtrerie – Peinture – Doublage, non répondable)")
        self.assertTrue(r["sols_seulement"])

    def test_cpv_non_obligatoire_et_mots_cles_non_obligatoires(self):
        r = self.profil.appliquer(cons(1, intitule="Réfection du carrelage", cpv=["45000000"]))
        self.assertTrue(r["correspond"]) and self.assertEqual(r["criteres"], ["mots_cles"])
        # v3 : 45430000 (revêtements de sols ET de murs, générique) seul = signal conditionnel → non retenu ; 45431000 (carrelage) suffit
        r = self.profil.appliquer(cons(2, intitule="Rénovation d'un gymnase", cpv=["45000000", "45430000"]))
        self.assertFalse(r["correspond"])
        self.assertEqual((r["criteres"], r["rejet_metier"], r["raisons_rejet"]), ([], "cpv_generique_seul", ["seul signal métier = CPV générique 45430000"]))
        self.assertEqual(r["cpv_trouves"], [{"code": "45430000", "criteres": ["45430000"], "source": "consultation"}])
        r = self.profil.appliquer(cons(2, intitule="Rénovation d'un gymnase", cpv=["45000000", "45431000"]))
        self.assertTrue(r["correspond"])
        self.assertEqual((r["criteres"], r["qualification"]), (["cpv"], "consultation"))
        r = self.profil.appliquer(cons(3, intitule="Rénovation d'un gymnase", cpv=["45000000", "45421000"]))
        self.assertFalse(r["correspond"])
        self.assertEqual(r["raisons_rejet"], ["aucun mot-clé ni CPV"])

    def test_description_de_lot(self):
        # v2 : « sols » en description suffisait ; v3 : signal conditionnel + « cloisons » (hors scope) dans la même description → non répondable
        lot = Lot(3, "Second œuvre", description="Revêtements de sols et cloisons")
        r = self.profil.appliquer(cons(1, intitule="Rénovation", lots=[lot]))
        self.assertFalse(r["correspond"])
        self.assertEqual((r["mots_trouves"], r["lots_correspondants"], r["rejet_metier"]), (["sols"], [], "signal_conditionnel_seul"))
        self.assertEqual(r["raisons_rejet"], ["lot non répondable : lot 3 — Second œuvre — sols mélangé à cloisons dans le même lot", "seul signal métier = sols"])
        # la description reste lue : un terme fort en description (sans bloquant) retient le lot
        lot2 = Lot(3, "Second œuvre", description="Chape et carrelage des sols")
        r2 = self.profil.appliquer(cons(1, intitule="Rénovation", lots=[lot2]))
        self.assertTrue(r2["correspond"])
        self.assertEqual(r2["lots_correspondants"], ["Second œuvre"])
        # profil sans « lots.description » (règle v1/v2 générique) : description ignorée
        sans_desc = ProfilMetier(code="t", libelle="t", mots_cles=["sols"], champs=("intitule", "objet", "lots"))
        self.assertFalse(sans_desc.appliquer(cons(2, intitule="Rénovation", lots=[lot]))["correspond"])

    def test_zone_certaine_possible_inconnue_hors_zone(self):
        self.assertEqual(self.profil.appliquer(cons(1, intitule="Carrelage", lieux_execution=["69"]))["zone"], "certaine")
        self.assertEqual(self.profil.appliquer(cons(2, intitule="Carrelage", lieux_execution=["15"]))["zone"], "certaine")   # Cantal
        r = self.profil.appliquer(cons(3, intitule="Carrelage", lieux_execution=["FR"]))
        self.assertEqual((r["zone"], r["correspond"], r["lieux_inconnus"]), ("possible", True, False))
        r = self.profil.appliquer(cons(4, intitule="Carrelage", lieux_execution=[]))
        self.assertEqual((r["zone"], r["correspond"], r["lieux_inconnus"]), ("inconnue", True, True))
        r = self.profil.appliquer(cons(5, intitule="Carrelage", lieux_execution=["75", "GF"]))
        self.assertEqual((r["zone"], r["correspond"]), ("hors_zone", False))
        strict = ProfilMetier(code="t", libelle="t", mots_cles=["carrelage"], departements=["69"], zone_nationale="hors_zone")
        self.assertFalse(strict.appliquer(cons(6, intitule="Carrelage", lieux_execution=["FR"]))["correspond"])
        self.assertTrue(self.profil.candidat(cons(7, lieux_execution=["FR"])))
        self.assertFalse(self.profil.candidat(cons(8, lieux_execution=["75"])))
        self.assertFalse(self.profil.candidat(cons(9, categorie="Services")))

    def test_recherche_serveur_tracee(self):
        r = self.profil.appliquer(cons(1, intitule="Rénovation", objet="—"), recherche_serveur=True)
        self.assertTrue(r["correspond"])
        self.assertEqual(r["criteres"], ["recherche_serveur"])
        self.assertFalse(self.profil.appliquer(cons(2, intitule="Rénovation"), recherche_serveur=False)["correspond"])

    def test_combinaison_et(self):
        p = ProfilMetier(code="t", libelle="t", mots_cles=["carrelage"], cpv=["45431000"], combinaison="ET")
        self.assertFalse(p.appliquer(cons(1, intitule="Carrelage"))["correspond"])
        self.assertTrue(p.appliquer(cons(2, intitule="Carrelage", cpv=["45431200"]))["correspond"])

    def test_profil_v1_toujours_lisible(self):
        p = ProfilMetier(code="v1", libelle="v1", mots_cles=["chape"])
        r = p.appliquer(cons(1, intitule="Chapes", lieux_execution=[]))
        self.assertTrue(r["correspond"])
        self.assertEqual((r["zone"], r["cpv_trouves"], r["criteres"]), ("non_filtree", [], ["mots_cles"]))


# ---- critères de la recherche temporaire ----------------------------------------------------------------
class TestCriteresRecherche(unittest.TestCase):
    def test_valeurs_formulaire_identiques_a_l_audit(self):
        v = criteres_depuis_profil(charger_profil_pilote()).valeurs_formulaire()
        self.assertEqual(v[P + "keywordSearch"], "carrelage faiences sols chapes")
        self.assertEqual((v[P + "categorie"], v[P + "annonceType"]), ("1", "3"))
        self.assertEqual(v[P + "idsSelectedGeoN2"], ",,302,221,303,222,304,305,306,223,224,307,308,309,")
        self.assertEqual(v[P + "numSelectedGeoN2"], "01_03_07_15_26_38_42_43_63_69_73_74")
        for k in ("dateMiseEnLigneStart", "dateMiseEnLigneEnd", "dateMiseEnLigneCalculeStart", "dateMiseEnLigneCalculeEnd"):
            self.assertEqual(v[P + k], "")
        self.assertFalse(any("sauvegarde" in k or "rechercheName" in k or "referentielCPV" in k for k in v))

    def test_corps_du_postback_sans_sauvegarde(self):
        corps = prado.charge_postback(fx("formulaire_recherche.html"), CIBLE_LANCER_RECHERCHE,
                                      criteres_depuis_profil(charger_profil_pilote()).valeurs_formulaire())
        self.assertEqual(corps["PRADO_POSTBACK_TARGET"], CIBLE_LANCER_RECHERCHE)
        self.assertEqual(corps[P + "keywordSearch"], "carrelage faiences sols chapes")
        self.assertEqual(corps[P + "categorie"], "1")
        self.assertNotIn(P + "sauvegardeRecherche", corps)
        self.assertNotIn(P + "sauvegardeAlerte", corps)
        self.assertEqual(corps[P + "rechercheName"], "")
        self.assertEqual(corps[P + "inclureConsultationExterieur"], "on")

    def test_departement_inconnu_refuse(self):
        with self.assertRaises(ValueError):
            CriteresRecherche(departements=["99"]).valeurs_formulaire()
        self.assertEqual(CriteresRecherche(mots_cles=["Faïence"], categorie=None).valeurs_formulaire()[P + "categorie"], "0")


# ---- collecte simulée (mode recherche filtrée) ------------------------------------------------------------
class ClientSimulePlace:
    """Rejoue les captures PLACE : RSS Travaux (extrait AURA), formulaire + résultats de la recherche temporaire,
    popups lots 3024629/3038274, fiche 3069284, vérification unitaire AllCons&id=. Aucun accès réseau."""

    def __init__(self, en_ligne_unitaire=()):
        self.appels = []
        self.en_ligne_unitaire = set(en_ligne_unitaire)     # clés pour lesquelles AllCons&id= renvoie une ligne
        # lots connus par id (intitulés du RSS, ou N lots neutres d'après « N lots » des lignes de liste) ; sinon popup vide
        self.lots_par_id = {it.id: list(it.lots) for it in parser_rss(fx("rss_extrait_travaux_aura.xml", binaire=True)).items if it.lots}
        for nom in ("recherche_profil_aura.html", "recherche_nationale_p1.html"):
            for l in parser_liste(fx(nom)).lignes:
                if l.nb_lots and l.id not in self.lots_par_id:
                    self.lots_par_id[l.id] = [f"Lot neutre {i}" for i in range(1, l.nb_lots + 1)]

    @property
    def nb_requetes(self):
        return len(self.appels)

    def get_octets(self, url):
        self.appels.append(("GET", url))
        assert url.endswith("rssTr.xml"), url
        return fx("rss_extrait_travaux_aura.xml", binaire=True)

    def get(self, url):
        self.appels.append(("GET", url))
        assert url.startswith(PLATEFORME_PLACE.base_url)
        if "AllCons&id=" in url:
            id_ = url.split("id=")[1].split("&")[0]
            org = url.split("orgAcronyme=")[1]
            if f"place:{id_}:{org}" in self.en_ligne_unitaire:
                return "Nombre de résultats : 1 " + fx("ligne_3060889.html").replace("3060889", id_).replace('value="g6l"', f'value="{org}"')
            return "<html>Nombre de résultats : 0</html>"
        if "AllCons" in url:
            raise AssertionError("énumération AllCons interdite sur PLACE")
        if "searchAnnCons&keyWord=" in url:
            assert url.endswith("keyWord=carrelage%20faiences%20sols%20chapes"), url
            # page 1 capturée (10/page, 10 pages) rejouée comme « 20/page, 1 page » pour éviter la pagination simulée
            return fx("recherche_nationale_p1.html").replace(
                '<option selected="selected" value="10">10</option>\n<option value="20">20</option>',
                '<option value="10">10</option>\n<option selected="selected" value="20">20</option>').replace(
                'nombrePageTop">10<', 'nombrePageTop">1<')
        if "searchAnnCons" in url:
            return fx("formulaire_recherche.html")
        if "PopUpDetailLots" in url:
            for n in ("3024629", "3038274"):
                if f"id={n}" in url:
                    return fx(f"lots_{n}.html")
            id_ = int(url.split("id=")[1].split("&")[0])
            if id_ in self.lots_par_id:
                return popup_simulee(self.lots_par_id[id_])   # popup non capturée : lots connus, CPV neutre
            return "<html><body></body></html>"              # marché unique : aucun lot
        if "/app.php/entreprise/consultation/3069284?" in url:
            return fx("fiche_3069284.html")
        if "/app.php/entreprise/consultation/" in url:
            return '<html><body><div id="middle"></div></body></html>'
        raise AssertionError("URL inattendue : " + url)

    def postback(self, url, page_html, cible, valeurs=None):
        self.appels.append(("POST", cible, dict(valeurs or {})))
        corps = prado.charge_postback(page_html, cible, valeurs)     # mêmes garde-fous que le vrai client
        assert not any("sauvegarde" in k for k in corps)
        assert corps.get(P + "rechercheName", "") == ""
        if cible == CIBLE_LANCER_RECHERCHE:
            return fx("recherche_profil_aura.html")
        raise AssertionError("postback inattendu (1 page de 10 résultats) : " + cible)


class TestCollectePlaceSimulee(unittest.TestCase):
    def collecter(self, client=None, **kw):
        client = client or ClientSimulePlace()
        profil = charger_profil_pilote()
        return client, collecter_place(profil, options_place(profil), client=client, **kw)

    def test_recherche_filtree_sans_allcons(self):
        client, res = self.collecter()
        self.assertEqual(res.plateforme, "place")
        self.assertEqual(res.stats["rss_consultations"], 47)   # 49 items dont 2 avis d'attribution (AA) ignorés
        self.assertEqual(res.stats["liste_lignes"], 10)
        self.assertEqual(res.stats["examinees"], 58)           # 47 du RSS + 3069284 (publiée après le RSS) + 10 de la recherche nationale
        self.assertEqual(res.stats["consultations"], len(res.consultations))
        self.assertTrue(all(c.cle.startswith("place:") for c in res.consultations))
        self.assertEqual(client.appels[0], ("GET", PLATEFORME_PLACE.url_rss()))
        self.assertEqual(client.appels[1], ("GET", PLATEFORME_PLACE.url_recherche_avancee()))
        self.assertEqual(client.appels[2][1], CIBLE_LANCER_RECHERCHE)
        self.assertEqual(client.appels[2][2][P + "keywordSearch"], "carrelage faiences sols chapes")
        for appel in client.appels:
            s = str(appel)
            for interdit in ("DemandeTelechargementDce", "Download", "panier", "saveRecherche", "sauvegarde", "login", "idRecherche"):
                self.assertNotIn(interdit, s)

    def test_resultats_serveur_retenus_et_traces(self):
        _, res = self.collecter()
        retenues = {c.id: c for c in res.retenues}
        self.assertTrue(IDS_RECHERCHE_SERVEUR - IDS_ACCORD_CADRE - IDS_REJETES_V3 <= set(retenues))
        self.assertFalse(IDS_ACCORD_CADRE & set(retenues))                 # exclusion « accord-cadre » : jamais retenu, même côté serveur
        self.assertFalse(IDS_REJETES_V3 & set(retenues))                   # v3 : rejet métier établi sur les lots, malgré la recherche serveur
        self.assertEqual(retenues[3059854].profil["criteres"], ["a_confirmer", "recherche_serveur"])   # « REVETEMENTS DE SOLS » : à confirmer
        self.assertEqual(retenues[3059854].profil["decision"], "À confirmer : lot 3 — REVETEMENTS DE SOLS (type de revêtement non précisé)")
        for i in IDS_RECHERCHE_SERVEUR - IDS_ACCORD_CADRE - IDS_REJETES_V3:
            c = retenues[i]
            self.assertEqual(c.statut, "en_ligne")
            self.assertIn("recherche_serveur", c.profil["criteres"])
            self.assertEqual(c.profil["zone"], "certaine")
        c = retenues[3024629]
        self.assertEqual(c.profil["criteres"], ["mots_cles", "cpv", "recherche_serveur"])
        self.assertEqual({x["code"] for x in c.profil["cpv_trouves"]}, {"45431100", "45431000", "44112240"})
        self.assertIn("lots", c.sources)
        self.assertNotIn(3038274, retenues)                   # v3 : CPV 45432111 générique + « sols » en description d'un lot plâtrerie-peinture → rejeté
        c = retenues[3069284]                                 # hors RSS : liste + lots (vide) + fiche
        self.assertEqual(c.sources[0], "liste")
        self.assertIn("fiche", c.sources)
        self.assertEqual(c.entite_achat, "CCI / Lyon Métropole - Saint-Etienne - Roanne - Lyon Métropole")
        self.assertEqual(c.date_limite, "2026-10-12T12:00:00+02:00")
        self.assertEqual((c.taille_rc, c.taille_dce), ("372,55Ko", "18,86Mo"))
        # seules les retenues sont conservées (périmètre filtré) ; date limite normalisée pour toutes
        self.assertEqual(len(res.consultations), len(res.retenues))
        self.assertTrue(all(c.date_limite for c in res.retenues))

    def test_statistiques_de_repartition(self):
        _, res = self.collecter()
        s = res.stats
        for k in ("retenues", "retenues_mots_cles", "retenues_cpv", "retenues_mots_cles_et_cpv", "retenues_mots_cles_seulement",
                  "retenues_cpv_seulement", "retenues_serveur_seulement", "retenues_zone_certaine", "retenues_zone_possible",
                  "retenues_zone_inconnue", "retenues_en_ligne", "popups_lots_candidats", "verifications_unitaires",
                  "requetes_http", "duree_s", "fiches", "candidates_geo", "candidates_detail_lots_connu", "popups_avec_lots",
                  "popups_sans_lot", "liste_lignes_nationale", "retenues_fuzzy_implique", "retenues_fuzzy_seulement"):
            self.assertIn(k, s, k)
        self.assertEqual(s["retenues"], len(res.retenues))
        self.assertEqual(s["retenues_mots_cles_et_cpv"] + s["retenues_mots_cles_seulement"] + s["retenues_cpv_seulement"]
                         + s["retenues_a_confirmer"] + s["retenues_serveur_seulement"], s["retenues"])
        self.assertEqual(s["retenues_zone_certaine"] + s["retenues_zone_possible"] + s["retenues_zone_inconnue"], s["retenues"])
        self.assertEqual(s["fiches"], s["retenues"])

    def test_verification_unitaire_des_retenues_hors_serveur(self):
        # 1er passage : AllCons&id= répond 0 partout → les retenues hors résultats serveur restent rss_seulement
        client, res = self.collecter()
        hors_serveur = [c for c in res.retenues if "recherche_serveur" not in c.profil["criteres"]]
        self.assertTrue(hors_serveur, "l'extrait RSS doit produire au moins une retenue hors résultats serveur (CPV / FR)")
        self.assertEqual(res.stats["verifications_unitaires"], len(hors_serveur))
        self.assertEqual(res.stats["verifications_unitaires_en_ligne"], 0)
        self.assertTrue(all(c.statut == "rss_seulement" for c in hors_serveur))
        self.assertTrue(all("recherche_serveur" not in c.profil["criteres"] for c in hors_serveur))
        unitaires = [a for a in client.appels if a[0] == "GET" and "AllCons&id=" in a[1]]
        self.assertEqual(len(unitaires), len(hors_serveur))
        # 2e passage : la 1re est en ligne → statut en_ligne, date limite de la liste, source « liste »
        cle = hors_serveur[0].cle
        client, res = self.collecter(ClientSimulePlace(en_ligne_unitaire=[cle]))
        c = next(c for c in res.consultations if c.cle == cle)
        self.assertEqual(c.statut, "en_ligne")
        self.assertIn("liste", c.sources)
        self.assertEqual(res.stats["verifications_unitaires_en_ligne"], 1)

    def test_cles_actives_connues_verifiees(self):
        # une clé connue active par le suivi, absente du RSS et des résultats serveur : vérifiée (1 GET) et
        # réintégrée si en ligne — sinon laissée absente pour que le suivi la clôture/déclare disparue
        cle = "place:2999999:g6l"
        client, res = self.collecter(ClientSimulePlace(en_ligne_unitaire=[cle]), cles_a_verifier=[cle])
        c = next(c for c in res.consultations if c.cle == cle)
        self.assertEqual((c.statut, c.sources), ("en_ligne", ["liste"]))
        self.assertIn("profil", c.to_dict())
        client, res = self.collecter(ClientSimulePlace(), cles_a_verifier=[cle])
        self.assertNotIn(cle, {c.cle for c in res.consultations})
        self.assertTrue(any("AllCons&id=2999999" in str(a) for a in client.appels))

    def test_profil_obligatoire(self):
        with self.assertRaises(ValueError):
            options_place(None)
        with self.assertRaises(ValueError):
            CollecteurMpe(PLATEFORME_PLACE, ClientSimulePlace()).collecter(None, OptionsCollecte(mode_liste="recherche"))


    # ---- option A : lots systématiquement inspectés ---------------------------------------------------------
    def test_option_a_lots_inspectes_pour_toutes_les_candidates(self):
        client, res = self.collecter()
        s = res.stats
        self.assertGreater(s["candidates_geo"], 0)
        self.assertEqual(s["candidates_detail_lots_connu"], s["candidates_geo"])   # fiable pour toutes
        self.assertGreater(s["popups_sans_lot"], 0)                                 # RSS sans balise Lot → popup → nb_lots = 0
        self.assertGreater(s["popups_avec_lots"], 0)
        self.assertEqual(s["popups_avec_lots"] + s["popups_sans_lot"], s["popups_lots"] + s["popups_lots_candidats"])
        popups = [a[1] for a in client.appels if a[0] == "GET" and "PopUpDetailLots" in a[1]]
        self.assertEqual(len(popups), len(set(popups)))                            # jamais deux fois la même popup
        for c in res.consultations:
            if c.profil.get("correspond"):
                self.assertTrue(c.profil["detail_lots_connu"] or c.nb_lots == 0, c.cle)
        # aucune candidate n'est écartée avant lecture de ses lots : toutes les candidates de l'extrait RSS ont été interrogées
        profil = charger_profil_pilote()
        rss = [c for c in (_depuis_rss(PLATEFORME_PLACE, it) for it in parser_rss(fx("rss_extrait_travaux_aura.xml", binaire=True)).items)
               if c.type_avis == "AAPC" and profil.candidat(c)]
        self.assertEqual({c.id for c in rss} - {int(u.split("id=")[1].split("&")[0]) for u in popups}, set())

    def test_option_a_nb_lots_zero_explicite_et_incoherence(self):
        col = CollecteurMpe(PLATEFORME_PLACE, ClientSimulePlace())
        c = cons(1, org="x", url_lots=PLATEFORME_PLACE.url_lots(1, "x"))        # nb_lots inconnu, aucun lot RSS → popup vide → 0
        self.assertFalse(col.completer_lots(c))
        self.assertEqual((c.nb_lots, c.lots, c.sources), (0, [], ["lots"]))
        c = cons(2, org="x", url_lots=PLATEFORME_PLACE.url_lots(2, "x"), lots=[Lot(1, "Carrelage")], nb_lots=1)   # annoncés mais popup vide
        with self.assertRaises(ValueError):
            col.completer_lots(c)
        self.assertNotIn("lots", c.sources)

    # ---- option C : recherche nationale ---------------------------------------------------------------------
    def test_option_c_recherche_nationale_et_qualification_locale(self):
        client, res = self.collecter()
        self.assertEqual(res.stats["liste_lignes_nationale"], 10)
        nat = [a for a in client.appels if a[0] == "GET" and "keyWord=" in a[1]]
        self.assertEqual(len(nat), 1)
        self.assertNotIn("idsSelectedGeoN2", nat[0][1])
        retenues = {c.id: c for c in res.retenues}
        self.assertNotIn(3055119, retenues)                                # Travaux, « FR » → possible… mais « ACCORD-CADRE … » : exclu (21/09/2026)
        profil = charger_profil_pilote()
        res_toutes = collecter_place(profil, options_place(profil, conserver="toutes"), client=ClientSimulePlace())
        c = next(x for x in res_toutes.consultations if x.id == 3055119)
        self.assertEqual((c.profil["zone"], c.profil["exclusions"], c.profil["correspond"]), ("possible", ["accord-cadre"], False))
        self.assertIn("recherche_serveur", c.profil["criteres"])
        self.assertIn("exclusion : accord-cadre", c.profil["raisons_rejet"])
        self.assertEqual(c.statut, "en_ligne")
        self.assertNotIn(3069259, retenues)                                # Services « FR » → catégorie ≠ Travaux
        self.assertNotIn(3048814, retenues)                                # Travaux (91) → hors_zone
        self.assertNotIn(3063399, retenues)                                # Travaux (49) → hors_zone
        self.assertEqual(res.stats["retenues_zone_possible"], sum(1 for c in res.retenues if c.profil["zone"] == "possible"))

    # ---- cas de non-régression : les 6 références de la recherche 754423 -------------------------------------
    def test_les_6_references_de_754423_sont_retrouvees(self):
        _, res = self.collecter()
        par_ref = {c.reference: c for c in res.retenues}
        self.assertTrue(REFERENCES_754423 - REFERENCES_ACCORD_CADRE - REFERENCES_REJETEES_V3 <= set(par_ref), REFERENCES_754423 - set(par_ref))
        self.assertFalse(REFERENCES_ACCORD_CADRE & set(par_ref))           # T26_4005 « ACCORDS-CADRES TRAVAUX … » : exclu (21/09/2026)
        self.assertFalse(REFERENCES_REJETEES_V3 & set(par_ref))            # v3 : sols / CPV générique seuls, lot plâtrerie-peinture → rejetés
        self.assertTrue(IDS_RECHERCHE_754423 - IDS_ACCORD_CADRE - IDS_REJETES_V3 <= {c.id for c in res.retenues})
        # les rejets v3 restent examinés, tracés et expliqués (recherche serveur conservée dans les critères)
        profil = charger_profil_pilote()
        toutes = {c.id: c for c in collecter_place(profil, options_place(profil, conserver="toutes"), client=ClientSimulePlace()).consultations}
        for i in IDS_REJETES_V3:
            self.assertFalse(toutes[i].profil["correspond"])
            self.assertIn("recherche_serveur", toutes[i].profil["criteres"])
            self.assertTrue(toutes[i].profil["analyse_complete"])
        self.assertEqual(toutes[3063094].profil["rejet_metier"], "sol_hors_cible_seul")
        self.assertEqual(toutes[3063094].profil["decision"], "Non retenu : seul signal métier = sol hors cible (résine) — lot 2 — Prestations d'encapsulage des sols par résine")
        self.assertEqual(toutes[3060889].profil["rejet_metier"], "lot_non_repondable")
        self.assertIn("lot non répondable : lot 3 — Plâtrerie Peinture Carrelage Faïence Sols Souples — carrelage, faïences, sols mélangé à plâtrerie + peinture dans le même lot",
                      toutes[3060889].profil["raisons_rejet"])
        self.assertEqual(par_ref["26GHTA0014"].profil["niveau_metier"], "a_confirmer")        # 3059854 « REVETEMENTS DE SOLS » : retenu, à confirmer
        inserm = par_ref["INSERM-ARA-2026-05"]
        self.assertIn("Carrelages et faIences", inserm.profil["lots_correspondants"])
        self.assertIn("faïences", inserm.profil["mots_trouves"])           # « faIences » → exact après normalisation
        self.assertIn("carrelage", inserm.profil["mots_trouves"])
        self.assertEqual(inserm.profil["mots_fuzzy"], [])
        self.assertIn(("45431000", "lot 3"), {(x["code"], x["source"]) for x in inserm.profil["cpv_trouves"]})
        self.assertTrue(par_ref["26LM08MP"].profil["detail_lots_connu"])


class TestToleranceFautes(unittest.TestCase):
    def test_normalisation_et_jetons(self):
        self.assertEqual(jetons("Carrelage-Faïences / SOLS souples (hors-sol)"), ["carrelage", "faiences", "sols", "souples", "hors", "sol"])

    def test_distance_damerau_levenshtein(self):
        self.assertEqual(distance_dl("faience", "falence"), 1)     # substitution
        self.assertEqual(distance_dl("carrelage", "carelage"), 1)  # suppression
        self.assertEqual(distance_dl("chape", "chpae"), 1)         # transposition
        self.assertEqual(distance_dl("chape", "chapelle"), 2)      # > seuil (renvoie maxi + 1)
        self.assertEqual(distance_dl("sol", "sol"), 0)

    def test_seuils_par_longueur(self):
        ok = lambda r, t: correspondance(r, t, True)
        for t in ("faience", "faiences", "falence", "falences", "fainces", "faiance", "faïences"):
            self.assertIn(ok("faience", jetons(t)[0]), ("exact", "fuzzy"), t)
        self.assertEqual(ok("carrelage", "carelage"), "fuzzy")
        self.assertEqual(ok("carrelage", "carrelages"), "exact")
        self.assertEqual(ok("chape", "chapes"), "exact")
        self.assertEqual(ok("chape", "chappe"), "fuzzy")
        self.assertIsNone(ok("chape", "chapelle"))                 # longueur trop différente
        self.assertIsNone(ok("chape", "shape"))                    # 5 lettres : même initiale exigée
        for t in ("vol", "col", "sel", "sil", "son", "sous", "solo"):
            self.assertIsNone(ok("sol", t), t)                     # ≤ 4 lettres : exact uniquement
        self.assertEqual(ok("sol", "sols"), "exact")
        self.assertIsNone(ok("faience", "falences", False) if False else correspondance("faience", "falences", False))   # désactivé

    def test_trace_dans_le_profil(self):
        profil = charger_profil_pilote()
        self.assertTrue(profil.tolerance_fautes)
        c = cons(1, intitule="Rénovation", lots=[Lot(2, "Revêtements de sols - Fainces"), Lot(3, "Carelage")])
        r = profil.appliquer(c)
        self.assertTrue(r["correspond"])
        self.assertEqual(set(r["mots_trouves"]), {"sols", "faïences≈fainces", "carrelage≈carelage"})
        self.assertEqual(set(r["mots_fuzzy"]), {"faïences", "carrelage"})
        # l'exact l'emporte sur le fuzzy quand les deux existent
        r = profil.appliquer(cons(2, intitule="Carrelage", lots=[Lot(1, "Carelage")]))
        self.assertEqual(r["mots_trouves"], ["carrelage"])
        self.assertEqual(r["mots_fuzzy"], [])
        # profil sans tolérance : aucune correspondance approchée
        strict = ProfilMetier(code="t", libelle="t", mots_cles=["faïences"], tolerance_fautes=False)
        self.assertFalse(strict.appliquer(cons(3, intitule="Fainces"))["correspond"])
        self.assertTrue(strict.appliquer(cons(4, intitule="FAIENCE"))["correspond"])


# ---- suivi SQLite (aucune table spécifique à PLACE) ---------------------------------------------------------
class TestSuiviPlace(unittest.TestCase):
    def test_deux_scans_place_et_ain_dans_la_meme_base(self):
        suivi = Suivi(":memory:")
        suivi.declarer_plateforme(PLATEFORME_PLACE)
        profil = charger_profil_pilote()
        _, res1 = TestCollectePlaceSimulee().collecter()
        bilan1 = suivi.enregistrer_scan(res1, profil.code)
        self.assertTrue(bilan1.liste_complete)
        self.assertEqual(len(bilan1.nouveaux), len(res1.consultations))
        actives = suivi.lister(plateforme="place", etat="active")
        self.assertEqual({l["cle"] for l in actives}, {c.cle for c in res1.consultations if c.statut == "en_ligne"})
        self.assertTrue(all(l["cle"].startswith("place:") for l in suivi.lister(plateforme="place")))
        self.assertEqual(suivi.lister(plateforme="ain"), [])
        # 2e scan identique
        _, res2 = TestCollectePlaceSimulee().collecter()
        bilan2 = suivi.enregistrer_scan(res2, profil.code)
        self.assertEqual((len(bilan2.nouveaux), len(bilan2.modifies), len(bilan2.clotures), len(bilan2.disparus)), (0, 0, 0, 0))
        self.assertEqual(len(bilan2.identiques), len(actives))
        # 3e scan : 3069284 reportée + une active absente des résultats serveur et hors ligne → DISPARU (date non dépassée)
        client, res3 = TestCollectePlaceSimulee().collecter()
        c = next(c for c in res3.consultations if c.id == 3069284)
        c.date_limite = "2026-10-20T12:00:00+02:00"
        c.calculer_empreintes()
        victime = next(x for x in res3.consultations if x.id != 3069284 and x.statut == "en_ligne")   # (3046579 exclue « accord-cadre » depuis le 21/09/2026)
        res3.consultations = [x for x in res3.consultations if x.cle != victime.cle]
        bilan3 = suivi.enregistrer_scan(res3, profil.code)
        self.assertIn("place:3069284:l2m", bilan3.modifies)
        self.assertEqual([ch.champ for ch in bilan3.modifies["place:3069284:l2m"]], ["date_limite"])
        self.assertIn(victime.cle, bilan3.disparus + bilan3.clotures)
        h = suivi.historique("place:3069284:l2m")
        self.assertEqual([v["version"] for v in h["versions"]], [1, 2])
        self.assertEqual([o["statut"] for o in h["observations"]], ["NOUVEAU", "IDENTIQUE", "MODIFIE"])
        suivi.fermer()

    def test_liste_incomplete_si_verification_unitaire_en_erreur(self):
        suivi = Suivi(":memory:")
        _, res = TestCollectePlaceSimulee().collecter()
        res.erreurs.append("liste-unitaire place:1:x: timeout")
        bilan = suivi.enregistrer_scan(res, "p")
        self.assertFalse(bilan.liste_complete)
        suivi.fermer()


if __name__ == "__main__":
    unittest.main()
