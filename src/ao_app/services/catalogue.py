"""Catalogue des appels d'offres : tableau permanent (filtres), fiche détaillée + historique, contrôle « AO manquant ».

Lecture seule sur la base de suivi (aucune requête réseau). Les statuts d'affichage et champs normalisés viennent de
:mod:`normalisation` ; la source de vérité reste le moteur de suivi (``consultations``, ``versions``, ``changements``,
``observations``).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

from ao_collecte.suivi import Suivi

from ..config import Config
from ..persistance import ouvrir_app
from . import profils as svc_profils
from .nom_repertoire import generer_nom_repertoire
from .normalisation import FAMILLES, STATUTS, enrichir_consultation, libelle_plateforme, maintenant_iso
from .rapprochement import IndexDoublons, origine_de, rectificatifs_de

CHAMPS_RECTIFICATIF = ("date_limite", "lots", "nb_lots", "dce", "taille_dce", "avis", "lots_cpv")
# Onglets : les 4 premiers = statut technique ; na / a_repondre / deposes / telecharges = décisions utilisateur ; marches_uniques = vue
# des AO dont la plateforme a explicitement indiqué « marché unique » (nb_lots == 0) ; tous = tout.
ONGLETS = ("actifs", "nouveaux", "modifies", "clotures", "na", "a_repondre", "deposes", "telecharges", "marches_uniques", "tous")
LIBELLES_ONGLETS = {"actifs": "Actifs", "nouveaux": "Nouveaux", "modifies": "Modifiés", "clotures": "Clôturés", "na": "N/A",
                    "a_repondre": "À répondre", "deposes": "Déposés", "telecharges": "Téléchargés", "marches_uniques": "Marchés uniques", "tous": "Tous"}
EXCLURE_NA = {"actifs", "nouveaux", "modifies"}                                # les AO N/A n'encombrent plus ces vues
EXCLURE_TELECHARGE = {"actifs", "nouveaux"}                                    # un AO téléchargé n'est plus « à traiter »… mais reste dans
                                                                               # Modifiés (un DCE déjà récupéré peut avoir changé) et Clôturés / Tous
EXCLURE_DEPOSE = {"actifs", "nouveaux"}                                        # déposé : plus à traiter, mais une modification après dépôt compte
STATUT_NA = "na"
STATUT_A_REPONDRE = "a_repondre"
STATUT_DEPOSE = "depose"
DECISIONS = (STATUT_NA, STATUT_A_REPONDRE, STATUT_DEPOSE)                      # ``avis_utilisateur.statut`` : une seule décision par AO
LIBELLES_DECISIONS = {STATUT_NA: "N/A", STATUT_A_REPONDRE: "À répondre", STATUT_DEPOSE: "Déposé"}
STATUT_TELECHARGE = "telecharge"                                               # indépendant de la décision (dossier récupéré)
COULEURS_NOTE = ("", "jaune", "rouge", "vert", "bleu")
NOTE_MAX = 4000
AURA_HORS_69 = "aura_hors_69"                                                  # filtre d'affichage : départements du profil sauf le 69


class SuppressionRefusee(ValueError):
    pass


@dataclass
class Filtres:
    etat: str = "actifs"                  # un des ONGLETS
    plateforme: Optional[str] = None
    departement: Optional[str] = None     # code département ou AURA_HORS_69
    texte: str = ""
    jours_min: Optional[int] = None        # « au moins N jours restants » (facultatif, jamais imposé)
    masquer_non_confirmes: bool = False
    inclure_non_retenus: bool = False
    tri: str = "date_limite"

    @classmethod
    def depuis_requete(cls, q: dict) -> "Filtres":
        def entier(v):
            try:
                return int(v) if v not in (None, "") else None
            except ValueError:
                return None
        etat = q.get("etat") or "actifs"
        return cls(etat=etat if etat in ONGLETS else "actifs", plateforme=q.get("plateforme") or None, departement=q.get("departement") or None,
                   texte=(q.get("texte") or "").strip(), jours_min=entier(q.get("jours_min")),
                   masquer_non_confirmes=q.get("masquer_non_confirmes") in ("1", "on", "true"),
                   inclure_non_retenus=q.get("inclure_non_retenus") in ("1", "on", "true"), tri=q.get("tri") or "date_limite")


class Catalogue:
    def __init__(self, config: Config, db: "str | Path | None" = None):
        """``db`` = base métier de l'entreprise (:mod:`ao_app.services.espaces`) ; ``None`` = base historique ``Config.db``."""
        self.config = config
        self.db = Path(db) if db is not None else Path(config.db)

    # ---- contexte : dernière campagne terminée -----------------------------------------------------------------
    def derniere_campagne_terminee(self, cnx) -> Optional[dict]:
        c = cnx.execute("SELECT * FROM campagnes WHERE etat NOT IN ('en_cours', 'demandee', 'annulee') ORDER BY id DESC LIMIT 1").fetchone()
        return dict(c) if c else None

    def observations_campagne(self, cnx, campagne_id: Optional[int]) -> dict[str, str]:
        """clé → statut observé lors de la campagne (une observation par plateforme / scan)."""
        if campagne_id is None:
            return {}
        rows = cnx.execute("SELECT o.cle, o.statut FROM observations o JOIN scans s ON s.id=o.scan_id WHERE s.campagne_id=? ORDER BY o.id", (campagne_id,)).fetchall()
        return {r["cle"]: r["statut"] for r in rows}

    # ---- tableau ---------------------------------------------------------------------------------------------
    def lister(self, filtres: Filtres, reference: Optional[str] = None, zone_hors_69: list[str] | None = None) -> dict:
        """``zone_hors_69`` = départements du profil de l'entreprise courante sauf le 69 (:func:`ao_app.services.profils.zone_hors_69`) ;
        ``None`` = profil historique (hors session : CLI, tests)."""
        zone = self.zone_hors_69 if zone_hors_69 is None else zone_hors_69
        cnx = ouvrir_app(self.db)
        try:
            derniere = self.derniere_campagne_terminee(cnx)
            obs = self.observations_campagne(cnx, derniere["id"] if derniere else None)
            sql, params = "SELECT * FROM consultations WHERE 1=1", []
            if not filtres.inclure_non_retenus:
                sql += " AND profil_correspond=1"
            if filtres.plateforme:
                sql += " AND plateforme=?"; params.append(filtres.plateforme)
            lignes = [dict(l) for l in cnx.execute(sql, params)]
            plateformes = [r[0] for r in cnx.execute("SELECT DISTINCT plateforme FROM consultations ORDER BY 1")]
            marques = self._marques(cnx)
            index = IndexDoublons.depuis_base(cnx)
        finally:
            cnx.close()
        resultats, departements, compteurs = [], set(), {k: 0 for k in ONGLETS}
        for l in lignes:
            e = enrichir_consultation(l, obs.get(l["cle"]), reference)
            self._marquer(e, l, marques)
            e["doublons"] = index.doublons(l)
            e["doublons_plateformes"] = IndexDoublons.plateformes(e["doublons"])
            departements.update(e["departements"])
            for onglet in ONGLETS:
                if self._dans_onglet(e, onglet):
                    compteurs[onglet] += 1
            if not self._dans_onglet(e, filtres.etat) or not self._filtre_secondaire(e, filtres, zone):
                continue
            resultats.append(e)
        cle_tri = {"date_limite": lambda e: (e["date_limite"] is None, e["date_limite"] or ""),
                   "publication": lambda e: (e["date_publication"] is None, e["date_publication"] or ""),
                   "detection": lambda e: (e["premiere_detection_le"] or ""),
                   "acheteur": lambda e: (e["acheteur"] or "").lower()}.get(filtres.tri, lambda e: (e["date_limite"] is None, e["date_limite"] or ""))
        resultats.sort(key=cle_tri, reverse=filtres.tri in ("publication", "detection"))
        resultats = regrouper_doublons(resultats)
        return {"resultats": resultats, "compteurs": compteurs, "plateformes": [(p, libelle_plateforme(p)) for p in plateformes],
                "departements": sorted(departements), "derniere_campagne": derniere, "filtres": filtres,
                "zone_hors_69": zone, "nb_groupes_doublons": max([e["groupe_doublon"] or 0 for e in resultats] or [0])}

    @property
    def zone_hors_69(self) -> list[str]:
        """Filtre d'affichage « AURA hors 69 » hors session (CLI, tests) : départements du profil **historique** (résolution
        ``profil_code = NULL``) sauf le Rhône — jamais l'union des fichiers du dossier. Les routes Web passent la zone du profil de
        l'entreprise de la session (``zone_hors_69=…``)."""
        if not hasattr(self, "_zone_hors_69"):
            self._zone_hors_69 = svc_profils.zone_hors_69(svc_profils.pour_entreprise(self.config, None))
        return self._zone_hors_69

    @staticmethod
    def _marques(cnx) -> dict:
        """Décisions manuelles : ``decisions`` clé → na | a_repondre | depose ; ``telecharges`` clé → version de la consultation au moment
        du marquage ; ``notes`` clé → {texte, couleur}. Jamais écrites par un scan."""
        decisions = {r[0]: r[1] for r in cnx.execute("SELECT cle, statut FROM avis_utilisateur WHERE statut IN (?,?,?)", DECISIONS)}
        telecharges = {r[0]: r[1] for r in cnx.execute("SELECT cle, version_consultation FROM telechargements_dce WHERE etat=?", (STATUT_TELECHARGE,))}
        notes = {r[0]: {"texte": r[1] or "", "couleur": r[2] or ""} for r in cnx.execute("SELECT cle, texte, couleur FROM notes_ao")}
        return {"decisions": decisions, "telecharges": telecharges, "notes": notes}

    @staticmethod
    def _marquer(e: dict, ligne: dict, marques: dict) -> None:
        cle = ligne["cle"]
        decision = marques["decisions"].get(cle)
        e["decision"] = decision
        e["decision_libelle"] = LIBELLES_DECISIONS.get(decision, "")
        e["na"] = decision == STATUT_NA
        e["a_repondre"] = decision == STATUT_A_REPONDRE
        e["depose"] = decision == STATUT_DEPOSE
        telecharges = marques["telecharges"]
        e["telecharge"] = cle in telecharges
        version = telecharges.get(cle)
        e["telecharge_version"] = version
        # « téléchargé mais modifié depuis » : la consultation a une version plus récente que celle marquée téléchargée
        e["telecharge_modifie_depuis"] = bool(e["telecharge"] and version is not None and (ligne.get("version_courante") or 0) > version)
        note = marques["notes"].get(cle) or {}
        e["note"] = note.get("texte", "")
        e["note_couleur"] = note.get("couleur", "")
        # « marché unique » : uniquement quand la plateforme l'a dit explicitement (nb_lots == 0) ; None = inconnu, jamais déduit
        e["marche_unique"] = e.get("nb_lots") == 0
        e.setdefault("groupe_doublon", None)

    @staticmethod
    def _dans_onglet(e: dict, onglet: str) -> bool:
        """Onglets de décision (N/A, À répondre, Déposés, Téléchargés) et vue Marchés uniques = appartenance directe.
        N/A : exclu d'Actifs / Nouveaux / Modifiés, conservé dans Clôturés et Tous. Téléchargé et Déposé : exclus d'Actifs / Nouveaux
        (plus « à traiter »), **conservés dans Modifiés** (le dossier récupéré / déposé a pu changer), Clôturés et Tous.
        À répondre : aucune exclusion (l'AO reste à traiter partout)."""
        if onglet == "na":
            return bool(e.get("na"))
        if onglet == "a_repondre":
            return bool(e.get("a_repondre"))
        if onglet == "deposes":
            return bool(e.get("depose"))
        if onglet == "telecharges":
            return bool(e.get("telecharge"))
        if onglet == "marches_uniques":
            return bool(e.get("marche_unique"))
        if onglet in EXCLURE_NA and e.get("na"):
            return False
        if onglet in EXCLURE_TELECHARGE and e.get("telecharge"):
            return False
        if onglet in EXCLURE_DEPOSE and e.get("depose"):
            return False
        return e["statut"] in FAMILLES[onglet]

    def _filtre_secondaire(self, e: dict, filtres: "Filtres", zone_hors_69: list[str]) -> bool:
        """Filtres autres que l'onglet (département ou « AURA hors 69 », confirmés, jours restants, texte) — mêmes règles que :meth:`lister`."""
        if filtres.departement == AURA_HORS_69:
            if not any(d in zone_hors_69 for d in e["departements"]):
                return False
        elif filtres.departement and filtres.departement not in e["departements"]:
            return False
        if filtres.masquer_non_confirmes and e["niveau"] != "confirme":
            return False
        if filtres.jours_min is not None and (e["jours_restants"] is None or e["jours_restants"] < filtres.jours_min):
            return False
        texte = filtres.texte.lower()
        if texte:
            meule = " ".join(str(x) for x in (e["intitule"], e["acheteur"], e["reference"], e["objet"], e["lieu"],
                                               " ".join(lp["intitule"] or "" for lp in e["lots_pertinents"])) if x).lower()
            if texte not in meule:
                return False
        return True

    def compteurs_accueil(self) -> dict:
        cnx = ouvrir_app(self.db)
        try:
            derniere = self.derniere_campagne_terminee(cnx)
            obs = self.observations_campagne(cnx, derniere["id"] if derniere else None)
            lignes = [dict(l) for l in cnx.execute("SELECT * FROM consultations WHERE profil_correspond=1")]
            nb_total = cnx.execute("SELECT count(*) FROM consultations").fetchone()[0]
            marques = self._marques(cnx)
        finally:
            cnx.close()
        actifs = nouveaux = modifies = 0
        for l in lignes:
            e = enrichir_consultation(l, obs.get(l["cle"]))
            self._marquer(e, l, marques)
            if self._dans_onglet(e, "actifs"):
                actifs += 1
            if self._dans_onglet(e, "nouveaux"):
                nouveaux += 1
            if self._dans_onglet(e, "modifies"):
                modifies += 1
        return {"actifs": actifs, "nouveaux": nouveaux, "modifies": modifies, "retenus": len(lignes), "connus": nb_total, "derniere_campagne": derniere}

    # ---- fiche -------------------------------------------------------------------------------------------------
    def fiche(self, cle: str) -> Optional[dict]:
        suivi = Suivi(self.db)
        try:
            h = suivi.historique(cle)
        finally:
            suivi.fermer()
        if not h:
            return None
        cnx = ouvrir_app(self.db)
        try:
            derniere = self.derniere_campagne_terminee(cnx)
            obs = self.observations_campagne(cnx, derniere["id"] if derniere else None)
            examens = [dict(r) for r in cnx.execute(
                "SELECT e.*, s.collecte_le FROM examens e LEFT JOIN scans s ON s.id=e.scan_id WHERE e.cle=? ORDER BY e.id DESC LIMIT 20", (cle,))]
            evenements = [dict(r) for r in cnx.execute("SELECT * FROM evenements WHERE cle=? ORDER BY id DESC LIMIT 20", (cle,))]
            scans_obs = {r["id"]: dict(r) for r in cnx.execute(
                "SELECT id, campagne_id, plateforme, collecte_le FROM scans WHERE id IN (SELECT scan_id FROM observations WHERE cle=?)", (cle,))}
            dce = cnx.execute("SELECT * FROM telechargements_dce WHERE cle=?", (cle,)).fetchone()
            avis_util = cnx.execute("SELECT * FROM avis_utilisateur WHERE cle=?", (cle,)).fetchone()
            note_row = cnx.execute("SELECT mis_a_jour_le FROM notes_ao WHERE cle=?", (cle,)).fetchone()
            marques = self._marques(cnx)
            doublons = IndexDoublons.depuis_base(cnx).doublons(h["consultation"])
            origine = origine_de(cnx, cle)
            rectificatifs_lies = rectificatifs_de(cnx, cle)
        finally:
            cnx.close()
        e = enrichir_consultation(h["consultation"], obs.get(cle))
        changements = []
        for c in h["changements"]:
            changements.append({**c, "avant": _json(c["avant_json"]), "apres": _json(c["apres_json"]), "detail": _json(c["detail_json"]) or {},
                                "rectificatif_possible": c["champ"] in CHAMPS_RECTIFICATIF})
        observations = [{**o, "campagne_id": scans_obs.get(o["scan_id"], {}).get("campagne_id")} for o in h["observations"]]
        e.update({"versions": h["versions"], "changements": changements, "observations": observations, "examens": examens,
                  "evenements": evenements, "dce_etat": dce["etat"] if dce else "non_telecharge",
                  "modification_detectee": any(c["rectificatif_possible"] for c in changements),
                  "doublons_probables": doublons, "doublons_plateformes": IndexDoublons.plateformes(doublons),
                  "na_depuis": avis_util["defini_le"] if avis_util else None, "decision_depuis": avis_util["defini_le"] if avis_util else None,
                  "telecharge_depuis": dce["mis_a_jour_le"] if dce and dce["etat"] == STATUT_TELECHARGE else None,
                  "note_mis_a_jour_le": note_row["mis_a_jour_le"] if note_row else None,
                  "origine": origine, "rectificatifs_lies": rectificatifs_lies,
                  # affichage seulement (jamais un lien) : le titre évoque un rectificatif sans origine connue
                  "titre_rectificatif": bool(re.search(r"\brectificatif", e["intitule"] or "", re.I))})
        self._marquer(e, h["consultation"], marques)
        e["nom_repertoire"] = generer_nom_repertoire(e)          # proposition recalculée à chaque affichage, jamais persistée
        return e

    # ---- décisions utilisateur -------------------------------------------------------------------------------
    def definir_decision(self, cle: str, statut: str, utilisateur_id: int | None = None, entreprise_id: int | None = None) -> bool:
        """Décision manuelle exclusive sur un AO : ``na`` (pas intéressé), ``a_repondre`` (à traiter), ``depose`` (réponse déposée par
        l'entreprise, **hors AO-SCAN** — rien n'est envoyé à une plateforme). Une décision remplace la précédente pour cet AO ;
        jamais touchée par un scan."""
        if statut not in DECISIONS:
            raise ValueError(f"décision inconnue : {statut!r}")
        cnx = ouvrir_app(self.db)
        try:
            if not cnx.execute("SELECT 1 FROM consultations WHERE cle=?", (cle,)).fetchone():
                return False
            cnx.execute("INSERT INTO avis_utilisateur(cle, statut, defini_le, utilisateur_id, entreprise_id) VALUES (?,?,?,?,?) "
                        "ON CONFLICT(cle) DO UPDATE SET statut=excluded.statut, defini_le=excluded.defini_le, utilisateur_id=excluded.utilisateur_id, "
                        "entreprise_id=excluded.entreprise_id",
                        (cle, statut, maintenant_iso(), utilisateur_id, entreprise_id))
            cnx.commit()
            return True
        finally:
            cnx.close()

    def retirer_decision(self, cle: str, statut: str) -> bool:
        """Retire la décision ``statut`` si c'est bien celle en place (une autre décision n'est jamais effacée par erreur)."""
        cnx = ouvrir_app(self.db)
        try:
            cur = cnx.execute("DELETE FROM avis_utilisateur WHERE cle=? AND statut=?", (cle, statut))
            cnx.commit()
            return bool(cur.rowcount)
        finally:
            cnx.close()

    def definir_na(self, cle: str, utilisateur_id: int | None = None, entreprise_id: int | None = None) -> bool:
        """Marque un AO « N/A » (pas intéressé). Décision manuelle, jamais touchée par un scan."""
        return self.definir_decision(cle, STATUT_NA, utilisateur_id, entreprise_id)

    # ---- notes -------------------------------------------------------------------------------------------------
    def note(self, cle: str) -> dict:
        cnx = ouvrir_app(self.db)
        try:
            r = cnx.execute("SELECT texte, couleur, mis_a_jour_le FROM notes_ao WHERE cle=?", (cle,)).fetchone()
        finally:
            cnx.close()
        return {"texte": r["texte"] or "", "couleur": r["couleur"] or "", "mis_a_jour_le": r["mis_a_jour_le"]} if r else {"texte": "", "couleur": "", "mis_a_jour_le": None}

    def definir_note(self, cle: str, texte: str, couleur: str, utilisateur_id: int | None = None, entreprise_id: int | None = None) -> Optional[dict]:
        """Commentaire libre + couleur d'un AO (persistants, modifiables ; texte tronqué à NOTE_MAX, couleur hors liste → aucune).
        Texte vide **et** aucune couleur → la note est supprimée. Jamais touchée par un scan. ``None`` si l'AO est inconnu."""
        texte = (texte or "").strip()[:NOTE_MAX]
        couleur = couleur if couleur in COULEURS_NOTE else ""
        cnx = ouvrir_app(self.db)
        try:
            if not cnx.execute("SELECT 1 FROM consultations WHERE cle=?", (cle,)).fetchone():
                return None
            if not texte and not couleur:
                cnx.execute("DELETE FROM notes_ao WHERE cle=?", (cle,))
                cnx.commit()
                return {"texte": "", "couleur": "", "mis_a_jour_le": None}
            quand = maintenant_iso()
            cnx.execute("INSERT INTO notes_ao(cle, texte, couleur, mis_a_jour_le, utilisateur_id, entreprise_id) VALUES (?,?,?,?,?,?) "
                        "ON CONFLICT(cle) DO UPDATE SET texte=excluded.texte, couleur=excluded.couleur, mis_a_jour_le=excluded.mis_a_jour_le, "
                        "utilisateur_id=excluded.utilisateur_id, entreprise_id=excluded.entreprise_id",
                        (cle, texte, couleur, quand, utilisateur_id, entreprise_id))
            cnx.commit()
            return {"texte": texte, "couleur": couleur, "mis_a_jour_le": quand}
        finally:
            cnx.close()

    def supprimer_note(self, cle: str) -> bool:
        cnx = ouvrir_app(self.db)
        try:
            cur = cnx.execute("DELETE FROM notes_ao WHERE cle=?", (cle,))
            cnx.commit()
            return bool(cur.rowcount)
        finally:
            cnx.close()

    def definir_telecharge(self, cle: str, utilisateur_id: int | None = None, entreprise_id: int | None = None) -> bool:
        """Marque un AO « Téléchargé » (dossier déjà récupéré à la main — **rien n'est téléchargé ici**). La version courante de la
        consultation est mémorisée : une modification ultérieure la dépassera (« téléchargé mais modifié depuis ») sans jamais effacer
        le statut. Jamais touché par un scan."""
        cnx = ouvrir_app(self.db)
        try:
            c = cnx.execute("SELECT version_courante FROM consultations WHERE cle=?", (cle,)).fetchone()
            if not c:
                return False
            cnx.execute("INSERT INTO telechargements_dce(cle, etat, version_consultation, mis_a_jour_le, utilisateur_id, entreprise_id) VALUES (?,?,?,?,?,?) "
                        "ON CONFLICT(cle) DO UPDATE SET etat=excluded.etat, version_consultation=excluded.version_consultation, "
                        "mis_a_jour_le=excluded.mis_a_jour_le, utilisateur_id=excluded.utilisateur_id, entreprise_id=excluded.entreprise_id",
                        (cle, STATUT_TELECHARGE, c["version_courante"], maintenant_iso(), utilisateur_id, entreprise_id))
            cnx.commit()
            return True
        finally:
            cnx.close()

    def retirer_telecharge(self, cle: str) -> bool:
        cnx = ouvrir_app(self.db)
        try:
            cur = cnx.execute("DELETE FROM telechargements_dce WHERE cle=? AND etat=?", (cle, STATUT_TELECHARGE))
            cnx.commit()
            return bool(cur.rowcount)
        finally:
            cnx.close()

    def marques(self, cle: str, filtres: "Filtres | None" = None, zone_hors_69: list[str] | None = None) -> Optional[dict]:
        """État des décisions manuelles d'un AO (+ ``dans_vue`` : reste-t-il visible avec les filtres donnés ?) et compteurs des onglets —
        réponse des actions asynchrones du tableau. ``None`` si l'AO est inconnu."""
        filtres = filtres or Filtres()
        zone = self.zone_hors_69 if zone_hors_69 is None else zone_hors_69
        donnees = self.lister(filtres, zone_hors_69=zone)
        cnx = ouvrir_app(self.db)
        try:
            derniere = self.derniere_campagne_terminee(cnx)
            obs = self.observations_campagne(cnx, derniere["id"] if derniere else None)
            l = cnx.execute("SELECT * FROM consultations WHERE cle=?", (cle,)).fetchone()
            marques = self._marques(cnx)
        finally:
            cnx.close()
        if not l:
            return None
        l = dict(l)
        e = enrichir_consultation(l, obs.get(cle))
        self._marquer(e, l, marques)
        visible = (filtres.inclure_non_retenus or bool(l.get("profil_correspond"))) and (not filtres.plateforme or filtres.plateforme == l["plateforme"]) \
            and self._dans_onglet(e, filtres.etat) and self._filtre_secondaire(e, filtres, zone)
        return {"cle": cle, "na": e["na"], "a_repondre": e["a_repondre"], "depose": e["depose"], "decision": e["decision"],
                "telecharge": e["telecharge"], "telecharge_modifie_depuis": e["telecharge_modifie_depuis"],
                "note": e["note"], "note_couleur": e["note_couleur"], "marche_unique": e["marche_unique"],
                "statut": e["statut"], "dans_vue": visible, "compteurs": donnees["compteurs"]}

    def retirer_na(self, cle: str) -> bool:
        return self.retirer_decision(cle, STATUT_NA)

    # ---- export --------------------------------------------------------------------------------------------------
    COLONNES_EXPORT = (("statut", "Statut"), ("decision", "Décision"), ("telecharge", "Téléchargé"), ("intitule", "Objet"),
                       ("reference", "Référence"), ("acheteur", "Acheteur"), ("plateforme", "Plateforme"), ("departements", "Département"),
                       ("lieu", "Lieu"), ("date_publication", "Date publication"), ("date_limite", "Date clôture"), ("jours_restants", "Jours restants"),
                       ("lots_pertinents", "Lots pertinents"), ("marche_unique", "Marché unique"), ("doublon", "Doublon possible"),
                       ("rectificatif", "Rectificatif"), ("note", "Commentaire / note"), ("note_couleur", "Couleur note"), ("url", "URL de l'AO"),
                       ("cle", "Clé AO-SCAN"))

    def lignes_export(self, filtres: Filtres, zone_hors_69: list[str] | None = None) -> list[dict]:
        """Lignes de l'export Excel = **exactement** la vue courante (:meth:`lister` avec les mêmes filtres, même ordre, doublons
        regroupés). Valeurs lisibles uniquement : aucun secret, aucun identifiant de compte, aucune donnée technique interne."""
        out = []
        for e in self.lister(filtres, zone_hors_69=zone_hors_69)["resultats"]:
            out.append({
                "statut": e["statut_libelle"] + (" · à confirmer" if e["niveau"] != "confirme" and e["retenu"] else ""),
                "decision": e["decision_libelle"],
                "telecharge": ("oui" + (" (modifié depuis)" if e["telecharge_modifie_depuis"] else "")) if e["telecharge"] else "",
                "intitule": e["intitule"], "reference": e["reference"] or "", "acheteur": e["acheteur"] if e["acheteur"] != "—" else "",
                "plateforme": e["plateforme_libelle"], "departements": ", ".join(e["departements"]), "lieu": e["lieu"] if e["lieu"] != "—" else "",
                "date_publication": (e["date_publication"] or "")[:10], "date_limite": (e["date_limite"] or "")[:10],
                "jours_restants": e["jours_restants"] if e["jours_restants"] is not None else "",
                "lots_pertinents": " | ".join((f"{l['numero']} " if l["numero"] else "") + (l["intitule"] or "") for l in e["lots_pertinents"]),
                "marche_unique": "oui" if e["marche_unique"] else "",
                "doublon": (", ".join(e["doublons_plateformes"]) + (f" (groupe {e['groupe_doublon']})" if e["groupe_doublon"] else "")) if e["doublons_plateformes"] else "",
                "rectificatif": "oui" if e["rectificatif"] else "",
                "note": e["note"], "note_couleur": e["note_couleur"], "url": e["url_fiche"] or "", "cle": e["cle"],
            })
        return out

    def preparer_suppression(self, cles: list[str]) -> dict:
        """Vérifie que chaque clé existe et appartient à la vue Clôturés (clôturée ou expirée). Renvoie {acceptees, refusees}."""
        cnx = ouvrir_app(self.db)
        try:
            derniere = self.derniere_campagne_terminee(cnx)
            obs = self.observations_campagne(cnx, derniere["id"] if derniere else None)
            na = {r[0] for r in cnx.execute("SELECT cle FROM avis_utilisateur WHERE statut=?", (STATUT_NA,))}
            acceptees, refusees = [], []
            for cle in dict.fromkeys(cles):
                l = cnx.execute("SELECT * FROM consultations WHERE cle=?", (cle,)).fetchone()
                if not l:
                    refusees.append({"cle": cle, "motif": "inconnue"}); continue
                e = enrichir_consultation(dict(l), obs.get(cle))
                e["na"] = cle in na
                if e["statut"] in FAMILLES["clotures"]:
                    acceptees.append(e)
                else:
                    refusees.append({"cle": cle, "motif": f"statut {e['statut_libelle']} : suppression réservée aux AO clôturés"})
            return {"acceptees": acceptees, "refusees": refusees}
        finally:
            cnx.close()

    def supprimer(self, cles: list[str], utilisateur_id: int | None = None) -> dict:
        """Suppression volontaire d'AO **clôturés** : toutes les données rattachées à la consultation sont retirées
        (observations, changements, versions, DCE réservé, avis utilisateur, liens de rectificatif, examens) et la clé
        est mémorisée dans ``suppressions`` (exclusion des scans futurs). Les ``evenements`` (journal de campagne) et les
        compteurs des scans passés sont conservés : l'historique d'une campagne n'est pas réécrit. Transactionnel."""
        prep = self.preparer_suppression(cles)
        if prep["refusees"]:
            raise SuppressionRefusee("; ".join(f"{r['cle']} ({r['motif']})" for r in prep["refusees"]))
        cnx = ouvrir_app(self.db)
        try:
            quand = maintenant_iso()
            cnx.execute("BEGIN")
            for e in prep["acceptees"]:
                cle = e["cle"]
                for table, colonne in (("observations", "cle"), ("changements", "cle"), ("versions", "cle"), ("telechargements_dce", "cle"),
                                       ("avis_utilisateur", "cle"), ("notes_ao", "cle"), ("liens_rectificatifs", "cle_rectificatif"),
                                       ("liens_rectificatifs", "cle_origine"), ("examens", "cle")):
                    cnx.execute(f"DELETE FROM {table} WHERE {colonne}=?", (cle,))
                cnx.execute("INSERT OR REPLACE INTO suppressions(cle, plateforme, intitule, date_limite, etat, supprime_le, utilisateur_id) VALUES (?,?,?,?,?,?,?)",
                            (cle, e["plateforme"], e["intitule"], e["date_limite"], e["statut"], quand, utilisateur_id))
                cnx.execute("DELETE FROM consultations WHERE cle=?", (cle,))
            cnx.execute("COMMIT")
        except Exception:
            cnx.execute("ROLLBACK")
            raise
        finally:
            cnx.close()
        return {"supprimees": [e["cle"] for e in prep["acceptees"]], "nombre": len(prep["acceptees"])}

    @staticmethod
    def cles_supprimees(cnx, plateforme: str | None = None) -> set[str]:
        sql, params = "SELECT cle FROM suppressions", []
        if plateforme:
            sql += " WHERE plateforme=?"; params.append(plateforme)
        return {r[0] for r in cnx.execute(sql, params)}

    # ---- contrôle « AO manquant » ------------------------------------------------------------------------------
    def controler(self, reference: str = "", url: str = "", texte: str = "", plateforme: str = "") -> dict:
        reference, url, texte = reference.strip(), url.strip(), texte.strip()
        cle_url, pf_url = cle_depuis_url(url) if url else (None, None)
        plateforme = plateforme or pf_url or ""
        cnx = ouvrir_app(self.db)
        try:
            derniere = self.derniere_campagne_terminee(cnx)
            obs = self.observations_campagne(cnx, derniere["id"] if derniere else None)
            trouvees: dict[str, dict] = {}

            def chercher(sql, params):
                for l in cnx.execute(sql, params):
                    trouvees.setdefault(l["cle"], dict(l))

            if cle_url:
                chercher("SELECT * FROM consultations WHERE cle=?", (cle_url,))
            if url:
                chercher("SELECT * FROM consultations WHERE url_fiche=? OR donnees_json LIKE ?", (url, f"%{_like(url)}%"))
            if reference:
                chercher("SELECT * FROM consultations WHERE cle=? OR id_plateforme=? OR reference=? COLLATE NOCASE", (reference, reference, reference))
                chercher("SELECT * FROM consultations WHERE reference LIKE ? OR id_plateforme LIKE ? OR cle LIKE ?", (f"%{_like(reference)}%",) * 3)
            if texte and len(texte) >= 4:
                chercher("SELECT * FROM consultations WHERE intitule LIKE ? OR organisme LIKE ?", (f"%{_like(texte)}%", f"%{_like(texte)}%"))
            if plateforme:
                trouvees = {k: v for k, v in trouvees.items() if v["plateforme"] == plateforme}
            examens = []
            if not trouvees:
                conds, params = [], []
                if cle_url:
                    conds.append("cle=?"); params.append(cle_url)
                if reference:
                    conds.append("(cle LIKE ? OR intitule LIKE ?)"); params += [f"%{_like(reference)}%", f"%{_like(reference)}%"]
                if texte and len(texte) >= 4:
                    conds.append("intitule LIKE ?"); params.append(f"%{_like(texte)}%")
                if conds:
                    sql = "SELECT e.*, s.collecte_le FROM examens e LEFT JOIN scans s ON s.id=e.scan_id WHERE (" + " OR ".join(conds) + ")"
                    if plateforme:
                        sql += " AND e.plateforme=?"; params.append(plateforme)
                    examens = [dict(r) for r in cnx.execute(sql + " ORDER BY e.id DESC LIMIT 20", params)]
            conds, params = [], []
            if cle_url:
                conds.append("cle=?"); params.append(cle_url)
            if reference:
                conds.append("(cle LIKE ? OR intitule LIKE ?)"); params += [f"%{_like(reference)}%", f"%{_like(reference)}%"]
            if texte and len(texte) >= 4:
                conds.append("intitule LIKE ?"); params.append(f"%{_like(texte)}%")
            supprimees = [dict(r) for r in cnx.execute("SELECT * FROM suppressions WHERE " + " OR ".join(conds) + " ORDER BY supprime_le DESC LIMIT 20", params)] if conds else []
            scans_recents = [dict(r) for r in cnx.execute(
                "SELECT s.id, s.plateforme, s.collecte_le, s.liste_complete, s.campagne_id, s.erreurs_json, s.stats_json FROM scans s "
                + ("WHERE s.plateforme=? " if plateforme else "") + "ORDER BY s.id DESC LIMIT 5", (plateforme,) if plateforme else ())]
        finally:
            cnx.close()
        for s in scans_recents:
            s["nb_erreurs"] = len(json.loads(s.get("erreurs_json") or "[]"))
            st = json.loads(s.get("stats_json") or "{}")
            s["lignes"] = st.get("liste_lignes")
            s["quota_atteint"] = st.get("quota_atteint")
            s["captcha"] = st.get("captcha_rencontre")
            s["authentification"] = st.get("authentification")
        return {"reference": reference, "url": url, "texte": texte, "plateforme": plateforme, "cle_url": cle_url,
                "trouvees": [enrichir_consultation(l, obs.get(l["cle"])) for l in trouvees.values()],
                "examens": [{**x, "raisons_rejet": _json(x["raisons_rejet_json"]) or [], "criteres": _json(x["criteres_json"]) or []} for x in examens],
                "supprimees": supprimees, "scans_recents": scans_recents}


# ---- doublons possibles : regroupement visuel -----------------------------------------------------------------------
def regrouper_doublons(resultats: list[dict]) -> list[dict]:
    """Groupes de doublons possibles **parmi les lignes affichées** : fermeture transitive de la relation « doublon de »
    (:class:`IndexDoublons`), groupes numérotés dans l'ordre d'apparition (``groupe_doublon`` = 1, 2, …, None sinon) et membres placés
    **consécutivement** à la position du premier rencontré (le tri est conservé pour tout le reste). Aide visuelle seulement : aucune
    fusion, aucune suppression, aucune modification des clés. Une ligne dont les doublons ne sont pas dans la vue garde
    ``doublons`` renseigné (colonne « Doublon possible ») mais n'a pas de groupe."""
    par_cle = {e["cle"]: e for e in resultats}
    groupe: dict[str, int] = {}
    membres_de: dict[int, list[str]] = {}
    n = 0
    for e in resultats:
        if e["cle"] in groupe or not e.get("doublons"):
            continue
        vus, pile, membres = {e["cle"]}, [e], [e["cle"]]
        while pile:
            for d in pile.pop().get("doublons") or []:
                y = par_cle.get(d["cle"])
                if y is not None and y["cle"] not in vus:
                    vus.add(y["cle"]); membres.append(y["cle"]); pile.append(y)
        if len(membres) < 2:
            continue
        n += 1
        for cle in membres:
            groupe[cle] = n
        membres_de[n] = membres
    if not groupe:
        for e in resultats:
            e["groupe_doublon"] = None
        return resultats
    position = {e["cle"]: i for i, e in enumerate(resultats)}
    ordre, emis = [], set()
    for e in resultats:
        if e["cle"] in emis:
            continue
        g = groupe.get(e["cle"])
        cles = sorted(membres_de[g], key=position.get) if g else [e["cle"]]
        for cle in cles:
            x = par_cle[cle]
            x["groupe_doublon"] = groupe.get(cle)
            ordre.append(x); emis.add(cle)
    return ordre


# ---- utilitaires ----------------------------------------------------------------------------------------------------
def _json(v):
    try:
        return json.loads(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return v


def _like(v: str) -> str:
    """Valeur pour LIKE (les jokers saisis par l'utilisateur sont tolérés : recherche volontairement souple)."""
    return v


_DOMAINES = {"marchespublics.ain.fr": "ain", "www.marches-publics.gouv.fr": "place", "marches-publics.gouv.fr": "place",
             "www.achatpublic.com": "achatpublic", "achatpublic.com": "achatpublic", "www.e-marchespublics.com": "emp",
             "e-marchespublics.com": "emp", "awsolutions.fr": "aws", "www.awsolutions.fr": "aws"}


def cle_depuis_url(url: str) -> tuple[Optional[str], Optional[str]]:
    """URL d'une plateforme → (clé de suivi si reconstituable, code plateforme). Jamais de requête réseau."""
    try:
        u = urlparse(url.strip())
    except ValueError:
        return None, None
    hote = (u.netloc or "").lower()
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    pf = _DOMAINES.get(hote)
    if pf is None and hote.endswith("marches-publics.info"):
        pf = "aws"
    if pf in ("ain", "place"):
        m = re.search(r"/consultation/(\d+)", u.path)
        id_ = m.group(1) if m else q.get("id")
        org = q.get("orgAcronyme") or q.get("orgAccronyme")
        if id_ and org:
            return f"{pf}:{id_}:{org}", pf
        return None, pf
    if pf == "achatpublic":
        return (f"achatpublic:{q['PCSLID']}", pf) if q.get("PCSLID") else (None, pf)
    if pf == "emp":
        m = re.search(r"/(\d{6,}-\d{4})/?$", u.path)
        return (f"emp:{m.group(1)}", pf) if m else (None, pf)
    if pf == "aws":
        return None, pf          # la référence AWS n'est pas dans l'URL de l'avis ; recherche par URL/texte
    return None, pf
