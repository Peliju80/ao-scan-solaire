"""Parseur des flux RSS publics MPE (``rssOnline.xml``, ``rssTr.xml``…).

Chaque ``<item>`` porte des ``<category domain="…">`` : Avis (AAPC = consultation en cours,
AA = attribution), Titre, Objet, Procedure, DateLimite, DateOuverture, Category, Organisme,
Organisme_nom, Organisme_siren, Organisme_code_postal, EntiteAchat, LieuxExecution, ClosureDate,
cpv (liste séparée par des virgules) et Lot (une balise par lot). ``guid`` = ``<id>_<référence>``.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Optional

from . import dates


@dataclass
class ItemRss:
    id: int
    org: str
    type_avis: Optional[str]
    titre: Optional[str]
    objet: Optional[str]
    procedure: Optional[str]
    categorie: Optional[str]
    date_publication: Optional[str]
    date_limite: Optional[str]
    organisme_nom: Optional[str]
    organisme_siren: Optional[str]
    organisme_code_postal: Optional[str]
    entite_achat: Optional[str]
    lieux_execution: list[str] = field(default_factory=list)
    cpv: list[str] = field(default_factory=list)
    lots: list[str] = field(default_factory=list)
    reference: Optional[str] = None
    lien: Optional[str] = None


@dataclass
class FluxRss:
    genere_le: Optional[str]
    items: list[ItemRss]


def parser_rss(contenu: bytes | str) -> FluxRss:
    racine = ET.fromstring(contenu if isinstance(contenu, bytes) else contenu.encode("utf-8"))
    canal = racine.find("channel")
    genere = canal.findtext("lastBuildDate") if canal is not None else None
    items: list[ItemRss] = []
    for it in racine.iter("item"):
        lien = (it.findtext("link") or "").strip()
        m_id = re.search(r"[?&]id=(\d+)", lien)
        m_org = re.search(r"orgAcronyme=([A-Za-z0-9_]+)", lien)
        if not m_id:
            continue
        cats: dict[str, list[str]] = {}
        for c in it.findall("category"):
            cats.setdefault(c.get("domain", ""), []).append((c.text or "").strip())
        un = lambda k: (cats.get(k) or [None])[0]
        cpv: list[str] = []
        for v in cats.get("cpv", []):
            cpv += [x.strip() for x in v.split(",") if x.strip()]
        guid = (it.findtext("guid") or "").strip()
        reference = guid.split("_", 1)[1] if "_" in guid else None
        items.append(ItemRss(
            id=int(m_id.group(1)),
            org=m_org.group(1) if m_org else un("Organisme") or "",
            type_avis=un("Avis"),
            titre=un("Titre") or (it.findtext("title") or "").strip() or None,
            objet=un("Objet") or (it.findtext("description") or "").strip() or None,
            procedure=un("Procedure"),
            categorie=un("Category"),
            date_publication=dates.depuis_rfc822(un("DateOuverture") or it.findtext("pubDate")),
            date_limite=dates.depuis_rfc822(un("DateLimite") or un("ClosureDate")),
            organisme_nom=un("Organisme_nom"),
            organisme_siren=un("Organisme_siren"),
            organisme_code_postal=un("Organisme_code_postal"),
            entite_achat=un("EntiteAchat"),
            lieux_execution=[x for x in (un("LieuxExecution") or "").replace(";", ",").split(",") if x.strip()],
            cpv=cpv,
            lots=[l for l in cats.get("Lot", []) if l],
            reference=reference,
            lien=lien or None,
        ))
    return FluxRss(genere_le=dates.depuis_rfc822(genere), items=items)
