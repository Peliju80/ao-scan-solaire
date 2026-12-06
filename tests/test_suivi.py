"""Persistance SQLite et détection des changements — scénarios simulés à partir du RSS Ain du 18/09/2026.

Aucun accès réseau : les « scans » sont des ResultatCollecte construits localement et mutés pour simuler
report de date, modification de lot, nouvelle consultation, disparition/clôture, réapparition.
"""
import copy
import unittest

from ao_collecte.connecteurs.ain import PLATEFORME_AIN, charger_profil_pilote
from ao_collecte.mpe.collecte import ResultatCollecte, _depuis_rss
from ao_collecte.mpe.modele import Consultation, Lot
from ao_collecte.mpe.parse_rss import parser_rss
from ao_collecte.suivi import Suivi, comparer

from .util import lire

T1 = "2026-09-18T18:00:00+02:00"
T2 = "2026-09-19T08:00:00+02:00"
T3 = "2026-09-20T08:00:00+02:00"
T4 = "2026-09-21T08:00:00+02:00"
T5 = "2026-09-22T08:00:00+02:00"
T_OCT = "2026-10-01T08:00:00+02:00"


def base_consultations() -> list[Consultation]:
    """Consultations AAPC du RSS, considérées comme actives (statut en_ligne) sauf 509911 (clôturée à midi)."""
    profil = charger_profil_pilote()
    flux = parser_rss(lire("rssOnline_2026-09-18.xml", binaire=True))
    cons = []
    for it in flux.items:
        if it.type_avis != "AAPC":
            continue
        c = _depuis_rss(PLATEFORME_AIN, it)
        c.statut = "rss_seulement" if it.id == 509911 else "en_ligne"
        c.sources = ["rss"] if c.statut == "rss_seulement" else ["rss", "liste"]
        profil.appliquer(c)
        cons.append(c)
    return cons


def scan(cons: list[Consultation], quand: str, erreurs=None) -> ResultatCollecte:
    for c in cons:
        c.collecte_le = quand
        c.calculer_empreintes()
    return ResultatCollecte(plateforme="ain", collecte_le=quand, consultations=cons,
                            rss_genere_le=quand, stats={"liste_lignes": sum(1 for c in cons if c.statut == "en_ligne")},
                            erreurs=list(erreurs or []))


def trouver(cons, id_):
    return next(c for c in cons if c.id == id_)


class TestScenarios(unittest.TestCase):
    def setUp(self):
        self.suivi = Suivi(":memory:")
        self.suivi.declarer_plateforme(PLATEFORME_AIN)
        self.profil = "carrelage-faiences-sols-chapes"

    def tearDown(self):
        self.suivi.fermer()

    # 1. premier scan → NOUVEAU --------------------------------------------------------------
    def test_premier_scan_tout_nouveau(self):
        cons = base_consultations()
        b = self.suivi.enregistrer_scan(scan(cons, T1), self.profil)
        self.assertEqual(len(b.nouveaux), 48)
        self.assertEqual((b.identiques, b.modifies, b.clotures, b.disparus), ([], {}, [], []))
        fiche = self.suivi.consultation("ain:509921:ad_374")
        self.assertEqual((fiche["etat"], fiche["version_courante"], fiche["premiere_detection_le"], fiche["profil_code"], fiche["profil_correspond"]),
                         ("active", 1, T1, self.profil, 1))
        # 509911 : vue seulement dans le RSS, date limite 18/09 12:00 dépassée → créée directement clôturée
        f911 = self.suivi.consultation("ain:509911:ad_064")
        self.assertEqual(f911["etat"], "cloturee")
        # une consultation hors profil n'a pas de profil_code
        hors = [f for f in self.suivi.lister(plateforme="ain") if not f["profil_correspond"]]
        self.assertTrue(hors and all(f["profil_code"] is None for f in hors))
        self.assertEqual(self.suivi.scans("ain")[0]["nb_nouveau"], 48)

    # 2. deuxième scan identique → IDENTIQUE ------------------------------------------------
    def test_scan_identique(self):
        self.suivi.enregistrer_scan(scan(base_consultations(), T1), self.profil)
        b = self.suivi.enregistrer_scan(scan(base_consultations(), T2), self.profil)
        self.assertEqual(len(b.identiques), 47)          # 509911 (rss_seulement) n'est pas active : pas comptée
        self.assertEqual((b.nouveaux, b.modifies, b.clotures, b.disparus), ([], {}, [], []))
        fiche = self.suivi.consultation("ain:509921:ad_374")
        self.assertEqual((fiche["version_courante"], fiche["derniere_observation_le"], fiche["premiere_detection_le"]), (1, T2, T1))
        self.assertEqual(len(self.suivi.historique("ain:509921:ad_374")["versions"]), 1)

    # 3. report de date limite → MODIFIE avec détail ------------------------------------------
    def test_modification_date_limite(self):
        self.suivi.enregistrer_scan(scan(base_consultations(), T1), self.profil)
        cons = base_consultations()
        trouver(cons, 509921).date_limite = "2026-10-02T12:00:00+02:00"
        b = self.suivi.enregistrer_scan(scan(cons, T2), self.profil)
        self.assertEqual(list(b.modifies), ["ain:509921:ad_374"])
        ch = b.modifies["ain:509921:ad_374"]
        self.assertEqual([(c.champ, c.avant, c.apres) for c in ch],
                         [("date_limite", "2026-09-25T12:00:00+02:00", "2026-10-02T12:00:00+02:00")])
        h = self.suivi.historique("ain:509921:ad_374")
        self.assertEqual([v["version"] for v in h["versions"]], [1, 2])
        self.assertEqual(h["changements"][0]["champ"], "date_limite")
        self.assertEqual([o["statut"] for o in h["observations"]], ["NOUVEAU", "MODIFIE"])
        self.assertEqual(self.suivi.consultation("ain:509921:ad_374")["date_limite"], "2026-10-02T12:00:00+02:00")
        # l'ancienne version reste consultable intégralement
        self.assertEqual(self.suivi.version("ain:509921:ad_374", 1)["date_limite"], "2026-09-25T12:00:00+02:00")

    # 4. modification d'un lot → MODIFIE avec lots ajoutés / retirés ----------------------------
    def test_modification_lot(self):
        self.suivi.enregistrer_scan(scan(base_consultations(), T1), self.profil)
        cons = base_consultations()
        c = trouver(cons, 509921)
        c.lots[9] = Lot(10, "CHAPES - CARRELAGE - FAIENCE - SOLS COULES")     # intitulé modifié
        c.lots.append(Lot(15, "SIGNALETIQUE"))                               # lot ajouté
        c.nb_lots = 15
        b = self.suivi.enregistrer_scan(scan(cons, T2), self.profil)
        ch = {x.champ: x for x in b.modifies["ain:509921:ad_374"]}
        self.assertEqual(set(ch), {"lots", "nb_lots"})
        self.assertEqual(ch["lots"].detail, {"ajoutes": ["CHAPES - CARRELAGE - FAIENCE - SOLS COULES", "SIGNALETIQUE"],
                                             "retires": ["CHAPES - CARRELAGE - FAIENCE"]})
        self.assertEqual((ch["nb_lots"].avant, ch["nb_lots"].apres), (14, 15))
        self.assertIn("lots ajoutés", ch["lots"].resume())

    # 5. nouvelle consultation → NOUVEAU -------------------------------------------------------
    def test_nouvelle_consultation(self):
        self.suivi.enregistrer_scan(scan(base_consultations(), T1), self.profil)
        cons = base_consultations()
        n = Consultation(plateforme="ain", id=999999, org="ad_999", intitule="Réfection des sols de l'école", objet="Chapes et carrelage",
                         categorie="Travaux", procedure="MAPA", lieux_execution=["01"], date_limite="2026-11-15T12:00:00+01:00",
                         lots=[Lot(1, "Chapes"), Lot(2, "Carrelage")], nb_lots=2, sources=["liste", "lots"], statut="en_ligne")
        charger_profil_pilote().appliquer(n)
        cons.append(n)
        b = self.suivi.enregistrer_scan(scan(cons, T2), self.profil)
        self.assertEqual(b.nouveaux, ["ain:999999:ad_999"])
        self.assertEqual(len(b.identiques), 47)
        f = self.suivi.consultation("ain:999999:ad_999")
        self.assertEqual((f["etat"], f["profil_correspond"], f["premiere_detection_le"]), ("active", 1, T2))

    # 6. disparition avant la date limite → DISPARU ; après la date limite → CLOTURE ----------
    def test_disparition_puis_cloture(self):
        self.suivi.enregistrer_scan(scan(base_consultations(), T1), self.profil)
        # 509925 (limite 30/09) absente le 19/09 → DISPARU (retrait possible), état 'disparue'
        cons = [c for c in base_consultations() if c.id != 509925]
        b = self.suivi.enregistrer_scan(scan(cons, T2), self.profil)
        self.assertEqual(b.disparus, ["ain:509925:ad_337"])
        self.assertEqual(b.clotures, [])
        f = self.suivi.consultation("ain:509925:ad_337")
        self.assertEqual((f["etat"], f["etat_depuis"], f["derniere_observation_le"]), ("disparue", T2, T1))
        # 509921 (limite 25/09) absente le 1er octobre → CLOTURE
        cons = [c for c in base_consultations() if c.id not in (509925, 509921)]
        b = self.suivi.enregistrer_scan(scan(cons, T_OCT), self.profil)
        self.assertEqual(b.clotures, ["ain:509921:ad_374"])
        self.assertEqual(b.disparus, [])                      # 509925 déjà 'disparue' : pas re-signalée
        f = self.suivi.consultation("ain:509921:ad_374")
        self.assertEqual(f["etat"], "cloturee")
        obs = self.suivi.historique("ain:509921:ad_374")["observations"]
        self.assertEqual([o["statut"] for o in obs], ["NOUVEAU", "IDENTIQUE", "CLOTURE"])
        self.assertIn("dépassée", obs[-1]["detail"])

    def test_disparition_vue_dans_le_rss_seulement(self):
        """Présente dans le RSS du matin mais plus dans la liste active, date limite dépassée → CLOTURE (cas réel 509911)."""
        cons = base_consultations()
        trouver(cons, 509911).statut = "en_ligne"; trouver(cons, 509911).sources = ["rss", "liste"]
        self.suivi.enregistrer_scan(scan(cons, "2026-09-18T09:00:00+02:00"), self.profil)   # le matin : active
        b = self.suivi.enregistrer_scan(scan(base_consultations(), T1), self.profil)          # l'après-midi : RSS seulement
        self.assertEqual(b.clotures, ["ain:509911:ad_064"])
        obs = self.suivi.historique("ain:509911:ad_064")["observations"][-1]
        self.assertEqual((obs["statut"], obs["present"], obs["actif"]), ("CLOTURE", 1, 0))

    def test_liste_incomplete_ne_cloture_pas(self):
        self.suivi.enregistrer_scan(scan(base_consultations(), T1), self.profil)
        cons = [c for c in base_consultations() if c.id != 509925]
        b = self.suivi.enregistrer_scan(scan(cons, T2, erreurs=["liste: timeout"]), self.profil)
        self.assertFalse(b.liste_complete)
        self.assertEqual((b.disparus, b.clotures), ([], []))
        self.assertEqual(self.suivi.consultation("ain:509925:ad_337")["etat"], "active")

    # 7. réapparition d'une consultation disparue → REAPPARU ---------------------------------
    def test_reapparition(self):
        self.suivi.enregistrer_scan(scan(base_consultations(), T1), self.profil)
        self.suivi.enregistrer_scan(scan([c for c in base_consultations() if c.id != 509925], T2), self.profil)
        cons = base_consultations()
        trouver(cons, 509925).date_limite = "2026-10-15T12:00:00+02:00"   # réapparaît avec une date reportée
        b = self.suivi.enregistrer_scan(scan(cons, T3), self.profil)
        self.assertEqual(list(b.reapparus), ["ain:509925:ad_337"])
        self.assertEqual([c.champ for c in b.reapparus["ain:509925:ad_337"]], ["date_limite"])
        f = self.suivi.consultation("ain:509925:ad_337")
        self.assertEqual((f["etat"], f["etat_depuis"], f["version_courante"]), ("active", T3, 2))
        self.assertEqual([o["statut"] for o in self.suivi.historique("ain:509925:ad_337")["observations"]],
                         ["NOUVEAU", "DISPARU", "REAPPARU"])

    # 8. champs de la fiche : comparés seulement si lus des deux côtés ------------------------
    def test_fiche_tailles_et_questions(self):
        cons = base_consultations()
        c = trouver(cons, 509921); c.sources += ["fiche"]; c.taille_dce, c.taille_rc, c.nb_questions = "40,96Mo", "600,26Ko", 0
        self.suivi.enregistrer_scan(scan(cons, T1), self.profil)
        # scan sans fiche : pas de faux changement
        b = self.suivi.enregistrer_scan(scan(base_consultations(), T2), self.profil)
        self.assertNotIn("ain:509921:ad_374", b.modifies)
        # scan avec fiche : nouveau DCE (taille) + 2 questions → MODIFIE
        cons = base_consultations()
        c = trouver(cons, 509921); c.sources += ["fiche"]; c.taille_dce, c.taille_rc, c.nb_questions = "41,50Mo", "600,26Ko", 2
        b = self.suivi.enregistrer_scan(scan(cons, T3), self.profil)
        ch = {x.champ: (x.avant, x.apres) for x in b.modifies["ain:509921:ad_374"]}
        self.assertEqual(ch, {"taille_dce": ("40,96Mo", "41,50Mo"), "nb_questions": (0, 2)})

    def test_comparer_ignore_les_champs_absents(self):
        a = {"date_limite": "2026-09-25T12:00:00+02:00", "cpv": ["45210000"], "lots": [{"intitule": "A"}], "sources": ["rss"]}
        b = {"date_limite": "2026-09-25T12:00:00+02:00", "cpv": [], "lots": [], "sources": ["liste"], "taille_dce": "1Mo"}
        self.assertEqual(comparer(a, b), [])
        b["cpv"] = ["45210000", "45431000"]
        self.assertEqual([(c.champ, c.detail) for c in comparer(a, b)], [("cpv", {"ajoutes": ["45431000"], "retires": []})])


if __name__ == "__main__":
    unittest.main()
