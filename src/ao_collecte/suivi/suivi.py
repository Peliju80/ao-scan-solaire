"""Enregistrement d'un scan et détection des changements entre deux collectes.

Statuts attribués à chaque consultation lors d'un scan :

- ``NOUVEAU``   : clé jamais vue (version 1). Si elle n'est déjà plus active (vue seulement dans le RSS et
                  date limite dépassée), elle est créée directement à l'état ``cloturee``.
- ``IDENTIQUE`` : aucun champ suivi n'a changé (voir :mod:`diff`). L'instantané courant est rafraîchi
                  (enrichissement : fiche/lots lus cette fois-ci) sans créer de version.
- ``MODIFIE``   : au moins un champ suivi a changé → nouvelle version + lignes ``changements``.
- ``REAPPARU``  : consultation ``cloturee``/``disparue`` de nouveau présente dans la liste active
                  (+ changements éventuels enregistrés comme pour MODIFIE).
- ``CLOTURE``   : consultation active absente de la liste des consultations actives **et** date limite
                  dépassée (déterminable de façon fiable).
- ``DISPARU``   : absente de la liste active alors que sa date limite n'est pas dépassée (ou inconnue) :
                  retrait/annulation possible, à vérifier — l'état passe à ``disparue``.

Les statuts CLOTURE/DISPARU ne sont attribués que si la liste des consultations actives a été lue sans
erreur lors du scan (``liste_complete``), pour ne pas clôturer à tort après une panne réseau.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from ..mpe.collecte import ResultatCollecte
from ..mpe.modele import Consultation, PlateformeMpe
from .base import ouvrir
from .diff import Changement, comparer, fusionner_meilleur_etat


@dataclass
class BilanScan:
    scan_id: int
    plateforme: str
    nouveaux: list[str] = field(default_factory=list)
    identiques: list[str] = field(default_factory=list)
    modifies: dict[str, list[Changement]] = field(default_factory=dict)
    reapparus: dict[str, list[Changement]] = field(default_factory=dict)
    clotures: list[str] = field(default_factory=list)
    disparus: list[str] = field(default_factory=list)
    liste_complete: bool = True

    def resume(self) -> str:
        return (f"scan #{self.scan_id} {self.plateforme} : {len(self.nouveaux)} nouveau(x), {len(self.identiques)} identique(s), "
                f"{len(self.modifies)} modifié(s), {len(self.reapparus)} réapparu(s), {len(self.clotures)} clôturé(s), "
                f"{len(self.disparus)} disparu(s)" + ("" if self.liste_complete else " — liste incomplète : clôtures non évaluées"))


def _j(v) -> str:
    return json.dumps(v, ensure_ascii=False, sort_keys=True)


def _maintenant() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _rejet_par_exclusion_seule(profil: dict) -> bool:
    """Vrai si le profil rejette la consultation **uniquement** à cause d'un terme d'exclusion (aucune autre raison)."""
    return bool(profil.get("exclusions")) and all(str(r).startswith("exclusion") for r in profil.get("raisons_rejet") or [])


_PREFIXES_REGLE_LOTS = ("lot non répondable", "seul signal métier", "marché unique non répondable")


def _rejet_par_regle_lots_seule(profil: dict) -> bool:
    """Vrai si le profil (règle v3, 21/09/2026) rejette la consultation **uniquement** par la qualification métier par lot
    (lot non répondable / signal conditionnel seul), sans autre raison (catégorie, zone, exclusion)."""
    return bool(profil.get("rejet_metier")) and bool(profil.get("raisons_rejet"))         and all(str(r).startswith(_PREFIXES_REGLE_LOTS) for r in profil.get("raisons_rejet") or [])


def _date_depassee(date_limite: Optional[str], reference: str) -> Optional[bool]:
    """True si ``date_limite`` (ISO) est antérieure à ``reference`` (ISO) ; None si inconnue."""
    if not date_limite:
        return None
    try:
        dl = datetime.fromisoformat(date_limite)
        ref = datetime.fromisoformat(reference)
        if dl.tzinfo is None:
            dl = dl.replace(tzinfo=ref.tzinfo)
        return dl < ref
    except ValueError:
        return None


class Suivi:
    """Couche de persistance/détection. Indépendante de la plateforme : la clé ``plateforme:id:org`` et le
    dictionnaire normalisé ``Consultation.to_dict()`` suffisent."""

    def __init__(self, chemin: str | Path):
        self.cnx: sqlite3.Connection = ouvrir(chemin)

    def fermer(self) -> None:
        self.cnx.close()

    # ---- écriture ----------------------------------------------------------------------------
    def declarer_plateforme(self, pf: PlateformeMpe | dict) -> None:
        d = pf if isinstance(pf, dict) else {"code": pf.code, "nom": pf.nom, "base_url": pf.base_url}
        self.cnx.execute("INSERT INTO plateformes(code, nom, base_url) VALUES (?, ?, ?) "
                         "ON CONFLICT(code) DO UPDATE SET nom = excluded.nom, base_url = excluded.base_url",
                         (d["code"], d.get("nom"), d.get("base_url")))

    def enregistrer_scan(self, res: ResultatCollecte, profil_code: Optional[str] = None,
                         liste_complete: Optional[bool] = None) -> BilanScan:
        """Enregistre le résultat d'une collecte et calcule les statuts. Transactionnel."""
        if liste_complete is None:
            liste_complete = ("liste_lignes" in res.stats) and not any(e.startswith("liste") for e in res.erreurs)
        quand = _maintenant()
        pf = res.plateforme
        self.cnx.execute("INSERT OR IGNORE INTO plateformes(code) VALUES (?)", (pf,))
        cur = self.cnx.execute(
            "INSERT INTO scans(plateforme, collecte_le, enregistre_le, rss_genere_le, profil, liste_complete, stats_json, erreurs_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (pf, res.collecte_le, quand, res.rss_genere_le, profil_code, int(liste_complete), _j(res.stats), _j(res.erreurs)))
        scan_id = cur.lastrowid
        bilan = BilanScan(scan_id=scan_id, plateforme=pf, liste_complete=liste_complete)

        vues: set[str] = set()
        # clés dont la fiche publique dit explicitement « clôturée » (Achatpublic : plus de délai, ni de dépôt, ni de DCE)
        cloturees_fiche = {c.cle for c in res.consultations if c.statut == "cloturee"}
        for c in res.consultations:
            vues.add(c.cle)
            self._traiter_consultation(c, scan_id, res.collecte_le, profil_code, bilan)

        if liste_complete:
            self._traiter_absentes(pf, vues, scan_id, res.collecte_le, bilan, cloturees_fiche)

        self.cnx.execute(
            "UPDATE scans SET nb_nouveau=?, nb_identique=?, nb_modifie=?, nb_cloture=?, nb_disparu=?, nb_reapparu=? WHERE id=?",
            (len(bilan.nouveaux), len(bilan.identiques), len(bilan.modifies), len(bilan.clotures), len(bilan.disparus),
             len(bilan.reapparus), scan_id))
        self.cnx.commit()
        return bilan

    def _traiter_consultation(self, c: Consultation, scan_id: int, quand: str, profil_code: Optional[str], bilan: BilanScan) -> None:
        actif = c.statut == "en_ligne"
        donnees = c.to_dict()
        correspond = bool(c.profil.get("correspond"))
        ligne = self.cnx.execute("SELECT * FROM consultations WHERE cle = ?", (c.cle,)).fetchone()
        if ligne is not None and not correspond and ligne["profil_correspond"] and _rejet_par_exclusion_seule(c.profil):
            # règle d'exclusion du profil (ex. « accord-cadre », 21/09/2026) ajoutée après coup : un AO déjà retenu en base
            # garde son classement — la règle ne vaut que pour les résultats futurs ; trace conservée dans le détail du profil
            c.profil["correspond"] = True
            c.profil["exclusion_ignoree"] = "AO retenu avant la règle d'exclusion : classement conservé"
            correspond = True
        else:
            ancien = json.loads(ligne["profil_detail_json"] or "{}") if ligne is not None else {}
            if ligne is not None and ligne["profil_correspond"] and ancien and c.profil.get("regle") == "lots-v3" \
                    and ancien.get("regle") != "lots-v3" and (correspond or _rejet_par_regle_lots_seule(c.profil)):
                # qualification par lot (règle v3, 21/09/2026) : un AO retenu en base AVANT la règle garde son classement ET son
                # détail de profil d'origine (critères, mots, lots correspondants, niveau) — la règle ne vaut que pour les
                # résultats futurs ; le verdict v3 est conservé à part (``qualification_v3``) pour la comparaison ancien / nouveau
                verdict = c.profil
                c.profil = dict(ancien)
                c.profil["correspond"] = True
                if not verdict.get("correspond"):
                    c.profil["regle_lots_ignoree"] = "AO retenu avant la qualification par lot (v3) : classement conservé"
                c.profil["qualification_v3"] = {k: verdict.get(k) for k in ("regle", "correspond", "decision", "rejet_metier", "raisons_rejet",
                                                                            "qualification", "lots_evalues", "mots_forts_trouves",
                                                                            "conditionnels_trouves", "hors_scope_trouves", "criteres")}
                c.profil["qualification_v3"]["evalue_le"] = quand
                donnees["profil"] = c.profil
                correspond = True

        if ligne is None:
            depassee = _date_depassee(c.date_limite, quand)
            etat = "active" if actif else ("cloturee" if (depassee or c.statut == "cloturee") else "disparue")
            self.cnx.execute(
                "INSERT INTO consultations(cle, plateforme, id_plateforme, org, reference, intitule, organisme, date_limite, url_fiche, "
                "etat, etat_depuis, premiere_detection_le, derniere_observation_le, version_courante, sources_json, "
                "profil_code, profil_correspond, profil_detail_json, donnees_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (c.cle, c.plateforme, str(c.id), c.org, c.reference, c.intitule, c.organisme, c.date_limite, c.url_fiche,
                 etat, quand, quand, quand, 1, _j(c.sources), profil_code if correspond else None, int(correspond),
                 _j(c.profil), _j(donnees)))
            self._inserer_version(c.cle, 1, scan_id, quand, c, donnees)
            self._observer(c.cle, scan_id, "NOUVEAU", 1, True, actif, quand, None if actif else f"créée à l'état {etat}")
            bilan.nouveaux.append(c.cle)
            return

        avant = json.loads(ligne["donnees_json"])
        version = ligne["version_courante"]
        changements = comparer(avant, donnees)
        donnees = fusionner_meilleur_etat(avant, donnees)   # instantané stocké = meilleur état connu
        etait_active = ligne["etat"] == "active"

        if not actif:
            # vue (RSS) mais plus dans la liste active : l'absence est traitée dans _traiter_absentes ;
            # on rafraîchit seulement l'instantané et la date d'observation.
            self._rafraichir(c, ligne, version, quand, profil_code, correspond, donnees, changements, scan_id)
            return

        if changements or not etait_active:
            version += 1
            self._inserer_version(c.cle, version, scan_id, quand, c, donnees)
            for ch in changements:
                self.cnx.execute(
                    "INSERT INTO changements(cle, scan_id, version_avant, version_apres, champ, avant_json, apres_json, detail_json, detecte_le) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (c.cle, scan_id, version - 1, version, ch.champ, _j(ch.avant), _j(ch.apres), _j(ch.detail), quand))
        statut = "REAPPARU" if not etait_active else ("MODIFIE" if changements else "IDENTIQUE")
        self.cnx.execute(
            "UPDATE consultations SET reference=?, intitule=?, organisme=?, date_limite=?, url_fiche=?, etat='active', "
            "etat_depuis = CASE WHEN etat='active' THEN etat_depuis ELSE ? END, derniere_observation_le=?, version_courante=?, "
            "sources_json=?, profil_code = CASE WHEN ? THEN ? ELSE profil_code END, profil_correspond=?, profil_detail_json=?, donnees_json=? "
            "WHERE cle=?",
            (c.reference, c.intitule, c.organisme, c.date_limite, c.url_fiche, quand, quand, version, _j(donnees["sources"]),
             int(correspond), profil_code, int(correspond), _j(c.profil), _j(donnees), c.cle))
        self._observer(c.cle, scan_id, statut, version, True, True, quand, "; ".join(ch.resume() for ch in changements) or None)
        if statut == "REAPPARU":
            bilan.reapparus[c.cle] = changements
        elif statut == "MODIFIE":
            bilan.modifies[c.cle] = changements
        else:
            bilan.identiques.append(c.cle)

    def _rafraichir(self, c, ligne, version, quand, profil_code, correspond, donnees, changements, scan_id) -> None:
        if changements:
            version += 1
            self._inserer_version(c.cle, version, scan_id, quand, c, donnees)
            for ch in changements:
                self.cnx.execute(
                    "INSERT INTO changements(cle, scan_id, version_avant, version_apres, champ, avant_json, apres_json, detail_json, detecte_le) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (c.cle, scan_id, version - 1, version, ch.champ, _j(ch.avant), _j(ch.apres), _j(ch.detail), quand))
        self.cnx.execute(
            "UPDATE consultations SET date_limite=?, derniere_observation_le=?, version_courante=?, sources_json=?, "
            "profil_code = CASE WHEN ? THEN ? ELSE profil_code END, profil_correspond=?, profil_detail_json=?, donnees_json=? WHERE cle=?",
            (c.date_limite, quand, version, _j(donnees["sources"]), int(correspond), profil_code, int(correspond), _j(c.profil), _j(donnees), c.cle))

    def _traiter_absentes(self, pf: str, vues: set[str], scan_id: int, quand: str, bilan: BilanScan,
                          cloturees_fiche: set[str] | None = None) -> None:
        """Consultations actives en base absentes de la liste active de ce scan. Une consultation dont la fiche
        publique indique la clôture (``cloturees_fiche``) est CLOTURE même si sa date limite est inconnue."""
        cloturees_fiche = cloturees_fiche or set()
        actives_scan = {cle for cle in vues
                        if self.cnx.execute("SELECT 1 FROM observations WHERE cle=? AND scan_id=? AND actif=1", (cle, scan_id)).fetchone()}
        for ligne in self.cnx.execute("SELECT cle, date_limite FROM consultations WHERE plateforme=? AND etat='active'", (pf,)).fetchall():
            cle = ligne["cle"]
            if cle in actives_scan:
                continue
            depassee = _date_depassee(ligne["date_limite"], quand)
            if depassee or cle in cloturees_fiche:
                statut, etat, detail = "CLOTURE", "cloturee", (f"date limite {ligne['date_limite']} dépassée, absente de la liste active"
                                                              if depassee else "fiche publique clôturée (plus de délai, de dépôt ni de DCE)")
                bilan.clotures.append(cle)
            else:
                statut, etat, detail = "DISPARU", "disparue", ("absente de la liste active avant la date limite "
                                                                f"{ligne['date_limite']} — retrait/annulation à vérifier")
                bilan.disparus.append(cle)
            self.cnx.execute("UPDATE consultations SET etat=?, etat_depuis=? WHERE cle=?", (etat, quand, cle))
            present = cle in vues
            self._observer(cle, scan_id, statut, None, present, False, quand, detail)

    def _inserer_version(self, cle, version, scan_id, quand, c: Consultation, donnees: dict) -> None:
        self.cnx.execute(
            "INSERT INTO versions(cle, version, scan_id, observe_le, empreinte, empreinte_fiche, sources_json, donnees_json) VALUES (?,?,?,?,?,?,?,?)",
            (cle, version, scan_id, quand, c.empreinte, c.empreinte_fiche, _j(donnees.get("sources", c.sources)), _j(donnees)))

    def _observer(self, cle, scan_id, statut, version, present, actif, quand, detail) -> None:
        self.cnx.execute(
            "INSERT INTO observations(cle, scan_id, statut, version, present, actif, detail, observe_le) VALUES (?,?,?,?,?,?,?,?)",
            (cle, scan_id, statut, version, int(present), int(actif), detail, quand))

    # ---- lecture -----------------------------------------------------------------------------
    def consultation(self, cle: str) -> Optional[dict]:
        l = self.cnx.execute("SELECT * FROM consultations WHERE cle=?", (cle,)).fetchone()
        return dict(l) if l else None

    def historique(self, cle: str) -> dict:
        """Fiche + versions + changements + observations d'une consultation."""
        fiche = self.consultation(cle)
        if not fiche:
            return {}
        versions = [dict(v) for v in self.cnx.execute("SELECT id, version, scan_id, observe_le, empreinte, empreinte_fiche, sources_json FROM versions WHERE cle=? ORDER BY version", (cle,))]
        changements = [dict(c) for c in self.cnx.execute("SELECT * FROM changements WHERE cle=? ORDER BY id", (cle,))]
        observations = [dict(o) for o in self.cnx.execute("SELECT o.*, s.collecte_le FROM observations o JOIN scans s ON s.id=o.scan_id WHERE o.cle=? ORDER BY o.id", (cle,))]
        return {"consultation": fiche, "versions": versions, "changements": changements, "observations": observations}

    def version(self, cle: str, numero: int) -> Optional[dict]:
        v = self.cnx.execute("SELECT donnees_json FROM versions WHERE cle=? AND version=?", (cle, numero)).fetchone()
        return json.loads(v["donnees_json"]) if v else None

    def lister(self, plateforme: Optional[str] = None, etat: Optional[str] = None, correspond: Optional[bool] = None) -> list[dict]:
        sql, params = "SELECT * FROM consultations WHERE 1=1", []
        if plateforme:
            sql += " AND plateforme=?"; params.append(plateforme)
        if etat:
            sql += " AND etat=?"; params.append(etat)
        if correspond is not None:
            sql += " AND profil_correspond=?"; params.append(int(correspond))
        sql += " ORDER BY date_limite"
        return [dict(l) for l in self.cnx.execute(sql, params)]

    def scans(self, plateforme: Optional[str] = None) -> list[dict]:
        sql, params = "SELECT * FROM scans", []
        if plateforme:
            sql += " WHERE plateforme=?"; params.append(plateforme)
        return [dict(l) for l in self.cnx.execute(sql + " ORDER BY id", params)]
