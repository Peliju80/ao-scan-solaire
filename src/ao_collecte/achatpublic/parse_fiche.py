"""Parseur de la fiche ``ficheCsl.action?PCSLID=…`` (bibliothèque standard uniquement).

Lu (audit §5) : entête (intitulé, date limite, organisme, référence, lots / marché unique, nature, procédure, type de
contrat, lieu), bloc description (description, « Code CPV recherché », date d'ouverture de la salle, date limite de
remise des plis, date limite des questions, temps restant), onglet **Lots** (n° + intitulé), onglet **Avis**
(n°, format, taille, date, type, identifiant ``docs`` de l'avis), onglet **Pièces** (archives DCE : nom, taille,
date, identifiant — métadonnées seulement, aucun téléchargement ; présence du RC), onglet **Questions/réponses**
(compteur = premier « dotNumber » du bandeau d'onglets, le second est une constante du gabarit ; date de la dernière question/réponse ; les textes ne sont pas conservés). État : fiche inexistante (page
« Inscription ») ou clôturée (plus de « Temps restant », plus de bouton « Répondre », plus de DCE).
"""
from __future__ import annotations

import html as H
import re
from dataclasses import dataclass, field
from typing import Optional

from ..mpe.html_utils import texte
from ..mpe.modele import Lot
from . import dates
from .parse_liste import champ

_RX_TITRE_PAGE = re.compile(r"<title>(.*?)</title>", re.S)
_RX_H1 = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S)
_RX_DATE = re.compile(r'sdmCardConsult__numberTime[^>]*>(.*?)</span>\s*<span[^>]*>(.*?)</span>\s*<span[^>]*>(.*?)</span>', re.S)
_RX_LIEU = re.compile(r'class="jqShave lieuExec"[^>]*>(.*?)</span\s*>', re.S)
_RX_TEMPS = re.compile(r"Temps restant.*?numberTime[^>]*>(.*?)</span>\s*<span[^>]*>\s*(jour|heure|minute)", re.S)
_RX_LIGNE = re.compile(r'<tr class="sdmBasicTable__line">(.*?)</tr>', re.S)
_RX_CELLULE = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_RX_AVIS_URL = re.compile(r"window\.open\('([^']+affichageAvis[^']+)'")
_RX_AVIS_REF = re.compile(r"^\s*(\S+)\s*-\s*(\w+)\s*-\s*(.+?)\s*$")
_RX_DCE = re.compile(r"submitFormeDownload\('(\d+)'\).*?<label[^>]*>(.*?)<br\s*/?>\s*<span[^>]*>(.*?)</span>", re.S)
_RX_NB_QUESTIONS = re.compile(r'Questions/réponses</span>&nbsp;\s*<span class="sdmTabs__dotNumber">\s*(\d*)\s*</span>')
_RX_DATE_REPONSE = re.compile(r"(\d{1,2}\s+[a-zéû]+\s+\d{4}\s+\d{1,2}:\d{2})\s*\(heure de Paris\)", re.I)
_RX_LOT_PREFIXE = re.compile(r"^\s*lot\s*(?:n[°º]?\s*)?(\d+)\s*[:\-–.]?\s*", re.I)
_RX_CPV = re.compile(r"\b(\d{8})\b")


@dataclass
class FicheAchatpublic:
    existe: bool = True                          # False : PCSLID inconnu (redirection vers la page d'inscription)
    intitule: Optional[str] = None
    date_limite: Optional[str] = None            # ISO (bloc description, sinon entête)
    date_limite_texte: Optional[str] = None
    date_limite_label: Optional[str] = None      # « Date limite de remise des plis » / « … des offres » / …
    date_publication: Optional[str] = None       # « Date d'ouverture de la salle » (ISO)
    date_limite_questions: Optional[str] = None
    temps_restant: Optional[str] = None
    organisme: Optional[str] = None
    reference: Optional[str] = None
    nb_lots: Optional[int] = None                # 0 = marché unique
    nature: Optional[str] = None
    procedure: Optional[str] = None
    type_contrat: Optional[str] = None
    lieu_execution: Optional[str] = None
    description: Optional[str] = None
    cpv: list[str] = field(default_factory=list)  # « Code CPV recherché » (un seul code observé)
    cpv_libelle: Optional[str] = None
    lots: list[Lot] = field(default_factory=list)
    lots_colonnes: list[str] = field(default_factory=list)
    avis: list[dict] = field(default_factory=list)
    dce: list[dict] = field(default_factory=list)
    rc: bool = False
    nb_questions: Optional[int] = None
    date_derniere_reponse: Optional[str] = None
    bouton_repondre: bool = False
    cyc_num: Optional[str] = None
    cloturee: bool = False                       # plus de temps restant, ni de bouton Répondre, ni de DCE

    @property
    def allotie(self) -> bool:
        return (self.nb_lots or 0) > 0

    @property
    def url_avis_original(self) -> Optional[str]:
        """Avis le plus ancien (« Original ») rendu en HTML (format XML) — celui qui décrit les lots."""
        xml = [a for a in self.avis if a.get("format") == "XML" and a.get("url")]
        if not xml:
            return None
        originaux = [a for a in xml if (a.get("type") or "").lower() == "original"]
        return (originaux or xml)[0]["url"]

    @property
    def urls_avis_xml(self) -> list[str]:
        return [a["url"] for a in self.avis if a.get("format") == "XML" and a.get("url")]


def _segment(html: str, debut: str, fins: tuple[str, ...]) -> str:
    k = html.find(debut)
    if k < 0:
        return ""
    fin = min((html.find(f, k + len(debut)) for f in fins if html.find(f, k + len(debut)) >= 0), default=len(html))
    return html[k:fin]


def _lignes(segment: str) -> list[list[str]]:
    return [[texte(c) for c in _RX_CELLULE.findall(l)] for l in _RX_LIGNE.findall(segment)]


def intitule_lot(brut: str) -> tuple[Optional[int], str]:
    """« Lot 10 : CARRELAGE-FAIENCE » → ``(10, "CARRELAGE-FAIENCE")`` ; « Lot 2DEMOLITIONS » → ``(2, "DEMOLITIONS")``.
    L'intitulé est conservé sans le préfixe « Lot N » pour que les empreintes/diffs ne dépendent pas du numéro."""
    t = " ".join(brut.split())
    m = _RX_LOT_PREFIXE.match(t)
    if m and t[m.end():].strip():
        return int(m.group(1)), t[m.end():].strip(" -:–")
    return None, t


def parser_fiche(html: str) -> FicheAchatpublic:
    f = FicheAchatpublic()
    m = _RX_TITRE_PAGE.search(html)
    titre_page = texte(m.group(1)) if m else ""
    if "Fiche de la consultation" not in titre_page:
        f.existe = False
        return f
    m = _RX_H1.search(html)
    f.intitule = texte(m.group(1)) or None if m else None

    entete = _segment(html, 'class="sdmCardConsult__mainContent"', ('<div class="jqFicheMore',))
    m = _RX_DATE.search(entete)
    if m:
        jour, mois_annee, heure = (texte(x) for x in m.groups())
        f.date_limite_texte = f"{jour} {mois_annee} {heure}".strip() or None
        f.date_limite = dates.depuis_carte(jour, mois_annee, heure.replace(" ", ""))
    f.organisme, f.reference = champ(entete, "Organisme"), champ(entete, "Référence")
    f.nature, f.procedure = champ(entete, "Nature des prestations"), champ(entete, "Type de procédure")
    f.type_contrat = champ(entete, "Type de contrat")
    lots = champ(entete, "Lots")
    if lots and lots.isdigit():
        f.nb_lots = int(lots)
    elif "unique" in (champ(entete, "Allotissement") or "").lower():
        f.nb_lots = 0
    m = _RX_LIEU.search(entete)
    f.lieu_execution = texte(m.group(1)) or None if m else None

    plus = _segment(html, '<div class="jqFicheMore', ('<!--note@dev: PUB', 'sdmFiche__wrappActions', 'id="content_onglets"'))
    m = _RX_TEMPS.search(plus)
    f.temps_restant = f"{texte(m.group(1))} {m.group(2)}(s)" if m else None
    f.description = champ(plus, "Description")
    cpv = champ(plus, "Code CPV recherché")
    if cpv:
        f.cpv = list(dict.fromkeys(_RX_CPV.findall(cpv)))
        f.cpv_libelle = cpv
    f.date_publication = dates.depuis_texte(champ(plus, "Date d'ouverture de la salle"))
    f.date_limite_questions = dates.depuis_texte(champ(plus, "Date limite de dépôt des questions"))
    m = re.search(r'<span class="textLatoBold--14">\s*(Date limite de (?:remise|réception|dépôt)(?![^<]*questions)[^<:]*?)\s*:?\s*(?:&nbsp;)?\s*</span>\s*<span[^>]*>(.*?)</span>', plus, re.S)
    if m:
        f.date_limite_label = texte(m.group(1))
        dl = dates.depuis_texte(texte(m.group(2)))
        if dl:
            f.date_limite = dl                      # plus précise (mois en toutes lettres) que l'entête
    f.bouton_repondre = 'id="repondreButtonNotId"' in html or 'id="repondreButton"' in html
    m = re.search(r"cycNum=(\d+)", html)
    f.cyc_num = m.group(1) if m else None

    # onglet Lots
    seg_lots = _segment(html, 'id="tab3"', ('id="jqTabPanel--4"', 'id="tab4"'))
    f.lots_colonnes = [texte(x) for x in re.findall(r"<th[^>]*>(.*?)</th>", seg_lots, re.S)]
    for cellules in _lignes(seg_lots):
        if not cellules:
            continue
        numero = int(cellules[0]) if cellules[0].isdigit() else None
        brut = cellules[1] if len(cellules) > 1 else ""
        num_prefixe, intit = intitule_lot(brut)
        lot = Lot(numero=numero if numero is not None else num_prefixe, intitule=intit or brut)
        if len(cellules) > 2 and cellules[2]:
            lot.date_limite = dates.depuis_texte(cellules[2]) or cellules[2]
        f.lots.append(lot)
    if f.nb_lots == 0 and len(f.lots) == 1:
        f.lots = []                                   # marché unique : la ligne unique reprend l'intitulé, ce n'est pas un lot
    if f.nb_lots is None and f.lots:
        f.nb_lots = len(f.lots)

    # onglet Avis
    seg_avis = _segment(html, 'id="tab1"', ('id="jqTabPanel--2"', 'id="tab2"'))
    for ligne in _RX_LIGNE.findall(seg_avis):
        cellules = [texte(c) for c in _RX_CELLULE.findall(ligne)]
        if len(cellules) < 3:
            continue
        m = _RX_AVIS_REF.match(cellules[0])
        u = _RX_AVIS_URL.search(ligne)
        url = H.unescape(u.group(1)) if u else None
        docs = re.search(r"docs=(\d+)", url or "")
        f.avis.append({
            "numero": m.group(1) if m else cellules[0], "format": (m.group(2).upper() if m else None),
            "taille": (m.group(3) if m else None), "date": dates.depuis_texte(cellules[1]) or cellules[1],
            "type": cellules[2], "docs": docs.group(1) if docs else None, "url": url, "rectificatif": cellules[2].lower().startswith("rectificatif"),
        })

    # onglet Pièces (métadonnées uniquement)
    seg_pieces = _segment(html, "<!-- pi", ('id="jqPopSaveSearch"', 'id="tab3"'))
    f.rc = "Télécharger le règlement de la consultation" in seg_pieces or "r&egrave;glement de la consultation" in seg_pieces
    for dce_id, nom, taille_date in _RX_DCE.findall(seg_pieces):
        td = texte(taille_date)
        taille, _, date_txt = td.partition("-")
        f.dce.append({"id": dce_id, "nom": texte(nom), "taille": taille.strip() or None,
                      "date": dates.depuis_texte(date_txt.strip()) or (date_txt.strip() or None)})

    # onglet Questions/réponses : compteur + date de la dernière réponse (textes non conservés)
    m = _RX_NB_QUESTIONS.search(html)
    f.nb_questions = int(m.group(1)) if m and m.group(1) else (0 if m else None)
    seg_q = _segment(html, 'id="tab4"', ('<div role="dialog"',))
    dates_rep = [dates.depuis_texte(d) for d in _RX_DATE_REPONSE.findall(seg_q)]
    dates_rep = [d for d in dates_rep if d]
    f.date_derniere_reponse = max(dates_rep) if dates_rep else None

    f.cloturee = (f.temps_restant is None and not f.bouton_repondre and not f.dce)
    return f
