"""Parseur de la fiche d'une consultation (``/entreprise/consultation/<id>?orgAcronyme=<org>``).

Travaille sur le texte de la zone principale : libellés « Date et heure limite de remise des plis »,
« Référence », « Intitulé », « Objet », « Organisme », « Entité publique », « Service », « Procédure »,
« Catégorie principale », « Allotissement », « Lieu d'exécution », « Code CPV », tailles des pièces
(« Règlement de consultation - 600,26 Ko », « Dossier de consultation - 40,96 Mo »,
« En savoir plus sur la consultation - 187,04 Ko ») et « Liste des questions posées ».
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from . import dates
from .html_utils import texte


@dataclass
class Fiche:
    date_limite: Optional[str] = None
    reference: Optional[str] = None
    intitule: Optional[str] = None
    objet: Optional[str] = None
    organisme: Optional[str] = None
    entite_publique: Optional[str] = None
    service: Optional[str] = None            # « Service : … » (Ain)
    entite_achat: Optional[str] = None       # « Entité d'Achat : … » (PLACE) — acheteur réel
    type_annonce: Optional[str] = None
    procedure_libelle: Optional[str] = None
    categorie: Optional[str] = None
    nb_lots: Optional[int] = None
    lieux_execution: list[str] = field(default_factory=list)
    cpv: list[str] = field(default_factory=list)
    taille_rc: Optional[str] = None
    taille_dce: Optional[str] = None
    taille_complement: Optional[str] = None
    nb_questions: Optional[int] = None


_LIBELLES = [
    ("reference", r"Référence\s*:\s*(.*?)\s*Intitulé\s*:"),
    ("intitule", r"Intitulé\s*:\s*(.*?)\s*Objet\s*:"),
    ("objet", r"Objet\s*:\s*(.*?)\s*Organisme\s*:"),
    ("organisme", r"Organisme\s*:\s*(.*?)\s*Entité publique\s*:"),
    # Après « Entité publique », l'Ain affiche « Service : … » et PLACE « Entité d'Achat : … » (écart n° 2).
    ("entite_publique", r"Entité publique\s*:\s*(.*?)\s*(?:Service|Entité d'Achat)\s*:"),
    ("service", r"Service\s*:\s*(.*?)\s*Type d'annonce\s*:"),
    ("entite_achat", r"Entité d'Achat\s*:\s*(.*?)\s*Type d'annonce\s*:"),
    ("type_annonce", r"Type d'annonce\s*:\s*(.*?)\s*Procédure\s*:"),
    ("procedure_libelle", r"Procédure\s*:\s*(.*?)\s*Catégorie principale\s*:"),
    ("categorie", r"Catégorie principale\s*:\s*(.*?)\s*Allotissement\s*:"),
]


def parser_fiche(page_html: str) -> Fiche:
    debut = page_html.find('id="middle"')
    t = texte(page_html[debut if debut > 0 else 0:])
    f = Fiche()
    m = re.search(r"Date et heure limite de remise des plis\s*:\s*(\d{2}/\d{2}/\d{4}(?:\s+\d{1,2}:\d{2})?)", t)
    f.date_limite = dates.depuis_fiche(m.group(1)) if m else None
    for champ, motif in _LIBELLES:
        m = re.search(motif, t)
        if m:
            setattr(f, champ, m.group(1).strip() or None)
    m = re.search(r"Allotissement\s*:\s*(\d+)\s*Lots?", t)
    f.nb_lots = int(m.group(1)) if m else (0 if re.search(r"Allotissement\s*:\s*Marché unique", t) else None)
    m = re.search(r"Lieu d'exécution\s*:\s*(.*?)\s*Code CPV\s*:", t)
    if m:
        f.lieux_execution = list(dict.fromkeys(re.findall(r"\((\d{2,3}[AB]?)\)", m.group(1))))
        if not f.lieux_execution and re.search(r"\bFRANCE\b", m.group(1)):
            f.lieux_execution = ["FR"]   # « FRANCE » sans code = France entière, comme « FR » dans le RSS (écart n° 5)
    m = re.search(r"Code CPV\s*:\s*(.*?)\s*(?:Temps restant|Lieu d'exécution|Domaines)", t)
    if m:
        f.cpv = re.findall(r"\b(\d{8})\b", m.group(1))
    for champ, lib in (("taille_rc", "Règlement de consultation"), ("taille_dce", "Dossier de consultation"),
                       ("taille_complement", "En savoir plus sur la consultation")):
        m = re.search(lib + r"\s*-\s*([\d.,]+\s*[KMG]o)", t)
        if m:
            setattr(f, champ, m.group(1).replace(" ", ""))
    m = re.search(r"Liste des questions posées(.*?)(?:Vous devez être connecté|Étape 1|Contenus transmis|$)", t)
    if m:
        bloc = m.group(1)
        if "Aucun résultat trouvé" in bloc:
            f.nb_questions = 0
        else:
            # Structure avec questions non observée pendant l'audit : compteur À CONFIRMER.
            n = len(re.findall(r"\d{2}/\d{2}/\d{4}", bloc))
            f.nb_questions = n if n else None
    return f
