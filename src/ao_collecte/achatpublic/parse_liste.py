"""Parseur de la page de résultats ``rechercheCsl.action`` (bibliothèque standard uniquement).

Structure observée (audit §3.2) : compteur ``<h1 class="sdmListResult__title">118 consultations``, pagination
« Page 1 / 12 », une carte par ``<li id="li_consult_<PCSLID>" class="… sdmCardConsult">`` avec titre + lien
fiche, date limite (3 spans), Organisme, Référence, « Lots : N » ou « Allotissement : Marché unique », Nature des
prestations, Type de procédure, Type de contrat, Lieu d'exécution, pictos. Bandeau de maintenance éventuel.
"""
from __future__ import annotations

import html as H
import re
from dataclasses import dataclass, field
from typing import Optional

from ..mpe.html_utils import texte
from . import dates

_RX_DEBUT_CARTE = re.compile(r'<li id="li_consult_([^"]+)"')
_RX_TITRE = re.compile(r'<a href="([^"]+)"[^>]*class="jqCardLink[^>]*>(.*?)</a>', re.S)
_RX_DATE = re.compile(r'sdmCardConsult__numberTime[^>]*>(.*?)</span>\s*<span[^>]*>(.*?)</span>\s*<span[^>]*>(.*?)</span>', re.S)
_RX_LIEU = re.compile(r'class="jqShave lieuExec"[^>]*>(.*?)</span\s*>', re.S)
_RX_PICTO = re.compile(r'sdmCardConsult__pictoCircle"\s+aria-label="([^"]+)"')
_RX_COMPTEUR = re.compile(r'sdmListResult__title[^>]*>\s*<span[^>]*>\s*([\d\s\xa0]+)</span>\s*<span[^>]*>\s*consultations?', re.S)
_RX_PAGE = re.compile(r"Page\s*(\d+)\s*/\s*(\d+)")
_RX_PCSLID = re.compile(r"^CSL_\d{4}_[A-Za-z0-9_\-]+$")


def champ(fragment: str, label: str) -> Optional[str]:
    """Valeur d'un « <span class=textLatoBold--14>Label :</span> <span>valeur</span> » (carte ou fiche)."""
    m = re.search(r'>\s*' + re.escape(label) + r'\s*(?:&nbsp;)?\s*:\s*(?:&nbsp;)?\s*</span\s*>\s*(?:<span[^>]*>)?(.*?)</span\s*>', fragment, re.S)
    return texte(m.group(1)) or None if m else None


@dataclass
class CarteAchatpublic:
    pcslid: str
    intitule: Optional[str] = None
    url_fiche: Optional[str] = None
    date_limite: Optional[str] = None            # ISO
    date_limite_texte: Optional[str] = None
    organisme: Optional[str] = None
    reference: Optional[str] = None
    nb_lots: Optional[int] = None                # 0 = « Marché unique », None = inconnu
    nature: Optional[str] = None                 # Travaux / Services / Fournitures
    procedure: Optional[str] = None
    type_contrat: Optional[str] = None
    lieu_execution: Optional[str] = None         # libellé brut
    pictos: list[str] = field(default_factory=list)
    echeance_proche: bool = False                # date affichée en rouge (≈ ≤ 7 jours)


@dataclass
class PageAchatpublic:
    nb_resultats: Optional[int] = None
    page_courante: Optional[int] = None
    nb_pages: Optional[int] = None
    cartes: list[CarteAchatpublic] = field(default_factory=list)
    maintenance: Optional[str] = None            # texte du bandeau « Maintenance informatique » s'il est affiché
    aucun_resultat: bool = False


def pcslid_valide(pcslid: str) -> bool:
    return bool(_RX_PCSLID.match(pcslid or ""))


def parser_carte(pcslid: str, fragment: str) -> CarteAchatpublic:
    c = CarteAchatpublic(pcslid=pcslid)
    m = _RX_TITRE.search(fragment)
    if m:
        c.url_fiche, c.intitule = H.unescape(m.group(1)), texte(m.group(2)) or None
    m = _RX_DATE.search(fragment)
    if m:
        jour, mois_annee, heure = (texte(x) for x in m.groups())
        c.date_limite_texte = f"{jour} {mois_annee} {heure}".strip()
        c.date_limite = dates.depuis_carte(jour, mois_annee, heure.replace(" ", ""))
    c.echeance_proche = 'style="color: red"' in fragment
    c.organisme, c.reference = champ(fragment, "Organisme"), champ(fragment, "Référence")
    c.nature, c.procedure = champ(fragment, "Nature des prestations"), champ(fragment, "Type de procédure")
    c.type_contrat = champ(fragment, "Type de contrat")
    lots = champ(fragment, "Lots")
    if lots and lots.isdigit():
        c.nb_lots = int(lots)
    elif "Marché unique" in fragment or "March&eacute; unique" in fragment:
        c.nb_lots = 0
    m = _RX_LIEU.search(fragment)
    c.lieu_execution = texte(m.group(1)) or None if m else None
    c.pictos = sorted({H.unescape(p) for p in _RX_PICTO.findall(fragment)})
    return c


def _fragments_cartes(html: str) -> list[tuple[str, str]]:
    """Découpe la liste principale en fragments (une carte = du ``<li id="li_consult_…"`` au suivant ; la dernière
    s'arrête à la fin de la liste ``</ul> <div class="sdmListResult__introList"``). Les cartes contiennent des
    ``<li>`` imbriqués : on ne peut pas s'arrêter au premier ``</li>``."""
    debuts = [(m.start(), m.group(1)) for m in _RX_DEBUT_CARTE.finditer(html)]
    if not debuts:
        return []
    fin_liste = html.find('<div class="sdmListResult__introList"', debuts[-1][0])
    if fin_liste < 0:
        fin_liste = len(html)
    out = []
    for i, (pos, pcslid) in enumerate(debuts):
        fin = debuts[i + 1][0] if i + 1 < len(debuts) else fin_liste
        out.append((pcslid, html[pos:fin]))
    return out


def parser_liste(html: str) -> PageAchatpublic:
    page = PageAchatpublic()
    m = _RX_COMPTEUR.search(html)
    if m:
        page.nb_resultats = int(re.sub(r"\D", "", m.group(1)))
    m = _RX_PAGE.search(html)
    if m:
        page.page_courante, page.nb_pages = int(m.group(1)), int(m.group(2))
    i = html.find("Maintenance informatique")
    if i >= 0:
        j = html.find('id="forMessageExtraction"', i)
        page.maintenance = texte(html[html.find(">", j) + 1:html.find("</div>", j)])[:300] if j >= 0 else "Maintenance informatique"
    page.cartes = [parser_carte(pc, frag) for pc, frag in _fragments_cartes(html)]
    page.aucun_resultat = page.nb_resultats is None and not page.cartes
    return page
