"""Page d'avis publique AWS (``www.marches-publics.info/Annonces/<ref>.htm``, ``<hôte>/avis/index.cfm?fuseaction=pub.affPublication…``)
→ :class:`AvisAws`.

Structure observée (audit §6, identique sur les 3 hôtes) : tableaux libellé/valeur (``td.AW_TableM_*``) — Objet, Référence, Type de
marché, Mode (procédure), Technique d'achat, **Lieu d'exécution principal** (NUTS + libellé), Durée, Description, **Code CPV principal**,
Forme, tableau des **lots** (``N° x`` | libellé + « Description : » + « Lieu d'exécution : » | estimé | CPV), Conditions de participation,
Critères d'attribution, Offres (« Remise des offres le jj/mm/aa à HHhMM »), Renseignements complémentaires, « Envoi le jj/mm/aa à la
publication » ; bloc ``div#RectifGenere`` (« AVIS RECTIFICATIF DU jj/mm/aa » puis rubriques « Au lieu de / Lire ») ; sur les hôtes
``/avis/index.cfm``, ``<select name="rect">`` (avis rectifié consolidé / rectificatif daté / avis d'origine) — l'URL ``urlAnnonce`` peut
pointer vers le **rectificatif seul** (sans lots) : ``url_consolide`` donne alors l'avis complet à lire (1 GET de plus).
Bibliothèque standard uniquement.
"""
from __future__ import annotations

import html as H
import re
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urljoin, urlparse

from ..mpe.html_utils import texte
from ..mpe.modele import Lot
from .dates import depuis_texte
from .lieux import codes_depuis_adresse, codes_depuis_principal
from .parse_liste import normaliser_libelle

_RX_TR = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S | re.I)
_RX_TD = re.compile(r"<td\b[^>]*>(.*?)</td>", re.S | re.I)
_RX_TABLE_INNER = re.compile(r"<table\b", re.I)
_RX_LOT_NUM = re.compile(r"^N°\s*(\d+)\s*$")
_RX_CPV = re.compile(r"\b(\d{8})(?:-\d)?\b")
_RX_RECT_DATE = re.compile(r"AVIS\s+RECTIFICATIF\s+DU\s+(\d{1,2}/\d{1,2}/\d{2,4})", re.I)
_RX_SELECT_RECT = re.compile(r'<select[^>]*name="rect"[^>]*>(.*?)</select>', re.S | re.I)
_RX_OPTION = re.compile(r'<option[^>]*value="([^"]*)"[^>]*>(.*?)</option>', re.S | re.I)
_RX_ACHETEUR = re.compile(r'<td valign="top">\s*<b>([^<]+)</b>\s*<br', re.I)
_RX_REMISE = re.compile(r"Remise des (?:offres|candidatures|plis)\s+le\s*(?:<[^>]+>\s*)*([\d/]+\s*(?:à\s*)?\d{1,2}\s*h\s*\d{2})", re.I)
_RX_ENVOI = re.compile(r"Envoi le\s+(\d{1,2}/\d{1,2}/\d{2,4})\s+à la publication", re.I)

CHAMPS_SUIVIS = {"objet", "référence", "reference", "type de marché", "mode", "technique d'achat", "lieu d'exécution principal", "durée",
                 "description", "code cpv principal", "forme", "quantité ou étendue", "critères d'attribution", "offres",
                 "conditions de participation", "renseignements complémentaires", "dépôt"}


@dataclass
class Rectificatif:
    date: Optional[str]                                  # ISO date
    rubriques: list[dict] = field(default_factory=list)  # {rubrique, au_lieu_de, lire}


@dataclass
class AvisAws:
    format: str = "vide"                                 # "complet" | "rectificatif_seul" | "vide"
    titre_avis: Optional[str] = None                     # « AVIS D'APPEL PUBLIC A LA CONCURRENCE »
    mention_rectifie: bool = False                       # « (Attention avis rectifié !) »
    acheteur: Optional[str] = None
    objet: Optional[str] = None
    reference: Optional[str] = None
    type_marche: Optional[str] = None
    procedure_libelle: Optional[str] = None
    lieu_principal: Optional[str] = None
    duree: Optional[str] = None
    description: Optional[str] = None
    cpv: list[str] = field(default_factory=list)         # principal en premier
    forme: Optional[str] = None
    lots: list[Lot] = field(default_factory=list)
    lieux_execution: list[str] = field(default_factory=list)
    date_limite: Optional[str] = None
    date_publication: Optional[str] = None               # « Envoi le … à la publication »
    champs: dict = field(default_factory=dict)           # autres rubriques libellé → texte
    rectificatifs: list[Rectificatif] = field(default_factory=list)
    url_consolide: Optional[str] = None                  # option « Afficher l'avis rectifié » du <select name="rect">
    url_origine: Optional[str] = None
    liens_rc_dce: dict = field(default_factory=dict)     # {rc, dce, question} — jamais suivis


def _lignes(cellule: str) -> str:
    """Contenu d'une cellule → texte avec retours à la ligne aux ``<br>`` / ``<p>``."""
    t = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", cellule)
    return "\n".join(l for l in (texte(x).strip() for x in t.split("\n")) if l)


def _cellules(tr: str) -> list[str]:
    return _RX_TD.findall(tr)


def _parser_lot(cellules: list[str]) -> Optional[Lot]:
    m = _RX_LOT_NUM.match(texte(cellules[0]))
    if not m or len(cellules) < 2:
        return None
    lignes = _lignes(cellules[1]).split("\n")
    intitule, description, lieu = (lignes[0] if lignes else ""), [], None
    for l in lignes[1:]:
        if l.lower().startswith("description :"):
            description.append(l.split(":", 1)[1].strip())
        elif l.lower().startswith("lieu d'exécution :") or l.lower().startswith("lieu d'execution :"):
            lieu = l.split(":", 1)[1].strip()
        else:
            description.append(l)
    estimation = texte(cellules[2]) if len(cellules) > 2 else ""
    cpv = list(dict.fromkeys(_RX_CPV.findall(texte(cellules[3])))) if len(cellules) > 3 else []
    return Lot(numero=int(m.group(1)), intitule=normaliser_libelle(intitule), description=" ".join(description) or None,
               cpv=cpv, lieu=lieu, estimation=estimation or None)


def _rectificatifs(html: str) -> list[Rectificatif]:
    out: list[Rectificatif] = []
    for bloc in re.findall(r'<div id="RectifGenere">(.*?)</div>', html, re.S):      # aucun <div> imbriqué dans ce bloc (observé)
        m = _RX_RECT_DATE.search(texte(bloc[:2000]))
        r = Rectificatif(date=depuis_texte(m.group(1)) if m else None)
        for tr in _RX_TR.findall(bloc):
            cel = _cellules(tr)
            if len(cel) != 2:
                continue
            rub = texte(cel[0])
            corps = _lignes(cel[1])
            if "Au lieu de" not in corps and "Lire" not in corps and rub.lower() not in ("objet",):
                continue
            m2 = re.search(r"Au lieu de\s*:\s*(.*?)(?:\n?Lire\s*:\s*(.*))?$", corps, re.S)
            if m2:
                r.rubriques.append({"rubrique": rub, "au_lieu_de": " ".join((m2.group(1) or "").split()), "lire": " ".join((m2.group(2) or "").split())})
        out.append(r)
    return out


_RX_ANNONCE = re.compile(r"^(https://[^/]+)/Annonces/([\w.-]+)\.htm$", re.I)


def url_versions(url: str | None) -> Optional[str]:
    """``https://<hôte>/Annonces/<ref>.htm`` → ``https://<hôte>/avis/index.cfm?fuseaction=pub.affPublication&refPub=<ref>`` (même
    publication avec la liste déroulante des versions) ; ``None`` pour toute autre forme."""
    m = _RX_ANNONCE.match(url or "")
    return f"{m.group(1)}/avis/index.cfm?fuseaction=pub.affPublication&refPub={m.group(2)}" if m else None


def parser_avis(html: str, url: str | None = None) -> AvisAws:
    a = AvisAws()
    if not html or "AW_TableM" not in html and "RectifGenere" not in html:
        return a
    a.mention_rectifie = "avis rectifi" in texte(html[:20000]).lower()
    # versions (select « rect »)
    ms = _RX_SELECT_RECT.search(html)
    if ms:
        for val, lib in _RX_OPTION.findall(ms.group(1)):
            lib_t = texte(lib).lower()
            if not val:
                continue
            val = H.unescape(val)
            if url and not val.startswith("http"):
                u = urlparse(url)
                absolu = urljoin(f"{u.scheme}://{u.netloc}/avis/", val)      # les options sont relatives à /avis/ (observé sur loire / ledauphine)
            else:
                absolu = val
            if "typeaff=origine" in val.lower():
                a.url_origine = absolu
            elif "avis rectifi" in lib_t and "rectificatif" not in lib_t:
                a.url_consolide = absolu
    a.rectificatifs = _rectificatifs(html)
    # bloc AAPC
    m_aapc = re.search(r'<div id="AAPCGenere">(.*)', html, re.S)
    if not m_aapc:
        a.format = "rectificatif_seul" if a.rectificatifs else "vide"
        return a
    aapc = m_aapc.group(1)
    if "RectifGenere" in aapc:                       # le bloc rectificatif est inséré dans AAPCGenere : on l'ignore pour les rubriques
        aapc = re.sub(r'<div id="RectifGenere">.*?</div>', " ", aapc, count=1, flags=re.S)
    m_t = re.search(r'class="AW_Titre">(.*?)</td>', aapc, re.S)
    if m_t:
        a.titre_avis = texte(re.sub(r"<span.*?</span>", " ", m_t.group(1), flags=re.S)) or None
    m_a = _RX_ACHETEUR.search(aapc)
    if m_a:
        a.acheteur = texte(m_a.group(1)) or None
    # rubriques libellé/valeur et lots
    for tr in _RX_TR.findall(aapc):
        cel = _cellules(tr)
        if not cel:
            continue
        lot = _parser_lot(cel) if len(cel) >= 4 else None
        if lot:
            a.lots.append(lot)
            continue
        if len(cel) != 2 or _RX_TABLE_INNER.search(cel[1]):
            continue
        lib = texte(cel[0]).rstrip(" :").lower()
        val = _lignes(cel[1])
        if not lib or not val or len(lib) > 50:          # bloc acheteur (coordonnées + logo) : pas une rubrique
            continue
        if lib == "objet":
            a.objet = a.objet or normaliser_libelle(val)
        elif lib in ("référence", "reference"):
            a.reference = " ".join(val.split())
        elif lib == "type de marché":
            a.type_marche = " ".join(val.split())
        elif lib == "mode":
            a.procedure_libelle = " ".join(val.split())
        elif lib == "lieu d'exécution principal":
            a.lieu_principal = " ".join(val.split())
        elif lib == "durée":
            a.duree = " ".join(val.split())
        elif lib == "description":
            a.description = val
        elif lib == "code cpv principal":
            a.cpv = list(dict.fromkeys(_RX_CPV.findall(val))) + [c for c in a.cpv if c not in _RX_CPV.findall(val)]
        elif lib == "forme":
            a.forme = " ".join(val.split())
        else:
            a.champs[lib] = val
    m_r = _RX_REMISE.search(aapc)
    if m_r:
        a.date_limite = depuis_texte(texte(m_r.group(1)))
    m_e = _RX_ENVOI.search(texte(aapc))
    if m_e:
        a.date_publication = depuis_texte(m_e.group(1))
    # lieux : principal puis adresses des lots
    lieux = codes_depuis_principal(a.lieu_principal)
    for l in a.lots:
        for d in codes_depuis_adresse(l.lieu):
            if d not in lieux:
                lieux.append(d)
    a.lieux_execution = lieux
    for lib, cle in (("dce.dRC", "rc"), ("dematEnt.login", "dce"), ("entCom.poserQuestion", "question")):
        m_l = re.search(r'href="([^"]*' + re.escape(lib) + r'[^"]*)"', html)
        if m_l:
            a.liens_rc_dce[cle] = H.unescape(m_l.group(1))
    a.format = "complet" if (a.objet or a.lots or a.cpv) else ("rectificatif_seul" if a.rectificatifs else "vide")
    return a
