"""Parseur de la popup « Descriptif des lots » (``PopUpDetailLots``).

Chaque lot = un ``panel-heading`` (« Lot N : » + intitulé) suivi d'un bloc ``collapse_N`` avec
Catégorie, Description et les codes CPV affichés (``<span style="display: block"> 45112500 …``).
"""
from __future__ import annotations

import re

from .html_utils import texte
from .modele import Lot

_ENTETE = re.compile(
    r'<div class="panel-heading[^"]*"[^>]*href="#collapse_(\d+)"[^>]*>(.*?)</div>', re.S)


def parser_lots(page_html: str) -> list[Lot]:
    lots: list[Lot] = []
    entetes = list(_ENTETE.finditer(page_html))
    for i, m in enumerate(entetes):
        num_panel, entete = m.group(1), texte(m.group(2))
        fin = entetes[i + 1].start() if i + 1 < len(entetes) else len(page_html)
        corps = page_html[m.end():fin]
        # « Lot 3 : INTITULÉ » (le numéro affiché peut différer du numéro de panneau)
        mm = re.match(r"Lot\s*(\d+)\s*:\s*(.*)$", entete)
        numero = int(mm.group(1)) if mm else (int(num_panel) if num_panel.isdigit() else None)
        intitule = (mm.group(2) if mm else entete).strip()
        t = texte(corps)
        cat = re.search(r"Catégorie\s*:\s*(Travaux|Fournitures|Services)", t)
        desc = re.search(r"Description\s*:\s*(.*?)\s*(?:CPV\s*:|Caution provisoire|Qualifications|$)", t)
        # CPV affichés hors commentaires HTML (le bloc commenté contient aussi les codes en JS).
        # Un span peut contenir plusieurs codes concaténés par « ; » (« 45410000;45432111;45442100 », observé sur
        # PLACE et dans la fixture Ain 509921 — écart n° 3 de l'audit PLACE) : on lit tous les codes de chaque span.
        visible = re.sub(r"<!--.*?-->", " ", corps, flags=re.S)
        cpv: list[str] = []
        for span in re.findall(r'<span style="display: block">(.*?)</span>', visible, flags=re.S):
            cpv += re.findall(r"\b(\d{8})\b", span)
        cpv = list(dict.fromkeys(cpv))
        lots.append(Lot(numero=numero, intitule=intitule, description=(desc.group(1).strip() or None) if desc else None,
                        categorie=cat.group(1) if cat else None, cpv=cpv))
    return lots
