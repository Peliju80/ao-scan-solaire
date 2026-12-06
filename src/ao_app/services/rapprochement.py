"""Rapprochements entre consultations — **jamais de fusion**, information seulement.

1. Doublons probables (autre plateforme) : même référence normalisée (≥ 5 caractères) **ou** même intitulé normalisé
   (≥ 15 caractères) + même date limite (jour). Index construit une fois par affichage (tableau) puis réutilisé ligne par
   ligne ; la fiche utilise la même fonction.
2. Liens rectificatif → AO d'origine : uniquement par correspondance **exacte et déterministe** ``avis.numero`` (porté par
   l'origine) = ``id_plateforme`` (du rectificatif collecté comme consultation distincte), sur la même plateforme.
   Aucune association sur ressemblance de titre. Table additive ``liens_rectificatifs``.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from typing import Optional

from .normalisation import libelle_plateforme, maintenant_iso

COLONNES_INDEX = "cle, plateforme, reference, intitule, date_limite"


def _normaliser(v: Optional[str]) -> str:
    return re.sub(r"[^a-z0-9]+", "", (v or "").lower())


class IndexDoublons:
    """Index mémoire des consultations (toutes plateformes) pour trouver les doublons probables en O(1) par ligne."""

    def __init__(self, lignes: list[dict]):
        self.par_reference: dict[str, list[dict]] = defaultdict(list)
        self.par_titre_date: dict[tuple[str, str], list[dict]] = defaultdict(list)
        for l in lignes:
            ref = _normaliser(l.get("reference"))
            if len(ref) >= 5:
                self.par_reference[ref].append(l)
            titre = _normaliser(l.get("intitule"))
            if len(titre) >= 15:
                self.par_titre_date[(titre, (l.get("date_limite") or "")[:10])].append(l)

    @classmethod
    def depuis_base(cls, cnx) -> "IndexDoublons":
        return cls([dict(r) for r in cnx.execute(f"SELECT {COLONNES_INDEX} FROM consultations")])

    def doublons(self, ligne: dict) -> list[dict]:
        """``ligne`` : dict avec cle, plateforme, reference, intitule, date_limite. Résultat trié, sans la ligne elle-même."""
        trouves: dict[str, dict] = {}
        ref = _normaliser(ligne.get("reference"))
        if len(ref) >= 5:
            for l in self.par_reference.get(ref, []):
                if l["plateforme"] != ligne["plateforme"]:
                    trouves.setdefault(l["cle"], {**_public(l), "motif": "même référence"})
        titre = _normaliser(ligne.get("intitule"))
        if len(titre) >= 15:
            for l in self.par_titre_date.get((titre, (ligne.get("date_limite") or "")[:10]), []):
                if l["plateforme"] != ligne["plateforme"]:
                    trouves.setdefault(l["cle"], {**_public(l), "motif": "même intitulé et même date limite"})
        return sorted(trouves.values(), key=lambda x: (x["plateforme_libelle"], x["cle"]))

    @staticmethod
    def plateformes(doublons: list[dict]) -> list[str]:
        """Noms de plateformes distincts, dans l'ordre alphabétique (colonne « Doublon possible »)."""
        return sorted({d["plateforme_libelle"] for d in doublons})


def _public(l: dict) -> dict:
    return {"cle": l["cle"], "plateforme": l["plateforme"], "plateforme_libelle": libelle_plateforme(l["plateforme"]), "intitule": l.get("intitule")}


# ---- rectificatifs ------------------------------------------------------------------------------------------------
def numeros_rectificatifs(donnees: dict) -> list[str]:
    """Numéros d'avis rectificatifs portés par une consultation (identifiants donnés par la plateforme)."""
    out = []
    for a in (donnees or {}).get("avis") or []:
        if (a.get("rectificatif") or str(a.get("type") or "").lower().startswith("rectificatif")) and a.get("numero"):
            out.append(str(a["numero"]))
    return out


def lier_rectificatifs(cnx, plateforme: Optional[str] = None) -> int:
    """Crée les liens rectificatif → origine manquants (INSERT OR IGNORE). Correspondance exacte seulement :
    ``avis.numero`` de l'origine == ``id_plateforme`` d'une consultation de la même plateforme. Renvoie le nombre créé."""
    sql, params = "SELECT cle, plateforme, donnees_json FROM consultations WHERE donnees_json LIKE '%rectificatif%'", []
    if plateforme:
        sql += " AND plateforme=?"; params.append(plateforme)
    n = 0
    quand = maintenant_iso()
    for o in cnx.execute(sql, params).fetchall():
        try:
            donnees = json.loads(o["donnees_json"])
        except (TypeError, ValueError):
            continue
        for numero in numeros_rectificatifs(donnees):
            cible = cnx.execute("SELECT cle FROM consultations WHERE plateforme=? AND id_plateforme=? AND cle != ?",
                                (o["plateforme"], numero, o["cle"])).fetchone()
            if not cible:
                continue
            cur = cnx.execute("INSERT OR IGNORE INTO liens_rectificatifs(cle_rectificatif, cle_origine, plateforme, numero_avis, source, cree_le) "
                              "VALUES (?,?,?,?,?,?)", (cible["cle"], o["cle"], o["plateforme"], numero, "avis_numero", quand))
            n += cur.rowcount
    if n:
        cnx.commit()
    return n


def origine_de(cnx, cle: str) -> Optional[dict]:
    """L'AO d'origine d'un rectificatif collecté comme consultation distincte (None si aucun lien fiable)."""
    r = cnx.execute("SELECT l.numero_avis, l.source, c.cle, c.plateforme, c.intitule, c.date_limite FROM liens_rectificatifs l "
                    "JOIN consultations c ON c.cle = l.cle_origine WHERE l.cle_rectificatif=? ORDER BY l.cree_le LIMIT 1", (cle,)).fetchone()
    return {**_public(dict(r)), "numero_avis": r["numero_avis"], "source": r["source"], "date_limite": r["date_limite"]} if r else None


def rectificatifs_de(cnx, cle: str) -> list[dict]:
    """Rectificatifs collectés comme consultations distinctes et liés à cette origine."""
    return [{**_public(dict(r)), "numero_avis": r["numero_avis"]} for r in cnx.execute(
        "SELECT l.numero_avis, c.cle, c.plateforme, c.intitule FROM liens_rectificatifs l JOIN consultations c ON c.cle = l.cle_rectificatif "
        "WHERE l.cle_origine=? ORDER BY l.cree_le", (cle,))]
