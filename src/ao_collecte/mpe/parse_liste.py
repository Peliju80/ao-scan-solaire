"""Parseur de la liste de résultats MPE (page ``EntrepriseAdvancedSearch`` : AllCons, recherche…).

Sélecteurs validés pendant l'audit (DOCUMENTATION/audit/ain/ain-audit-technique.md §5) :
chaque consultation est un ``div#row-consultation-<base64(id)>`` contenant les champs cachés
``refCons`` (id) et ``orgCons`` (acronyme acheteur), puis les blocs ``cons_procedure``,
``cons_categorie``, ``date-min`` (publié le), ``objet-line`` (référence | intitulé),
``panelBlocObjet``, ``panelBlocDenomination``, ``infoscons_<id>`` (lots, lieux, pictos) et
``cloture-line`` (date limite).
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Optional

from . import dates
from .html_utils import texte

_DEBUT_LIGNE = re.compile(r'<div id="row-consultation-')
_FIN_LISTE = "BEGIN PAGINATION BOTTOM"


@dataclass
class LigneListe:
    id: int
    org: str
    procedure: Optional[str] = None
    procedure_libelle: Optional[str] = None
    categorie: Optional[str] = None
    publie_le: Optional[str] = None
    reference: Optional[str] = None
    intitule: Optional[str] = None
    objet: Optional[str] = None
    organisme: Optional[str] = None
    nb_lots: int = 0
    lieux_execution: list[str] = field(default_factory=list)
    date_limite: Optional[str] = None
    pictos: list[str] = field(default_factory=list)


@dataclass
class PageListe:
    nb_resultats: Optional[int]
    nb_pages: Optional[int]
    page_courante: Optional[int]
    taille_page: Optional[int]
    lignes: list[LigneListe]


def _date_bloc(fragment: str, avec_heure: bool) -> Optional[str]:
    j = re.search(r'class="day[^"]*"[^>]*>\s*<span>(\d+)</span>', fragment)
    m = re.search(r'class="month">\s*<span>([^<]+)</span>', fragment)
    a = re.search(r'class="year">\s*<span>(\d{4})</span>', fragment)
    if not (j and m and a):
        return None
    heure = None
    if avec_heure:
        h = re.search(r'title="Dur[ée]e"[^>]*>(\d{1,2}:\d{2})<', fragment)
        heure = h.group(1) if h else None
    return dates.depuis_liste(j.group(1), m.group(1), a.group(1), heure)


def _infobulle(balise: str) -> Optional[str]:
    """Texte d'une infobulle Bootstrap : ``data-original-title`` (DOM après JS) sinon ``title`` (HTML brut)."""
    for attr in ("data-original-title", "title"):
        m = re.search(attr + r'="([^"]*)"', balise)
        if m and m.group(1).strip():
            return html.unescape(m.group(1)).strip()
    return None


def _codes_departements(libelles: list[str]) -> list[str]:
    """``["(01) Ain", "(38) Isère ; (69) Rhône"]`` → ``["01", "38", "69"]``.
    « FRANCE » seul, sans code (observé sur PLACE) → ``["FR"]``, comme dans le RSS (écart n° 5)."""
    codes: list[str] = []
    for lib in libelles:
        for c in re.findall(r"\((\d{2,3}[AB]?)\)", lib):
            if c not in codes:
                codes.append(c)
    if not codes and any(re.search(r"\bFRANCE\b", lib) for lib in libelles):
        codes.append("FR")
    return codes


def parser_ligne(segment: str) -> Optional[LigneListe]:
    ref = re.search(r'refCons" value="(\d+)"', segment)
    org = re.search(r'orgCons" value="([^"]+)"', segment)
    if not (ref and org):
        return None
    ligne = LigneListe(id=int(ref.group(1)), org=org.group(1))

    proc = re.search(r'cons_procedure">\s*(<abbr[^>]*>)\s*<span>([^<]*)</span>', segment)
    if proc:
        ligne.procedure_libelle, ligne.procedure = _infobulle(proc.group(1)), proc.group(2).strip()
    cat = re.search(r'cons_categorie">\s*<span>([^<]*)</span>', segment)
    if cat:
        ligne.categorie = cat.group(1).strip()

    pos_intitule = segment.find("cons_intitule")
    ligne.publie_le = _date_bloc(segment[:pos_intitule] if pos_intitule > 0 else segment, avec_heure=False)

    refint = re.search(r'<div class="small pull-left">\s*(.*?)</div>.*?(<span data-toggle="tooltip"[^>]*>)', segment, re.S)
    if refint:
        ligne.reference = texte(refint.group(1)) or None
        ligne.intitule = _infobulle(refint.group(2))
    objet = re.search(r'panelBlocObjet".*?(<div data-toggle="tooltip"[^>]*>)', segment, re.S)
    if objet:
        ligne.objet = _infobulle(objet.group(1))
    orga = re.search(r'panelBlocDenomination".*?(<div data-toggle="tooltip"[^>]*>)', segment, re.S)
    if orga:
        ligne.organisme = _infobulle(orga.group(1))

    lots = re.search(r"(\d+)&nbsp;lots?", segment)
    ligne.nb_lots = int(lots.group(1)) if lots else 0
    ligne.lieux_execution = _codes_departements([html.unescape(x) for x in re.findall(r'data-content="([^"]*)"', segment)])

    pos_cloture = segment.find("cloture-line")
    if pos_cloture > 0:
        ligne.date_limite = _date_bloc(segment[pos_cloture:], avec_heure=True)

    ligne.pictos = sorted({
        html.unescape(t) for t in re.findall(r'(?:data-original-title|title)="([^"]+)"', segment)
        if any(k in t for k in ("DUME", "environnementale", "sociale", "JOUE", "BOAMP", "Réponse", "Signature"))
    })
    return ligne


def parser_liste(page_html: str) -> PageListe:
    nb = re.search(r"Nombre de r[ée]sultats\s*:\s*(\d+)", texte(page_html[:page_html.find("row-consultation-")] if "row-consultation-" in page_html else page_html))
    nb_pages = re.search(r'nombrePageTop">\s*(\d+)', page_html)
    page_cour = re.search(r'numPageTop"[^>]*value="(\d+)"', page_html)
    taille = re.search(r'listePageSizeTop"[^>]*>.*?<option selected="selected" value="(\d+)"', page_html, re.S)

    debuts = [m.start() for m in _DEBUT_LIGNE.finditer(page_html)]
    lignes: list[LigneListe] = []
    for i, s in enumerate(debuts):
        e = debuts[i + 1] if i + 1 < len(debuts) else page_html.find(_FIN_LISTE, s)
        ligne = parser_ligne(page_html[s:e if e > 0 else None])
        if ligne:
            lignes.append(ligne)
    return PageListe(
        nb_resultats=int(nb.group(1)) if nb else None,
        nb_pages=int(nb_pages.group(1)) if nb_pages else None,
        page_courante=int(page_cour.group(1)) if page_cour else None,
        taille_page=int(taille.group(1)) if taille else None,
        lignes=lignes,
    )
