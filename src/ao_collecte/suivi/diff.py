"""Comparaison de deux instantanés normalisés d'une consultation → liste de changements champ par champ.

Règle de prudence : un champ **absent** d'un des deux instantanés (None, liste vide, chaîne vide) n'est pas
considéré comme un changement — sauf si les deux instantanés le déclarent dans ``champs_certains`` (valeur lue à chaque
scan, une liste vide y signifie « rien », ex. e-marchespublics « avis » = lien Rectificatif de la carte) — l'absence traduit le plus souvent une source non consultée lors de ce scan
(fiche ou popup lots non récupérées) et non une modification côté plateforme. Les champs issus de la fiche
(tailles, nb questions) ne sont comparés que si la fiche a été lue dans **les deux** scans.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

# (champ, source requise dans les deux instantanés ou None)
CHAMPS_SUIVIS: list[tuple[str, Optional[str]]] = [
    ("date_limite", None),
    ("date_publication", None),
    ("reference", None),
    ("intitule", None),
    ("objet", None),
    ("procedure", None),
    ("procedure_libelle", None),
    ("categorie", None),
    ("organisme", None),
    ("lieux_execution", None),
    ("nb_lots", None),
    ("lots", None),
    ("cpv", None),
    ("lots_cpv", None),                 # CPV par lot (dérivé de ``lots``) — « 10:45431000 »
    ("taille_rc", "fiche"),
    ("taille_dce", "fiche"),
    ("taille_complement", "fiche"),
    ("nb_questions", "fiche"),
    ("date_derniere_reponse", "fiche"),   # nouvelle réponse publique (Achatpublic)
    ("dce", "fiche"),                     # archives DCE : nom / taille / date (métadonnées, jamais téléchargées)
    ("avis", None),                       # avis de publicité : nouvel avis = rectificatif / attribution (Achatpublic : fiche ;
                                          # e-marchespublics : lien « Rectificatif » de la carte) — listes vides ignorées (règle de prudence)
]


@dataclass
class Changement:
    champ: str
    avant: Any
    apres: Any
    detail: dict = field(default_factory=dict)

    def resume(self) -> str:
        if self.champ in ("dce", "avis", "lots_cpv"):
            a, r = self.detail.get("ajoutes", []), self.detail.get("retires", [])
            fmt = lambda x: " ".join(str(y) for y in x if y) if isinstance(x, (list, tuple)) else str(x)
            parts = []
            if a:
                parts.append(f"{self.champ} ajouté(s) : " + " | ".join(fmt(x) for x in a))
            if r:
                parts.append(f"{self.champ} retiré(s) : " + " | ".join(fmt(x) for x in r))
            return "; ".join(parts) or f"{self.champ} modifié(s)"
        if self.champ == "lots":
            a, r = self.detail.get("ajoutes", []), self.detail.get("retires", [])
            parts = []
            if a:
                parts.append("lots ajoutés : " + " | ".join(a))
            if r:
                parts.append("lots retirés : " + " | ".join(r))
            return "; ".join(parts) or "lots réordonnés"
        return f"{self.champ} : {self.avant!r} → {self.apres!r}"


def _vide(v: Any) -> bool:
    return v is None or v == "" or v == [] or v == {}


def _valeur(d: dict, champ: str) -> Any:
    """Valeur brute d'un champ suivi ; ``lots_cpv`` est dérivé de ``lots`` (« <numéro>:<code> »)."""
    if champ == "lots_cpv":
        return sorted({f"{l.get('numero')}:{code}" for l in (d.get("lots") or []) for code in (l.get("cpv") or [])})
    return d.get(champ)


def _norm(champ: str, v: Any) -> Any:
    if champ == "lots":
        return [(" ".join(l.get("intitule", "").split())) for l in (v or [])]
    if champ in ("cpv", "lieux_execution", "lots_cpv"):
        return sorted(set(v or []))
    if champ == "dce":
        return sorted((x.get("nom") or "", x.get("taille") or "", x.get("date") or "") for x in (v or []))
    if champ == "avis":
        return sorted((x.get("numero") or "", x.get("date") or "", x.get("type") or "") for x in (v or []))
    if isinstance(v, str):
        return " ".join(v.split())
    return v


def comparer(avant: dict, apres: dict) -> list[Changement]:
    """``avant`` / ``apres`` : dictionnaires ``Consultation.to_dict()``."""
    changements: list[Changement] = []
    src_avant, src_apres = set(avant.get("sources") or []), set(apres.get("sources") or [])
    # champs déclarés « certains » par les deux instantanés : une valeur vide y est une information (ex. « pas de rectificatif »)
    certains = set(avant.get("champs_certains") or []) & set(apres.get("champs_certains") or [])
    for champ, source in CHAMPS_SUIVIS:
        if source and not (source in src_avant and source in src_apres):
            continue
        va, vb = _norm(champ, _valeur(avant, champ)), _norm(champ, _valeur(apres, champ))
        if (_vide(va) or _vide(vb)) and not (champ in certains and not (_vide(va) and _vide(vb))):
            continue
        if va == vb:
            continue
        detail = {}
        if champ == "lots":
            detail = {"ajoutes": [l for l in vb if l not in va], "retires": [l for l in va if l not in vb]}
            if not detail["ajoutes"] and not detail["retires"] and sorted(va) == sorted(vb):
                continue  # même ensemble, ordre différent : non significatif
        elif champ in ("cpv", "lieux_execution", "lots_cpv", "dce", "avis"):
            detail = {"ajoutes": [x for x in vb if x not in va], "retires": [x for x in va if x not in vb]}
        changements.append(Changement(champ=champ, avant=va, apres=vb, detail=detail))
    return changements


def fusionner_meilleur_etat(avant: dict | None, apres: dict) -> dict:
    """Instantané « meilleur état connu » : les champs absents de ``apres`` (source non consultée lors de ce
    scan) conservent leur dernière valeur connue ; ``sources`` cumule les sources déjà vues. Le résultat du
    profil, le statut et les horodatages sont toujours ceux du dernier scan."""
    if not avant:
        return dict(apres)
    fusion = dict(apres)
    for k, v in avant.items():
        if k in ("profil", "statut", "collecte_le", "empreinte", "empreinte_fiche", "sources"):
            continue
        if _vide(fusion.get(k)) and not _vide(v):
            fusion[k] = v
    fusion["sources"] = list(dict.fromkeys(list(avant.get("sources") or []) + list(apres.get("sources") or [])))
    return fusion
