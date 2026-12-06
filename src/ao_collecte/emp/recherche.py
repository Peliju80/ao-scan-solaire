"""Recherche publique temporaire (``POST /notices/search/update``) : catégorie + départements + **un mot par recherche**.

Pourquoi un mot à la fois (audit §3.2, §27) : le moteur n'indexe ni les pluriels de façon régulière (``sol`` 34 ≠ ``sols`` 89,
``chape`` 17 ≠ ``chapes`` 14) ni les fautes, et la carte de résultat ne dit pas quel mot a fait remonter l'avis. Une
recherche par forme permet d'attribuer à chaque candidat son ou ses **mots responsables** (priorité d'enrichissement,
mesure du bruit « sol »). Les pages de résultats ne consomment pas le quota des pages d'avis (audit §24.3).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

from ..mpe.html_utils import normaliser_pour_recherche
from ..profil_metier import ProfilMetier, racine
from .client import ClientEmp
from .parse_liste import CarteEmp, nb_resultats_depuis_page, parser_cartes

log = logging.getLogger(__name__)

FAMILLES_SOL = {"sol", "sols"}


@dataclass
class CriteresEmp:
    categorie: Optional[str] = "travaux"          # valeur du champ « category » : travaux | service | fourniture | tous
    departements: list[str] = field(default_factory=list)
    mots: list[str] = field(default_factory=list)  # une recherche serveur par mot (formes exactes envoyées)


@dataclass
class ResultatRecherche:
    cartes_par_mot: dict[str, list[CarteEmp]] = field(default_factory=dict)
    nb_par_mot: dict[str, int] = field(default_factory=dict)
    pages_par_mot: dict[str, int] = field(default_factory=dict)
    nb_perimetre: Optional[int] = None            # nombre d'avis de la catégorie × départements (sans mot)
    erreurs: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return not self.erreurs


def categorie_serveur(categorie: str | None) -> str:
    if not categorie:
        return "tous"
    c = normaliser_pour_recherche(categorie)
    return {"travaux": "travaux", "services": "service", "service": "service", "fournitures": "fourniture", "fourniture": "fourniture"}.get(c, "tous")


def mots_serveur(profil: ProfilMetier) -> list[str]:
    """Formes envoyées au serveur pour chaque mot du profil interne : racine sans accent et pluriel (« carrelage »,
    « carrelages », « faience », « faiences », « chape », « chapes », « sol », « sols »). Le profil interne reste la
    référence ; le profil de veille du compte EMP n'est jamais copié."""
    out: list[str] = []
    for mot in profil.mots_cles:
        r = racine(normaliser_pour_recherche(mot))
        for forme in (r, r + "s"):
            if forme not in out:
                out.append(forme)
    return out


def famille(mot: str) -> str:
    """Famille d'un mot serveur : « sol » pour sol/sols, sinon la racine (« carrelage », « faience », « chape »)."""
    r = racine(normaliser_pour_recherche(mot))
    return "sol" if r in FAMILLES_SOL or mot in FAMILLES_SOL else r


def criteres_depuis_profil(profil: ProfilMetier | None) -> CriteresEmp:
    if profil is None:
        return CriteresEmp(categorie=None, departements=[], mots=[])
    return CriteresEmp(categorie=categorie_serveur(profil.categorie), departements=list(profil.departements), mots=mots_serveur(profil))


class RechercheEmp:
    def __init__(self, client: ClientEmp):
        self.client = client

    def executer(self, criteres: CriteresEmp, max_pages: Optional[int] = None) -> ResultatRecherche:
        res = ResultatRecherche()
        try:
            html = self.client.page_region()
            if not self.client.csrf:
                raise RuntimeError("jeton CSRF introuvable sur la page région")
            self.client.recherche("category", criteres.categorie or "tous")
            j = self.client.recherche("where", list(criteres.departements))
            res.nb_perimetre = j.get("nbResult", nb_resultats_depuis_page(html))
        except Exception as exc:
            log.exception("initialisation de la recherche impossible")
            res.erreurs.append(f"liste init: {exc}")
            return res
        for mot in criteres.mots:
            try:
                res.cartes_par_mot[mot], res.nb_par_mot[mot], res.pages_par_mot[mot] = self._pages(mot, max_pages)
            except Exception as exc:
                log.exception("recherche « %s » en échec", mot)
                res.erreurs.append(f"liste {mot}: {exc}")
        return res

    def _pages(self, mot: str, max_pages: Optional[int]) -> tuple[list[CarteEmp], int, int]:
        j = self.client.recherche("what", [mot])
        nb = int(j.get("nbResult") or 0)
        if (j.get("search", {}).get("paginate", {}) or {}).get("page", 1) != 1:
            j = self.client.recherche("page", 1)
        cartes: list[CarteEmp] = []
        vus: set[str] = set()
        page = 1
        while True:
            for k in parser_cartes(j.get("view", "")):
                if k.id not in vus:
                    vus.add(k.id)
                    cartes.append(k)
            if len(cartes) >= nb or not parser_cartes(j.get("view", "")) or (max_pages and page >= max_pages) or page >= 200:
                break
            page += 1
            j = self.client.recherche("page", page)
        if len(cartes) < nb and not max_pages:
            raise RuntimeError(f"liste incomplète pour « {mot} » : {len(cartes)} cartes lues sur {nb} annoncées")
        return cartes, nb, page
