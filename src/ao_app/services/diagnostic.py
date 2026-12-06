"""Diagnostic : campagnes, scans, événements et rapport exportable (JSON), toujours nettoyé.

Le rapport est construit à la demande depuis la base ; il ne contient jamais de secret (``nettoyer_objet``) ni de page
HTML. C'est cette structure qui sera, plus tard, l'unique entrée de l'agent IA (:mod:`ao_app.ia`) — sur clic explicite.
"""
from __future__ import annotations

import json
import platform
import sys
from pathlib import Path
from typing import Optional

import ao_collecte

from ..config import Config
from ..persistance import ouvrir_app
from . import profils as svc_profils
from .normalisation import libelle_plateforme, maintenant_iso, stats_scan
from .redaction import nettoyer_objet

ETATS_CAMPAGNE = {
    "en_cours": ("En cours", "encours"), "terminee": ("Terminée", "ok"), "terminee_avec_erreurs": ("Terminée avec erreurs", "attention"),
    "arretee": ("Arrêtée", "neutre"), "echouee": ("Échouée", "erreur"), "interrompue": ("Interrompue", "erreur"),
    "demandee": ("Demandée — en attente du lanceur", "attention"), "annulee": ("Annulée avant lancement", "neutre"),
}
ETATS_PLATEFORME = {
    "en_attente": ("En attente", "neutre", "○"), "en_cours": ("En cours", "encours", "●"), "termine": ("Terminé", "ok", "✓"),
    "erreur": ("Erreur", "erreur", "✕"), "non_lance": ("Non lancé", "neutre", "–"),
}
DECLENCHEURS = {"manuel": "manuel", "cli": "ligne de commande", "planifie": "planifié", "retro": "scan CLI (avant l'application)"}


def _json(v, defaut=None):
    try:
        return json.loads(v) if v not in (None, "") else defaut
    except (TypeError, ValueError):
        return defaut


class Diagnostic:
    def __init__(self, config: Config, db: "str | Path | None" = None):
        """``db`` = base métier de l'entreprise (:mod:`ao_app.services.espaces`) ; ``None`` = base historique ``Config.db``."""
        self.config = config
        self.db = Path(db) if db is not None else Path(config.db)

    def campagnes(self, limite: int = 50) -> list[dict]:
        cnx = ouvrir_app(self.db)
        try:
            rows = [dict(r) for r in cnx.execute("SELECT * FROM campagnes ORDER BY id DESC LIMIT ?", (limite,))]
            nb_ev = {r[0]: r[1] for r in cnx.execute("SELECT campagne_id, count(*) FROM evenements WHERE niveau='erreur' GROUP BY campagne_id")}
        finally:
            cnx.close()
        for c in rows:
            self._decorer(c)
            c["nb_erreurs"] = nb_ev.get(c["id"], 0)
        return rows

    def _decorer(self, c: dict) -> None:
        c["plateformes"] = _json(c.get("plateformes_json"), [])
        c["progression"] = _json(c.get("progression_json"), {})
        c["bilan"] = _json(c.get("bilan_json"), None)
        c["etat_libelle"], c["etat_classe"] = ETATS_CAMPAGNE.get(c["etat"], (c["etat"], "neutre"))
        c["declencheur_libelle"] = DECLENCHEURS.get(c["declencheur"], c["declencheur"])
        c["plateformes_libelles"] = ", ".join(libelle_plateforme(p) for p in c["plateformes"])

    def campagne(self, campagne_id: int) -> Optional[dict]:
        cnx = ouvrir_app(self.db)
        try:
            c = cnx.execute("SELECT * FROM campagnes WHERE id=?", (campagne_id,)).fetchone()
            if not c:
                return None
            c = dict(c)
            scans = [dict(s) for s in cnx.execute("SELECT * FROM scans WHERE campagne_id=? ORDER BY id", (campagne_id,))]
            evenements = [dict(e) for e in cnx.execute("SELECT * FROM evenements WHERE campagne_id=? ORDER BY id", (campagne_id,))]
            nb_examens = {r[0]: r[1] for r in cnx.execute("SELECT scan_id, count(*) FROM examens WHERE campagne_id=? GROUP BY scan_id", (campagne_id,))}
        finally:
            cnx.close()
        self._decorer(c)
        par_scan = {}
        for s in scans:
            s["stats"] = _json(s.get("stats_json"), {})
            s["erreurs"] = _json(s.get("erreurs_json"), [])
            s["normalise"] = stats_scan(s["stats"], s["erreurs"], s, s["stats"].get("retenues"))
            s["nb_examens"] = nb_examens.get(s["id"], 0)
            par_scan[s["plateforme"]] = s
        lignes = []
        for pf in c["plateformes"]:
            p = dict(c["progression"].get(pf, {"etat": "en_attente"}))
            lib, classe, symbole = ETATS_PLATEFORME.get(p.get("etat"), (p.get("etat"), "neutre", "?"))
            s = par_scan.get(pf)
            if s and not p.get("stats"):
                p["stats"] = s["normalise"]
            lignes.append({"code": pf, "nom": libelle_plateforme(pf), "scan": s, "etat_libelle": lib, "etat_classe": classe, "symbole": symbole, **p})
        c["lignes"] = lignes
        c["evenements"] = evenements
        c["erreurs"] = [e for e in evenements if e["niveau"] == "erreur"]
        c["avertissements"] = [e for e in evenements if e["niveau"] == "avertissement"]
        return c

    def rapport(self, campagne_id: int) -> Optional[dict]:
        """Rapport structuré et nettoyé d'une campagne (export JSON / future entrée de l'agent IA)."""
        c = self.campagne(campagne_id)
        if not c:
            return None
        profil = svc_profils.trouver(self.config, c["profil"]) if c.get("profil") else None
        rapport = {
            "version_rapport": 1,
            "genere_le": maintenant_iso(),
            "campagne": {"id": c["id"], "etat": c["etat"], "declencheur": c["declencheur"], "profil": c["profil"], "demarre_le": c["demarre_le"],
                         "termine_le": c.get("termine_le"), "arret_demande": bool(c.get("arret_demande")), "message": c.get("message"), "bilan": c["bilan"]},
            "regles": {"profil": {"code": profil.code, "version": profil.version, "mots_cles": profil.mots_cles, "cpv": profil.cpv, "categorie": profil.categorie,
                                  "departements": profil.departements, "combinaison": profil.combinaison, "tolerance_fautes": profil.tolerance_fautes}} if profil else None,
            "plateformes": [{"code": l["code"], "nom": l["nom"], "etat": l["etat"], "debut": l.get("debut"), "fin": l.get("fin"), "message": l.get("message"),
                             "scan": ({"id": l["scan"]["id"], "collecte_le": l["scan"]["collecte_le"], "liste_complete": bool(l["scan"]["liste_complete"]),
                                       "fichier_sortie": l["scan"].get("fichier_sortie"), "statistiques_normalisees": l["scan"]["normalise"],
                                       "statistiques_brutes": l["scan"]["stats"], "erreurs_brutes": l["scan"]["erreurs"], "nb_examens": l["scan"]["nb_examens"]}
                                      if l.get("scan") else None)} for l in c["lignes"]],
            "evenements": [{k: e.get(k) for k in ("horodatage", "plateforme", "scan_id", "niveau", "etape", "cle", "url", "code_http", "type_erreur", "message", "source")}
                           for e in c["evenements"]],
            "environnement": {"python": sys.version.split()[0], "ao_collecte": getattr(ao_collecte, "__version__", "0.1"), "os": platform.system()},
            "secrets": "aucun — rapport passé par nettoyer_objet() (jetons, cookies, identifiants, valeurs .env)",
        }
        return nettoyer_objet(rapport)
