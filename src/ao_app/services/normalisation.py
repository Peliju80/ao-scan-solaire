"""Normalisation **côté application** (jamais dans les connecteurs) :

- statistiques homogènes d'un scan (clés hétérogènes : ``examinees`` / ``candidats``…) ;
- parsing des erreurs libres ``res.erreurs`` en événements structurés ;
- statut d'affichage d'une consultation (NOUVEAU / MODIFIE / REAPPARU / EN_COURS / EXPIRE / CLOTURE / DISPARU / ANNULE) ;
- niveau de confirmation, raison principale de détection, rectificatif annoncé, lieu affichable, jours restants.

Rien n'est inventé : chaque fonction renvoie ``None`` / ``"—"`` quand la donnée n'existe pas.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Optional

from .signal_metier import signal as signal_metier

# ---- plateformes -----------------------------------------------------------------------------------------------
LIBELLES_PLATEFORMES = {"ain": "Ain", "aws": "AWS Solutions", "place": "PLACE", "emp": "e-marchespublics", "achatpublic": "Achatpublic"}

DEPARTEMENTS = {
    "01": "Ain", "02": "Aisne", "03": "Allier", "04": "Alpes-de-Haute-Provence", "05": "Hautes-Alpes", "06": "Alpes-Maritimes",
    "07": "Ardèche", "08": "Ardennes", "09": "Ariège", "10": "Aube", "11": "Aude", "12": "Aveyron", "13": "Bouches-du-Rhône",
    "14": "Calvados", "15": "Cantal", "16": "Charente", "17": "Charente-Maritime", "18": "Cher", "19": "Corrèze", "2A": "Corse-du-Sud",
    "2B": "Haute-Corse", "21": "Côte-d'Or", "22": "Côtes-d'Armor", "23": "Creuse", "24": "Dordogne", "25": "Doubs", "26": "Drôme",
    "27": "Eure", "28": "Eure-et-Loir", "29": "Finistère", "30": "Gard", "31": "Haute-Garonne", "32": "Gers", "33": "Gironde",
    "34": "Hérault", "35": "Ille-et-Vilaine", "36": "Indre", "37": "Indre-et-Loire", "38": "Isère", "39": "Jura", "40": "Landes",
    "41": "Loir-et-Cher", "42": "Loire", "43": "Haute-Loire", "44": "Loire-Atlantique", "45": "Loiret", "46": "Lot",
    "47": "Lot-et-Garonne", "48": "Lozère", "49": "Maine-et-Loire", "50": "Manche", "51": "Marne", "52": "Haute-Marne",
    "53": "Mayenne", "54": "Meurthe-et-Moselle", "55": "Meuse", "56": "Morbihan", "57": "Moselle", "58": "Nièvre", "59": "Nord",
    "60": "Oise", "61": "Orne", "62": "Pas-de-Calais", "63": "Puy-de-Dôme", "64": "Pyrénées-Atlantiques", "65": "Hautes-Pyrénées",
    "66": "Pyrénées-Orientales", "67": "Bas-Rhin", "68": "Haut-Rhin", "69": "Rhône", "70": "Haute-Saône", "71": "Saône-et-Loire",
    "72": "Sarthe", "73": "Savoie", "74": "Haute-Savoie", "75": "Paris", "76": "Seine-Maritime", "77": "Seine-et-Marne",
    "78": "Yvelines", "79": "Deux-Sèvres", "80": "Somme", "81": "Tarn", "82": "Tarn-et-Garonne", "83": "Var", "84": "Vaucluse",
    "85": "Vendée", "86": "Vienne", "87": "Haute-Vienne", "88": "Vosges", "89": "Yonne", "90": "Territoire de Belfort",
    "91": "Essonne", "92": "Hauts-de-Seine", "93": "Seine-Saint-Denis", "94": "Val-de-Marne", "95": "Val-d'Oise",
    "971": "Guadeloupe", "972": "Martinique", "973": "Guyane", "974": "La Réunion", "976": "Mayotte", "FR": "France entière",
}


def libelle_plateforme(code: str) -> str:
    return LIBELLES_PLATEFORMES.get(code, code)


# ---- statistiques d'un scan --------------------------------------------------------------------------------------
CLES_STATS = ("examines", "retenus", "nouveaux", "modifies", "identiques", "reapparus", "clotures", "disparus", "erreurs", "requetes", "duree_s")


def stats_scan(stats: dict | None, erreurs: list | None, bilan: dict | None = None, retenus: int | None = None) -> dict:
    """Statistiques homogènes. ``bilan`` = compteurs du suivi (``nb_*`` ou ``BilanScan``). Valeurs absentes → ``None``."""
    st = stats or {}
    b = bilan or {}
    examines = st.get("examinees")
    if examines is None:
        examines = st.get("candidats")
    if retenus is None:
        retenus = st.get("retenues")
    return {
        "examines": examines,
        "retenus": retenus,
        "nouveaux": b.get("nouveaux", b.get("nb_nouveau")),
        "modifies": b.get("modifies", b.get("nb_modifie")),
        "identiques": b.get("identiques", b.get("nb_identique")),
        "reapparus": b.get("reapparus", b.get("nb_reapparu")),
        "clotures": b.get("clotures", b.get("nb_cloture")),
        "disparus": b.get("disparus", b.get("nb_disparu")),
        "erreurs": len(erreurs or []),
        "requetes": st.get("requetes_http"),
        "duree_s": st.get("duree_s"),
    }


def additionner_stats(liste: list[dict]) -> dict:
    total: dict[str, Any] = {k: 0 for k in CLES_STATS if k != "duree_s"}
    total["duree_s"] = 0.0
    for s in liste:
        for k in CLES_STATS:
            v = s.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                total[k] += v
    total["duree_s"] = round(total["duree_s"], 1)
    return total


# ---- erreurs libres → événements structurés ------------------------------------------------------------------------
_RX_HTTP = re.compile(r"\b(\d{3})\s+(?:Client|Server)\s+Error\b")
_RX_URL = re.compile(r"for url:\s*(\S+)")
_RX_TYPE = re.compile(r"\b([A-Z][A-Za-z]*(?:Error|Exception|Interdite|Timeout|Refusee|Authentification))\b")


def parser_erreur(texte: str) -> dict:
    """``"fiche ain:509921:ad_374: 500 Server Error: … for url: https://…"`` → étape, clé, code HTTP, URL, type, message."""
    texte = (texte or "").strip()
    tete, sep, message = texte.partition(": ")
    if not sep:
        tete, message = "", texte
    jetons = tete.split()
    cle = None
    if len(jetons) > 1 and ":" in jetons[-1]:
        cle, etape = jetons[-1], " ".join(jetons[:-1])
    else:
        etape = tete or None
    m_http = _RX_HTTP.search(message)
    m_url = _RX_URL.search(message)
    m_type = _RX_TYPE.search(message)
    return {
        "etape": etape or None,
        "cle": cle,
        "code_http": int(m_http.group(1)) if m_http else None,
        "url": m_url.group(1) if m_url else None,
        "type_erreur": m_type.group(1) if m_type else None,
        "message": message,
    }


# ---- consultation : champs d'affichage -----------------------------------------------------------------------------
def _json(v, defaut):
    if v in (None, ""):
        return defaut
    if isinstance(v, (dict, list)):
        return v
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return defaut


def maintenant_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def date_depassee(date_iso: Optional[str], reference: Optional[str] = None) -> Optional[bool]:
    if not date_iso:
        return None
    try:
        d = datetime.fromisoformat(date_iso)
        ref = datetime.fromisoformat(reference) if reference else datetime.now(timezone.utc).astimezone()
        if d.tzinfo is None:
            d = d.replace(tzinfo=ref.tzinfo)
        return d < ref
    except ValueError:
        return None


def jours_restants(date_iso: Optional[str], reference: Optional[str] = None) -> Optional[int]:
    if not date_iso:
        return None
    try:
        d = datetime.fromisoformat(date_iso)
        ref = datetime.fromisoformat(reference) if reference else datetime.now(timezone.utc).astimezone()
        if d.tzinfo is None:
            d = d.replace(tzinfo=ref.tzinfo)
        return (d.date() - ref.date()).days
    except ValueError:
        return None


NIVEAUX = {
    "confirme": ("Confirmé", "ok"),
    "non_confirme": ("À confirmer", "attention"),
    "candidat_incomplet": ("Incomplet", "attention"),
    "candidat_relaye": ("Relayé (titre seul)", "neutre"),
    "hors_profil": ("Non retenu", "neutre"),
}


def niveau_confirmation(profil: dict) -> str:
    """``profil.niveau`` s'il existe (EMP/AWS) ; sinon déduit des critères locaux : mot/CPV → confirmé, serveur seul → à confirmer."""
    if not profil or not profil.get("correspond"):
        return "hors_profil"
    if profil.get("niveau_metier") == "a_confirmer":
        return "non_confirme"                              # règle v3 : retenu « à confirmer » (type de revêtement non précisé)
    if profil.get("niveau"):
        return profil["niveau"]
    locaux = [c for c in profil.get("criteres", []) if c in ("mots_cles", "cpv")]
    return "confirme" if locaux else "non_confirme"


def raison_detection(profil: dict) -> str:
    crit = set((profil or {}).get("criteres", []))
    mots, cpv = "mots_cles" in crit, "cpv" in crit
    if mots and cpv:
        base = "mot + CPV"
    elif mots:
        base = "mot"
    elif cpv:
        base = "CPV"
    elif "a_confirmer" in crit:
        base = "revêtement de sol générique (à confirmer)"
    elif "recherche_serveur" in crit:
        base = "serveur seul"
    else:
        return "—"
    if profil.get("mots_fuzzy"):
        base += " (fuzzy)"
    if profil.get("sols_seulement"):
        base += " · sols seulement"
    return base


def rectificatif_annonce(donnees: dict) -> bool:
    """Rectificatif explicitement annoncé par la plateforme (Achatpublic : avis ; EMP : lien ; AWS : marqueurs)."""
    if not donnees:
        return False
    for a in donnees.get("avis") or []:
        if a.get("rectificatif") or str(a.get("type") or "").lower().startswith("rectificatif"):
            return True
    comp = donnees.get("complement") or {}
    return bool(comp.get("rectifie") or comp.get("rectificatifs") or comp.get("url_rectificatif"))


def lieu_affichable(donnees: dict) -> str:
    """Libellé géographique connu, sans invention : libellé de lieu, sinon lieu du 1er lot, sinon départements, sinon « — »."""
    if not donnees:
        return "—"
    lib = (donnees.get("lieu_execution_libelle") or "").strip()
    if lib:
        return lib
    for lot in donnees.get("lots") or []:
        if (lot or {}).get("lieu"):
            return str(lot["lieu"]).strip()
    codes = donnees.get("lieux_execution") or []
    if codes:
        return ", ".join(f"{c} — {DEPARTEMENTS[c]}" if c in DEPARTEMENTS else str(c) for c in codes)
    return "—"


def lots_pertinents(donnees: dict, profil: dict) -> list[dict]:
    """Lots correspondant au profil : numéro (si connu) + intitulé, à partir des intitulés retenus par le profil.
    Règle v3 : ``statut`` = « repondable » | « conditionnel » (lot listé grâce à un autre lot répondable)."""
    intitules = set((profil or {}).get("lots_correspondants") or [])
    conditionnels = set((profil or {}).get("lots_conditionnels") or []) | set((profil or {}).get("lots_a_confirmer") or [])
    out = []
    for lot in (donnees or {}).get("lots") or []:
        if lot.get("intitule") in intitules:
            out.append({"numero": lot.get("numero"), "intitule": lot.get("intitule"), "cpv": lot.get("cpv") or [],
                        "statut": "conditionnel" if lot.get("intitule") in conditionnels else "repondable"})
    return out or [{"numero": None, "intitule": i, "cpv": [], "statut": "conditionnel" if i in conditionnels else "repondable"} for i in intitules]


STATUTS_LOTS = {   # règle v3 : statut d'un lot évalué → (libellé, classe CSS)
    "repondable": ("répondable", "ok"),
    "a_confirmer": ("à confirmer", "attention"),
    "conditionnel": ("conditionnel", "attention"),
    "non_repondable": ("non répondable", "neutre"),
    "sans_signal": ("—", "neutre"),
}


def lots_evalues(profil: dict) -> dict[str, dict]:
    """Règle v3 : intitulé de lot → {statut, libelle, classe, forts, conditionnels, bloquants, cpv_forts, cpv_generiques}
    (vide pour un résultat v1/v2). Sert à l'affichage du tableau des lots de la fiche."""
    out: dict[str, dict] = {}
    for e in (profil or {}).get("lots_evalues") or []:
        lib, classe = STATUTS_LOTS.get(e.get("statut"), ("—", "neutre"))
        out[e.get("intitule")] = dict(e, libelle=lib, classe=classe)
    return out


def decision_profil(profil: dict) -> str:
    """Phrase explicative de la décision du moteur (règle v3) ; « — » pour un résultat v1/v2 ou vide."""
    return (profil or {}).get("decision") or "—"


STATUTS = {
    "NOUVEAU": ("Nouveau", "nouveau"),
    "MODIFIE": ("Modifié", "modifie"),
    "REAPPARU": ("Réapparu", "modifie"),
    "EN_COURS": ("En cours", "encours"),
    "EXPIRE": ("Expiré", "cloture"),
    "CLOTURE": ("Clôturé", "cloture"),
    "DISPARU": ("Disparu — à vérifier", "disparu"),
    "ANNULE": ("Annulé", "disparu"),
}
FAMILLES = {   # filtre d'état → statuts d'affichage inclus
    "actifs": {"NOUVEAU", "MODIFIE", "REAPPARU", "EN_COURS"},
    "nouveaux": {"NOUVEAU"},
    "modifies": {"MODIFIE", "REAPPARU"},
    "clotures": {"EXPIRE", "CLOTURE"},
    "tous": set(STATUTS),
}


def statut_affichage(ligne: dict, observation_derniere_campagne: Optional[str], reference: Optional[str] = None) -> str:
    """``ligne`` = ligne ``consultations`` (dict) ; ``observation_derniere_campagne`` = statut observé lors de la dernière
    campagne terminée (None si la consultation n'y a pas été vue)."""
    donnees = _json(ligne.get("donnees_json"), {})
    if (donnees.get("complement") or {}).get("annule"):
        return "ANNULE"
    etat = ligne.get("etat")
    if etat == "cloturee":
        return "CLOTURE"
    if etat == "disparue":
        return "DISPARU"
    if date_depassee(ligne.get("date_limite"), reference):
        return "EXPIRE"
    if observation_derniere_campagne in ("NOUVEAU", "MODIFIE", "REAPPARU"):
        return observation_derniere_campagne
    return "EN_COURS"


def enrichir_consultation(ligne: dict, observation: Optional[str] = None, reference: Optional[str] = None) -> dict:
    """Ligne ``consultations`` → dictionnaire prêt pour l'affichage (tableau et fiche)."""
    donnees = _json(ligne.get("donnees_json"), {})
    profil = _json(ligne.get("profil_detail_json"), {})
    statut = statut_affichage(ligne, observation, reference)
    niveau = niveau_confirmation(profil)
    lib_statut, classe_statut = STATUTS[statut]
    lib_niveau, classe_niveau = NIVEAUX.get(niveau, (niveau, "neutre"))
    return {
        "cle": ligne["cle"],
        "plateforme": ligne["plateforme"],
        "plateforme_libelle": libelle_plateforme(ligne["plateforme"]),
        "id_plateforme": ligne.get("id_plateforme"),
        "reference": ligne.get("reference") or donnees.get("reference"),
        "intitule": ligne.get("intitule") or donnees.get("intitule") or donnees.get("objet") or "(sans intitulé)",
        "objet": donnees.get("objet"),
        "acheteur": ligne.get("organisme") or donnees.get("organisme") or donnees.get("organisme_nom") or donnees.get("entite_achat") or "—",
        "departements": donnees.get("lieux_execution") or [],
        "lieu": lieu_affichable(donnees),
        "date_publication": donnees.get("date_publication"),
        "date_limite": ligne.get("date_limite") or donnees.get("date_limite"),
        "jours_restants": jours_restants(ligne.get("date_limite") or donnees.get("date_limite"), reference),
        "nb_lots": donnees.get("nb_lots"),
        "lots_pertinents": lots_pertinents(donnees, profil),
        "lots_evalues": lots_evalues(profil),
        "decision_profil": decision_profil(profil),           # phrase explicative du moteur (règle v3) — distinct de « decision » (statut manuel)
        "regle": profil.get("regle"),                          # « lots-v3 » si évalué par la qualification par lot
        "qualification_v3": profil.get("qualification_v3"),   # verdict v3 d'un AO retenu AVANT la règle (classement d'origine conservé)
        "raison": raison_detection(profil),
        # affichage seulement (22/09/2026) : terme métier réellement retrouvé vs résultat de recherche plateforme non confirmé
        "signal": signal_metier(profil, bool(ligne.get("profil_correspond")), donnees),
        "mots_trouves": profil.get("mots_trouves") or [],
        "mots_fuzzy": profil.get("mots_fuzzy") or [],
        "sols_seulement": bool(profil.get("sols_seulement")),
        "zone": profil.get("zone"),
        "niveau": niveau, "niveau_libelle": lib_niveau, "niveau_classe": classe_niveau,
        "statut": statut, "statut_libelle": lib_statut, "statut_classe": classe_statut,
        "rectificatif": rectificatif_annonce(donnees),
        "retenu": bool(ligne.get("profil_correspond")),
        "etat": ligne.get("etat"),
        "version": ligne.get("version_courante"),
        "premiere_detection_le": ligne.get("premiere_detection_le"),
        "derniere_observation_le": ligne.get("derniere_observation_le"),
        "url_fiche": ligne.get("url_fiche") or donnees.get("url_fiche"),
        "dce_etat": "non_telecharge",       # réservé : phase DCE ultérieure
        "donnees": donnees,
        "profil": profil,
    }
