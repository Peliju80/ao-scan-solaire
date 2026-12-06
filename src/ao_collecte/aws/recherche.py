"""Recherches TEMPORAIRES AWS (reproduction exacte de ``buildCriteres()`` / ``sendCriteres()`` de la page « Consultations en cours »).

Stratégie validée le 19/09/2026 (audit §10, décision A') — **deux recherches logiques séparées** (mots + CPV dans la même requête = ET) :

- **A — mots métier** : ``objet`` + ``detailsLots`` + ``refAcheteur`` + ``referenceAWS`` = les mots serveur (un mot par notion :
  ``carrelage faience chape sols`` — logique OU côté serveur, accents / casse / pluriels normalisés, sous-chaîne infixe, pas de
  fuzzy ; jamais « sol » : bruit i**sol**ation / **sol**ution) ;
- **B — CPV** : ``must_CPV`` = codes exacts (OU entre codes ; couvre CPV principal et CPV des lots) ;
- communs : ``domaine`` (Travaux), ``localisation_pays`` FR + ``localisation_region`` 84 (= lieux d'exécution, les 12 départements),
  ``minDateExp`` = maintenant et ``maxDatePub`` = maintenant (mode simple de l'interface : consultations en cours seulement).

Union dédoublonnée par ``referenceAWS`` avec la provenance de chaque candidat (``mots`` / ``cpv`` / ``les_deux``).
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from ..mpe.html_utils import normaliser_pour_recherche
from ..profil_metier import ProfilMetier, racine
from .client import ClientAws
from .plateforme import PLATEFORME_AWS, PlateformeAws

log = logging.getLogger(__name__)

_RX_NUMERIQUE = re.compile(r"^\d+$|^\d{8}-\d$")


def mots_serveur(profil: ProfilMetier | None, plateforme: PlateformeAws | None = None) -> list[str]:
    """Mots envoyés au serveur, dérivés du profil interne : forme normalisée (sans accent, minuscules) ; **singulier** pour les
    mots longs (le serveur normalise les pluriels : ``faïences`` → ``faience``, ``chapes`` → ``chape``), **forme du profil**
    conservée pour les mots courts (``sols`` reste ``sols`` : ``sol`` provoquerait des correspondances infixes parasites).
    Profil pilote v2 → ``["carrelage", "faience", "chape", "sols"]``."""
    if profil is None:
        return ["carrelage", "faience", "chape", "sols"]
    out: list[str] = []
    for mot in profil.mots_cles:
        n = normaliser_pour_recherche(mot)
        r = racine(n)
        forme = n if len(r) <= 4 else r
        if forme and forme not in out:
            out.append(forme)
    return out


@dataclass
class CriteresAws:
    mots: list[str] = field(default_factory=list)                 # recherche A (vide = pas de recherche par mots)
    cpv: list[str] = field(default_factory=list)                  # recherche B (vide = pas de recherche CPV)
    region: Optional[str] = PLATEFORME_AWS.region_serveur          # localisation_region (lieux d'exécution)
    departements: list[str] = field(default_factory=list)         # alternative : localisation_departement (jamais avec region : ET)
    domaine: tuple[str, ...] = PLATEFORME_AWS.domaine_serveur
    en_cours_seulement: bool = True                               # minDateExp / maxDatePub = maintenant


def criteres_depuis_profil(profil: ProfilMetier | None, plateforme: PlateformeAws | None = None) -> CriteresAws:
    """Recherche B (``must_CPV``) pilotée par le profil depuis le 22/09/2026 : ``profil.aws_cpv_serveur`` absent (``None``) → liste
    historique de la plateforme (``cpv_serveur``, inchangée pour le profil pilote) ; ``[]`` → pas de recherche CPV serveur ; liste →
    exactement ces codes. Mots, région et domaine inchangés."""
    pf = plateforme or PLATEFORME_AWS
    cpv = list(pf.cpv_serveur) if profil is None or profil.aws_cpv_serveur is None else list(profil.aws_cpv_serveur)
    return CriteresAws(mots=mots_serveur(profil, pf), cpv=cpv, region=pf.region_serveur, domaine=pf.domaine_serveur)


def _maintenant_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _base(cr: CriteresAws, maintenant: str) -> dict:
    c: dict = {}
    if cr.domaine:
        c["domaine"] = list(cr.domaine)
    if cr.region and cr.departements:
        raise ValueError("region et departements sont combinés en ET par le serveur : n'en donner qu'un")
    if cr.region or cr.departements:
        c["localisation_pays"] = ["FR"]
        if cr.region:
            c["localisation_region"] = [cr.region]
        else:
            c["localisation_departement"] = list(cr.departements)
    if cr.en_cours_seulement:
        c["minDateExp"] = [maintenant]
        c["maxDatePub"] = [maintenant]
    return c


def criteres_mots(cr: CriteresAws, maintenant: str | None = None) -> dict:
    """Corps ``criteres`` de la recherche A. Chaque mot va dans objet + detailsLots + refAcheteur + referenceAWS (un mot numérique irait
    dans ``cpv`` : refusé ici, la recherche CPV est séparée)."""
    c = _base(cr, maintenant or _maintenant_iso())
    for mot in cr.mots:
        mot = " ".join(mot.split())
        if not mot:
            continue
        if _RX_NUMERIQUE.match(mot):
            raise ValueError(f"mot numérique {mot!r} : utiliser la recherche CPV séparée")
        for champ in ("objet", "detailsLots", "refAcheteur", "referenceAWS"):
            c.setdefault(champ, []).append(mot)
    return c


def criteres_cpv(cr: CriteresAws, maintenant: str | None = None) -> dict:
    """Corps ``criteres`` de la recherche B (``must_CPV`` exacts, sans aucun mot)."""
    c = _base(cr, maintenant or _maintenant_iso())
    codes = [re.sub(r"\D", "", x)[:8] for x in cr.cpv]
    c["must_CPV"] = [x for x in codes if len(x) == 8]
    return c


def criteres_reference(reference_aws: str) -> dict:
    """Lecture unitaire (vérification d'une consultation connue) : sans dates → renvoyée même close/annulée. Une seule référence
    par requête (plusieurs = 0 résultat, audit)."""
    return {"referenceAWS": [reference_aws]}


def corps(criteres: dict, page: int = 0, tri_date_pub: bool | None = None) -> dict:
    """Corps complet du POST. Garde-fou : mots et ``must_CPV`` ne sont jamais envoyés ensemble (ET côté serveur)."""
    if criteres.get("must_CPV") and (criteres.get("objet") or criteres.get("detailsLots")):
        raise ValueError("mots et must_CPV dans la même requête (ET serveur) : interdit, faire deux recherches")
    b = {"criteres": criteres, "page": page, "isSchoolMode": False}
    if tri_date_pub is None:
        tri_date_pub = not (criteres.get("objet") or criteres.get("referenceAWS"))
    if tri_date_pub:
        b["sortBy"] = {"datePub": True}
    return b


@dataclass
class ResultatRecherche:
    elements_par_recherche: dict[str, list[dict]] = field(default_factory=dict)   # "mots" | "cpv" → éléments bruts
    total_par_recherche: dict[str, Optional[int]] = field(default_factory=dict)
    pages_par_recherche: dict[str, int] = field(default_factory=dict)
    erreurs: list[str] = field(default_factory=list)

    def union(self) -> dict[str, tuple[dict, list[str]]]:
        """referenceAWS → (élément, provenances) ; dédoublonnage dans l'ordre mots puis cpv."""
        out: dict[str, tuple[dict, list[str]]] = {}
        for nom, elems in self.elements_par_recherche.items():
            for e in elems:
                ref = e.get("referenceAWS")
                if not ref:
                    continue
                if ref in out:
                    if nom not in out[ref][1]:
                        out[ref][1].append(nom)
                else:
                    out[ref] = (e, [nom])
        return out


class RechercheAws:
    def __init__(self, client: ClientAws, plateforme: PlateformeAws | None = None):
        self.client = client
        self.pf = plateforme or PLATEFORME_AWS

    def _pages(self, nom: str, criteres: dict, max_pages: Optional[int], res: ResultatRecherche) -> None:
        elems: list[dict] = []
        page, total = 0, None
        while True:
            try:
                j = self.client.rechercher(corps(criteres, page))
            except Exception as exc:
                res.erreurs.append(f"liste {nom} page {page}: {exc.__class__.__name__}: {exc}")
                break
            total = j.get("totalElements")
            elems.extend(j.get("content") or [])
            page += 1
            if j.get("last") or page >= int(j.get("totalPages") or 1) or (max_pages and page >= max_pages) or not j.get("content"):
                break
        res.elements_par_recherche[nom] = elems
        res.total_par_recherche[nom] = total
        res.pages_par_recherche[nom] = page

    def executer(self, cr: CriteresAws, max_pages: Optional[int] = None) -> ResultatRecherche:
        res = ResultatRecherche()
        maintenant = _maintenant_iso()
        if cr.mots:
            self._pages("mots", criteres_mots(cr, maintenant), max_pages, res)
        if cr.cpv:
            self._pages("cpv", criteres_cpv(cr, maintenant), max_pages, res)
        return res

    def unitaire(self, reference_aws: str) -> Optional[dict]:
        """Élément d'une consultation connue (1 requête), ``None`` si inconnue du serveur."""
        j = self.client.rechercher(corps(criteres_reference(reference_aws), 0, tri_date_pub=False))
        for e in j.get("content") or []:
            if e.get("referenceAWS") == reference_aws:
                return e
        return None
