"""Pages d'avis e-marchespublics → ``AvisEmp``.

Deux entrées :

- :func:`parser_avis` — page **publique** d'un avis natif (``/appel-offre/<région>/<dép>/<commune>/<id>/<acheteur>``). Formats
  rencontrés (audit §5, §24) : ``eforms`` (HTML structuré, sections « 2.1 Procédure », « 5.1 Lot : LOT-0001 »), ``html`` (avis
  classique en texte libre), ``pdf`` (PDF embarqué en base64 — **non lu**), ``non_disponible``, ``externe`` (relayé « Abonné »),
  ``quota`` (page reCAPTCHA — jamais contournée) ;
- :func:`parser_avis_prive` — page **connectée** ``private…/societe/avis_<id>.html`` (audit §21, ré-audit du 19/09/2026) : tableau
  d'en-tête (Objet du marché, Type procédure, Référence, Identifiant système, Catégorie, Date envoi publication, Source) puis
  l'annonce, soit au format **FNS simplifié** (« Section 4 : Identification du marché » → intitulé, CPV, description ; « Section 5 :
  Lots » → « Description du lot : Lot 08 : … CPV - Objet principal : … Lieu d'exécution du lot : … »), soit au format classique
  des relais presse (même texte qu'en public), format ``fns`` / ``html``.

Règles communes (décisions du propriétaire, 19/09/2026) :

- **``objet`` = l'intitulé / l'objet du marché tel qu'écrit dans l'avis, jamais le texte intégral** ; variantes reconnues :
  « Intitulé du marché : », « Objet du marché : », « Objet de la consultation : », « Objet : », eForms « Titre : » ; si rien de
  fiable n'est trouvé, ``objet = None`` (le texte reste disponible dans ``AvisEmp.texte`` → ``complement.texte_avis``) ;
- « Description succincte du marché » / eForms « Description » → ``description`` (champ séparé) ;
- lots : « Lot N° 17 - … », « Lot 1 : … », « Lot(s) 9 … », « LOT <nom> Classification CPV : <code> » (sans numéro),
  « Description du lot : Lot 08 : … » (FNS) ; un lot porte un intitulé court (≤ 200 caractères), jamais un paragraphe.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from ..mpe.html_utils import texte
from ..mpe.modele import Lot
from .dates import depuis_texte
from .lieux import codes_depuis_texte

_RX_CPV = re.compile(r"(?<!\d)(\d{8})(?:-\d)?(?!\d)")
LONGUEUR_MAX_OBJET = 600        # au-delà, l'extraction n'est pas un intitulé : on préfère ``None`` à un texte douteux
LONGUEUR_MAX_LOT = 200


@dataclass
class AvisEmp:
    format: str = "inconnu"
    intitule: Optional[str] = None
    organisme: Optional[str] = None
    lieu_libelle: Optional[str] = None
    categorie: Optional[str] = None
    procedure_libelle: Optional[str] = None
    date_limite: Optional[str] = None
    date_publication: Optional[str] = None
    reference: Optional[str] = None
    identifiant: Optional[str] = None          # « Identifiant système » (espace connecté)
    objet: Optional[str] = None                # intitulé / objet du marché — JAMAIS le texte intégral
    description: Optional[str] = None          # « Description succincte du marché » / eForms « Description »
    texte: str = ""                            # texte de l'annonce (scripts, styles et PDF base64 retirés)
    cpv: list[str] = field(default_factory=list)
    lots: list[Lot] = field(default_factory=list)
    lieux_execution: list[str] = field(default_factory=list)
    liens_externes: list[str] = field(default_factory=list)
    url_rectificatif: Optional[str] = None
    dossier: Optional[str] = None              # public : "authentifie" | "indisponible" ; connecté : "actif" | "grise" | None
    url_dossier: Optional[str] = None          # connecté : href du Dossier (enregistré, jamais ouvert)
    source_url: Optional[str] = None           # connecté : « Source : https://… » (www.e-marchespublics.com ou portail externe)
    pdf_octets: Optional[int] = None
    montant_badge: Optional[str] = None


# ---------------------------------------------------------------------------------------------------------------
# objet / description
_LABELS_STOP = (r"Type de march|Type de proc|Proc[ée]dure\s*:|Forme du march|Classification CPV|CPV\s*-|Lieu d'ex|Lieu principal|"
                r"Dur[ée]e du march|Description succincte|Nature et d[ée]signation|Caract[ée]ristiques principales|Prestations divis|"
                r"March[ée] alloti|La consultation|Mots descripteurs|Section \d|Crit[èe]res|Conditions de participation|Date limite|"
                r"Remise des offres|Identifiant de la proc|Identifiant interne|Nomenclature|Lot\s*(?:N°|n°|\(s\)|\d)|LOT\s+[A-Z]|"
                r"Envoi à la publication|Date d'envoi|Valeur estim|Les variantes|Nom et adresse|R[ée]f[ée]rence|Modalit[ée]|D[ée]signation des lots")
_RX_OBJET = re.compile(
    r"(?:Intitul[ée] du march[ée]|Objet du march[ée](?: de travaux| de services| de fournitures)?(?: et lieu d'ex[ée]cution)?|"
    r"Objet de la consultation|Objet)\s*:\s*(.+?)(?=\s+(?:" + _LABELS_STOP + r")|$)", re.S)
_RX_DESCRIPTION = re.compile(r"Description succincte(?: du march[ée])?\s*:\s*(.+?)(?=\s+(?:" + _LABELS_STOP + r")|$)", re.S)


def _propre(s: str | None, maxi: int) -> Optional[str]:
    if not s:
        return None
    s = " ".join(s.split()).strip(" .;:-–")
    if not s or len(s) > maxi:
        return None
    return s


def objet_depuis_texte(tx: str) -> Optional[str]:
    """Intitulé / objet du marché écrit dans l'avis, ou ``None``. Ne renvoie jamais le texte intégral."""
    m = _RX_OBJET.search(tx or "")
    return _propre(m.group(1), LONGUEUR_MAX_OBJET) if m else None


def description_depuis_texte(tx: str) -> Optional[str]:
    m = _RX_DESCRIPTION.search(tx or "")
    return _propre(m.group(1), 2000) if m else None


# ---------------------------------------------------------------------------------------------------------------
# lots
def _lot(numero: Optional[int], intitule: str, cpv: list[str] | None = None, lieu: str | None = None, description: str | None = None) -> Optional[Lot]:
    intitule = " ".join((intitule or "").split()).strip(" -–:.;,")
    if len(intitule) < 2 or len(intitule) > LONGUEUR_MAX_LOT or re.search(r"Section \d|Identification de l'acheteur", intitule):
        return None
    return Lot(numero=numero, intitule=intitule, description=description, cpv=list(dict.fromkeys(cpv or [])), lieu=lieu)


def _lots_eforms(tx: str) -> list[Lot]:
    lots: list[Lot] = []
    i = tx.find("5. Lot")
    if i < 0:
        i = tx.find("5.1 Lot")
    if i < 0:
        return lots
    section = tx[i:]
    fin = re.search(r"\s(?:8\.\s*Organisations|11\.\s*Informations relatives)", section)
    if fin:
        section = section[:fin.start()]
    blocs = re.split(r"\s5\.\d+\s+Lot\s*:\s*LOT-(\d+)", " " + section)
    for k in range(1, len(blocs) - 1, 2):
        num, bloc = int(blocs[k]), blocs[k + 1]
        titre = re.search(r"Titre\s*:\s*(.+?)\s+Description\s*:", bloc)
        desc = re.search(r"Description\s*:\s*(.+?)\s+5\.\d+\.\d+\s", bloc)
        cpv = _RX_CPV.findall(" ".join(re.findall(r"\(\s*cpv\s*\)\s*:\s*([\d\s,;-]+)", bloc, re.I)))
        ville = re.search(r"Ville\s*:\s*(.+?)\s+(?:Subdivision|Pays|Code postal|Informations)", bloc)
        nuts = re.search(r"\((FRK\d{2})\)|\(\s*(FR\w{3})\s*\)", bloc)
        lieu = " ".join(x for x in [ville.group(1).strip() if ville else None, (nuts.group(1) or nuts.group(2)) if nuts else None] if x) or None
        l = _lot(num, titre.group(1) if titre else f"Lot {num}", cpv, lieu, desc.group(1).strip() if desc else None)
        if l:
            lots.append(l)
    return lots


_FIN_LOT = (r"(?:Conditions de participation|Crit[èe]res|Informations compl|Renseignements|Forme du march|Description du lot|"
            r"CPV - Objet|Lieu d'ex[ée]cution du lot|Dépôt|Remise des offres|Envoi à la publication|La consultation|Marché réservé|Valeur estimée|"
            r"Type d'avis|Type de proc|Catégorie\s*:|Contenu des candidatures|Date limite|Date des travaux|Justificatifs|Modalités|Durée du march|Les variantes|"
            r"Caract[ée]ristiques principales|Prestations divis|Possibilit[ée]|Section \d|Classification CPV\s*:\s*\d{8}\s+(?!LOT))")
_SEP_LOT = r"[-:–—?“\"]"      # « Lot N° 17 - », « Lot 1 : », « Lot 01 – », « Lot 1 “DESAMIANTAGE” » (le « ? » = tiret mal encodé observé)
_RX_LOT_HTML = re.compile(
    r"[Ll][Oo][Tt]\s*(?:N°|n°|N\s*°|numéro)?\s*0*(\d{1,3})([A-Za-z]?)\s*" + _SEP_LOT + r"\s*(.+?)"
    r"(?=\s*[-–]?\s*[Ll][Oo][Tt]\s*(?:N°|n°|N\s*°|numéro)?\s*0*\d{1,3}[A-Za-z]?\s*" + _SEP_LOT + r"|\s+" + _FIN_LOT + r"|$)")
# tableau « Lot(s) / Désignation / Estimation E HT : 01 DÉMOLITION - PLÂTRERIE 67 744.73 E 02 MENUISERIES … »
_RX_TABLEAU = re.compile(r"Lot\(s\)\s*/\s*D[ée]signation[^:]{0,40}:\s*(.+?)(?=\s+(?:Variantes|Crit|Conditions|Date|Remise|Dur[ée]e)|$)")
_RX_LIGNE_TABLEAU = re.compile(r"(?<!\d)0?(\d{1,2})\s+([^\d]{3,}?)\s+(\d[\d\s]*[.,]\d{2})\s*(?:E|€)")
# « Lot(s) 1 Gros œuvre - Démolition, Lot(s) 2 Charpente … Lot(s) 9 Chapes - Carrelages - Faïences Lot(s) 10 Sols souples Caractéristiques … »
_RX_LOT_S = re.compile(r"Lot\(s\)\s*0*(\d{1,3})\s+(.+?)(?=[,;]?\s+Lot\(s\)\s*\d|\s+" + _FIN_LOT + r"|$)")
# « LOT Chapes Carrelage Classification CPV : 45262321 LOT Sols souples Classification CPV : 45432110 » (sans numéro)
_RX_LOT_NOM_CPV = re.compile(r"\bLOT\s+(?!N°|n°|\d)(.+?)\s+Classification CPV\s*:\s*(\d{8}(?:-\d)?)(?:\s*[,;]\s*(\d{8}(?:-\d)?))*")
# FNS simplifié (espace connecté) : « Description du lot : Lot 08 : Revêtements des sols CPV - Objet principal : 45432100. Lieu d'exécution du lot : … »
_RX_LOT_FNS = re.compile(
    r"Description du lot\s*:\s*(.+?)(?=\s+(?:CPV\s*-|Lieu d'ex[ée]cution du lot|Description du lot|Section \d|Estimation|Dur[ée]e du lot|Informations compl)|$)")
_RX_LOT_CPV = re.compile(r"\s*-?\s*\bCPV\s*:?\s*((?:\d{8}(?:-\d)?[\s,;]*)+)")
_RX_LOT_LIEU = re.compile(r"\s*Lieu d'ex[ée]cution\s*:\s*(.+)$")
_RX_NUM_PREFIXE = re.compile(r"^(?:Lot\s*)?(?:N°\s*)?0*(\d{1,3})\s*[-:–.]\s*(.+)$", re.I)
# « Désignation des lots : 02 - Maçonnerie - Gros œuvre 03 - Charpente … 09 - Carrelage - Faïence Modalité … »
_RX_DESIGNATION = re.compile(r"(?:Nature et d[ée]signation|D[ée]signation) des lots\s*:\s*(.+?)(?=\s+" + _FIN_LOT + r"|\s+Modalit[ée]|\s+Crit|$)")
_RX_LOT_NN = re.compile(r"(?<!\d)0?(\d{1,2})\s*-\s*(.+?)(?=\s+0?\d{1,2}\s*-\s[A-Za-zÀ-ÿ]|$)")


def _lots_html_numerotes(tx: str) -> list[Lot]:
    lots: list[Lot] = []
    vus = set()
    for m in _RX_LOT_HTML.finditer(tx):
        label = m.group(1) + m.group(2).upper()
        if label in vus:
            continue
        brut = m.group(3).strip(" .;”\"")
        lieu = None
        ml = _RX_LOT_LIEU.search(brut)
        if ml:
            lieu, brut = ml.group(1).strip(" .;"), brut[:ml.start()]
        cpv: list[str] = []
        mc = _RX_LOT_CPV.search(brut)
        if mc:
            cpv = _RX_CPV.findall(mc.group(1))
            brut = brut[:mc.start()]
        desc = None
        if " : " in brut:                                   # « TCE RELOCATION : Regroupe les prestations … » → intitulé : description
            brut, desc = [x.strip() for x in brut.split(" : ", 1)]
        l = _lot(int(m.group(1)), brut, cpv, lieu, desc or None)
        if l:
            vus.add(label)
            lots.append(l)
    return lots


def _lots_html_lot_s(tx: str) -> list[Lot]:
    lots, vus = [], set()
    for m in _RX_LOT_S.finditer(tx):
        num = int(m.group(1))
        if num in vus:
            continue
        l = _lot(num, m.group(2))
        if l:
            vus.add(num)
            lots.append(l)
    return lots


def _lots_html_nom_cpv(tx: str) -> list[Lot]:
    """Lots sans numéro (« LOT Chapes Carrelage Classification CPV : 45262321 ») : ``numero = None`` (la plateforme n'en donne pas),
    ordre de l'avis conservé ; « LOT 1: GROS OEUVRE … » garde son numéro."""
    lots = []
    for m in _RX_LOT_NOM_CPV.finditer(tx):
        mn = _RX_NUM_PREFIXE.match(m.group(1).strip())
        num, intitule = (int(mn.group(1)), mn.group(2)) if mn else (None, m.group(1))
        l = _lot(num, intitule, [c for c in m.groups()[1:] if c])
        if l:
            lots.append(l)
    return lots


def _lots_designation(tx: str) -> list[Lot]:
    """« Désignation des lots : 02 - Maçonnerie - Gros œuvre 03 - Charpente … » (numéros sur deux chiffres suivis d'un tiret)."""
    m = _RX_DESIGNATION.search(tx)
    if not m:
        return []
    lots, vus = [], set()
    for n in _RX_LOT_NN.finditer(m.group(1)):
        num = int(n.group(1))
        if num in vus:
            continue
        l = _lot(num, n.group(2))
        if l:
            vus.add(num)
            lots.append(l)
    return lots if len(lots) >= 2 else []


def _lots_fns(tx: str) -> list[Lot]:
    """« Section 5 : Lots » d'un avis FNS simplifié (espace connecté)."""
    i = tx.find("Section 5")
    if i < 0 or "Description du lot" not in tx:
        return []
    section = tx[i:]
    fin = re.search(r"\sSection 6", section)
    if fin:
        section = section[:fin.start()]
    lots = []
    for m in _RX_LOT_FNS.finditer(section):
        brut = m.group(1).strip()
        reste = section[m.end():]
        suivant = re.search(r"Description du lot\s*:", reste)
        reste = reste[:suivant.start()] if suivant else reste
        cpv = _RX_CPV.findall(" ".join(re.findall(r"CPV\s*-\s*Objet principal\s*:\s*([\d\s.,;-]+)", reste)))
        ml = re.search(r"Lieu d'ex[ée]cution du lot\s*:\s*(.+?)(?=\s+(?:Description du lot|Estimation|Dur[ée]e|Informations|CPV)|$)", reste)
        lieu = ml.group(1).strip(" .;") if ml else None
        mn = _RX_NUM_PREFIXE.match(brut)
        num, intitule = (int(mn.group(1)), mn.group(2)) if mn else (None, brut)
        l = _lot(num, intitule, cpv, lieu)
        if l:
            lots.append(l)
    return lots


def _lots_tableau(tx: str) -> list[Lot]:
    m = _RX_TABLEAU.search(tx)
    if not m:
        return []
    lots = []
    for n in _RX_LIGNE_TABLEAU.finditer(m.group(1)):
        l = _lot(int(n.group(1)), n.group(2))
        if l:
            l.estimation = " ".join(n.group(3).split()) + " € HT"
            lots.append(l)
    return lots


def lots_depuis_texte(tx: str) -> list[Lot]:
    """Meilleur format trouvé dans un texte d'avis (ordre : FNS, numérotés « Lot N° / Lot n : », « Lot(s) n », « LOT <nom> CPV »)."""
    for f in (_lots_fns, _lots_html_numerotes, _lots_html_lot_s, _lots_html_nom_cpv, _lots_designation, _lots_tableau):
        lots = f(tx)
        if lots:
            return lots
    return []


# ---------------------------------------------------------------------------------------------------------------
# champs par format
def _champs_eforms(tx: str, a: AvisEmp) -> None:
    r = re.search(r"Identifiant interne\s*:\s*(.+?)\s+(?:Type de proc|\d\.\d)", tx)
    a.reference = r.group(1).strip() if r else None
    t = re.search(r"2\.1 Proc[ée]dure\s+Titre\s*:\s*(.+?)\s+Description\s*:", tx)
    a.objet = _propre(t.group(1), LONGUEUR_MAX_OBJET) if t else None
    d = re.search(r"Description\s*:\s*(.+?)\s+Identifiant de la proc", tx)
    a.description = _propre(d.group(1), 2000) if d else None
    avant_lots = tx.split("5. Lot")[0] if "5. Lot" in tx else tx.split("5.1 Lot")[0]
    a.cpv = list(dict.fromkeys(_RX_CPV.findall(" ".join(re.findall(r"\(\s*cpv\s*\)\s*:\s*([\d\s,;-]+)", avant_lots, re.I)))))
    a.lots = _lots_eforms(tx)
    dl = re.search(r"Date limite de r[ée]ception des offres\s*:\s*([\d/]+\s+\d{1,2}:\d{2})", tx)
    if dl and not a.date_limite:
        a.date_limite = depuis_texte(dl.group(1))
    p = re.search(r"Date d'envoi de l'avis\s*:\s*(\d{2}/\d{2}/\d{4})", tx)
    a.date_publication = depuis_texte(p.group(1)) if p else None
    a.liens_externes = list(dict.fromkeys(re.findall(r"Adresse de soumission\s*:\s*(https?://\S+)", tx)))


def _champs_html(tx: str, a: AvisEmp) -> None:
    r = re.search(r"R[ée]f[ée]rence(?: acheteur| de la consultation| interne de la consultation)?\s*:\s*(\S+)", tx)
    a.reference = r.group(1).strip(" .,;") if r else None
    if not a.reference:      # FNS / Le Tout Lyon : « Identifiant interne de la consultation : PO1 44 26 DV L'intégralité … »
        r = re.search(r"Identifiant interne de la consultation\s*:\s*(.+?)(?=\s+(?:L'int[ée]gralit|Section \d|Type de|Utilisation|Modalit|Contact|$))", tx)
        a.reference = _propre(r.group(1), 60) if r else None
    a.objet = objet_depuis_texte(tx)
    a.description = description_depuis_texte(tx)
    c = re.search(r"Classification CPV\s*:\s*(?:Principale\s*:\s*)?(.+?)(?:\s+Forme du march|\s+Lot\s*N°|\s+Valeur estim|\s+Les variantes|\s+Type de march|\s+Description|\s+LOT\s|$)", tx)
    a.cpv = list(dict.fromkeys(_RX_CPV.findall(c.group(1)))) if c else []
    a.lots = lots_depuis_texte(tx)
    dl = re.search(r"(?:Remise des offres|Date et heure limite de r[ée]ception des plis|Date et heure limites? de r[ée]ception des plis)\s*:\s*"
                   r"(\d{1,2}/\d{2}/\d{2,4}(?:\s*à\s*\d{1,2}\s*[h:]\s*\d{2})?|\d{1,2}(?:er)?\s+[A-Za-zéû]+\s+\d{4}(?:\s*à\s*\d{1,2}\s*[h:]\s*\d{2})?)", tx)
    if dl and not a.date_limite:
        a.date_limite = depuis_texte(dl.group(1))
    p = re.search(r"(?:Envoi à la publication le|Date d'envoi du présent avis)\s*:\s*(\d{2}/\d{2}/\d{2,4}|\d{1,2}\s+[a-zéû]+\s+\d{4})", tx)
    a.date_publication = depuis_texte(p.group(1)) if p else None
    a.liens_externes = list(dict.fromkeys(re.findall(r"(?:allez sur|Lien vers le profil d'acheteur\s*:|adresse internet du profil acheteur\s*:)\s*(https?://\S+)", tx)))


def _champs_fns(tx: str, a: AvisEmp) -> None:
    """Avis FNS simplifié (espace connecté) : sections 1-6. Deux variantes observées : « Intitulé du marché : … CPV - Objet
    principal : … » + « Section 5 : Lots / Description du lot : … » (hébergé) et « Intitulé du marché : … Classification CPV : … » +
    « Section 5 : Informations sur les lots / LOT <nom> Classification CPV : … » (relais presse, 1177356)."""
    s4 = tx.split("Section 4")[1] if "Section 4" in tx else tx
    s4 = s4.split("Section 5")[0]
    a.objet = objet_depuis_texte(s4) or objet_depuis_texte(tx)
    a.description = description_depuis_texte(s4)
    a.cpv = list(dict.fromkeys(_RX_CPV.findall(" ".join(re.findall(r"(?:CPV\s*-\s*Objet principal|Classification CPV)\s*:\s*([\d\s.,;-]+)", s4)))))
    a.lots = lots_depuis_texte(tx)
    r = re.search(r"Identifiant interne de la consultation\s*:\s*(.+?)(?=\s+(?:L'int[ée]gralit|Section \d|Type de|Utilisation|Modalit|Contact|$))", tx)
    if r and not a.reference:
        a.reference = _propre(r.group(1), 60)
    dl = re.search(r"Date et heure limites? de r[ée]ception des plis\s*:\s*(.+?)(?=\s+(?:Pr[ée]sentation|R[ée]duction|Possibilit|$))", tx)
    if dl and not a.date_limite:
        a.date_limite = depuis_texte(dl.group(1))
    p = re.search(r"Date d'envoi du présent avis\s*:\s*(\d{1,2}\s+[a-zéû]+\s+\d{4}|\d{2}/\d{2}/\d{4})", tx)
    if p and not a.date_publication:
        a.date_publication = depuis_texte(p.group(1))
    a.liens_externes = list(dict.fromkeys(re.findall(r"Lien vers le profil d'acheteur\s*:\s*(https?://\S+)", tx)))


def parser_texte(texte_avis: str, format_: str) -> AvisEmp:
    """Ré-analyse HORS LIGNE du texte d'un avis déjà lu (conservé dans ``complement.texte_avis``) : permet d'appliquer une
    amélioration du parseur (objet, lots, CPV, référence…) sans rouvrir la page, donc sans toucher au quota."""
    a = AvisEmp(format=format_, texte=texte_avis or "")
    if not a.texte:
        return a
    if format_ == "eforms":
        _champs_eforms(a.texte, a)
    elif format_ == "fns":
        _champs_fns(a.texte, a)
    else:
        _champs_html(a.texte, a)
    a.lieux_execution = codes_depuis_texte(a.texte)
    return a


# ---------------------------------------------------------------------------------------------------------------
# page publique
def _onglet(html: str, n: int) -> str:
    m = re.search(r'<div id="tabs-%d"[^>]*>(.*?)(?=<div id="tabs-\d+"|<footer|$)' % n, html, re.S)
    return m.group(1) if m else ""


def _entete(html: str, a: AvisEmp) -> None:
    h1 = re.search(r'<h1[^>]*class="search-h[^"]*"[^>]*>(.*?)</h1>', html, re.S)
    if h1:
        a.intitule = texte(h1.group(1))
    bloc = re.search(r'<div class="box-body">\s*<div class="box-body-top">(.*?)</div>\s*<div class="body-middle">(.*?)</div>\s*</div>', html, re.S)
    if bloc:
        haut, milieu = bloc.group(1), bloc.group(2)
        a.organisme = texte(re.sub(r'<div class="body-top-action">.*', "", haut, flags=re.S)) or None
        l = re.search(r'fa-map-marker-alt"[^>]*>\s*</i>(.*?)</p>', milieu, re.S)
        a.lieu_libelle = texte(l.group(1)) if l else None
        n = re.search(r'fa-file-alt"></i>(.*?)</p>', milieu, re.S)
        if n:
            nat = texte(n.group(1))
            if " - " in nat:
                a.categorie, a.procedure_libelle = [x.strip() for x in nat.split(" - ", 1)]
            else:
                a.categorie = nat or None
        dl = re.search(r"Date limite[^<]*<span class=\"pink\">(.*?)</span>", milieu, re.S)
        a.date_limite = depuis_texte(texte(dl.group(1))) if dl else None
        b = re.search(r'badge[^>]*>\s*([^<]*€[^<]*)<', milieu)
        a.montant_badge = texte(b.group(1)) if b else None


def parser_avis(html: str) -> AvisEmp:
    a = AvisEmp()
    if not html:
        return a
    # page « quota » : aucun onglet (data-disabled_tabs) et un reCAPTCHA à la place du contenu ; les pages normales portent
    # aussi un reCAPTCHA (retrait anonyme du DCE, onglet DOSSIER) mais ont leurs onglets
    if 'id="tabs-1"' not in html and "g-recaptcha" in html:
        a.format = "quota"
        h1 = re.search(r'<h1[^>]*>(.*?)</h1>', html, re.S)
        a.intitule = texte(h1.group(1)) if h1 else None
        return a
    _entete(html, a)
    t1 = _onglet(html, 1)
    r = re.search(r'<a href="([^"]+)">\s*<span class="badge badge-notice">\s*Avis rectificatif', t1)
    a.url_rectificatif = r.group(1) if r else None
    pdf = re.search(r"showPDF\('([^']*)'\)", t1)
    corps = re.sub(r"showPDF\('[^']*'\)", " ", t1)
    tx = texte(re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", corps, flags=re.S | re.I))
    tx = re.sub(r"^Avis initial\s*(?:Avis rectificatif\s*)?(?:Partager\s*)?(?:Imprimer\s*)?", "", tx).strip()
    if pdf:
        b64 = pdf.group(1)
        a.format, a.texte = "pdf", ""
        a.pdf_octets = len(b64) * 3 // 4 if re.fullmatch(r"[A-Za-z0-9+/=]+", b64) else None
    elif 'class="parentSection"' in t1 or re.search(r'id="section-\d', t1):
        a.format, a.texte = "eforms", tx
        _champs_eforms(tx, a)
    elif re.search(r"(?i)source externe", tx):
        a.format = "externe"
    elif re.search(r"(?i)avis non disponible", tx):
        a.format = "non_disponible"
    elif tx:
        a.format, a.texte = "html", tx
        _champs_html(tx, a)
    if a.texte:
        a.lieux_execution = codes_depuis_texte(a.texte)
    t3 = texte(_onglet(html, 3))
    if re.search(r"(?i)authentifi", t3):
        a.dossier = "authentifie"
    elif re.search(r"(?i)indisponible", t3):
        a.dossier = "indisponible"
    return a


# ---------------------------------------------------------------------------------------------------------------
# page connectée (private…/societe/avis_<id>.html)
_RX_ENTETE = re.compile(r"<TD[^>]*>\s*(Objet du march[ée]|Type proc[ée]dure|R[ée]f[ée]rence|Identifiant syst[èe]me|Cat[ée]gorie|Date envoi publication)\s*</TD>"
                        r"\s*<TD[^>]*>(.*?)</TD>", re.S | re.I)


def est_page_connexion(html: str) -> bool:
    """Page de connexion servie à la place d'une page de l'espace (session perdue) : formulaire ``login``/``pwd`` ou SSO ``mail``."""
    return bool(html) and bool(re.search(r'name="pwd"', html)) and not re.search(r"Identifiant syst[èe]me|rub=alertes_recues", html)


def est_page_captcha_prive(html: str) -> bool:
    """21e page d'avis en session connectée : reCAPTCHA « merci de confirmer que vous n'êtes pas un robot » (audit §19)."""
    return bool(html) and bool(re.search(r"g-recaptcha|recaptcha/api|hcaptcha|pas un robot", html, re.I))


def parser_avis_prive(html: str) -> AvisEmp:
    a = AvisEmp()
    if not html:
        return a
    if est_page_captcha_prive(html):
        a.format = "quota"
        return a
    if est_page_connexion(html):
        a.format = "connexion"
        return a
    if re.search(r"option_payante|Acc[èe]s abonn[ée]s", html) and "Identifiant syst" not in html:
        a.format = "abonne"          # ne doit jamais arriver : les Abonné ne sont jamais ouverts
        return a
    for m in _RX_ENTETE.finditer(html):
        cle, val = re.sub(r"\s+", " ", m.group(1)).lower(), texte(m.group(2))
        if cle.startswith("objet"):
            a.intitule = val or None
        elif cle.startswith("type"):
            a.procedure_libelle = val or None
        elif cle.startswith("r"):
            a.reference = val or None
        elif cle.startswith("identifiant"):
            a.identifiant = val or None
        elif cle.startswith("cat"):
            a.categorie = val.capitalize() if val else None
        elif cle.startswith("date envoi"):
            a.date_publication = depuis_texte(val)
    src = re.search(r"Source\s*:\s*(https?://\S+|www\.\S+)", texte(html))
    a.source_url = src.group(1).rstrip(".,;") if src else None
    # « Organisme - Intitulé » : l'organisme est la première partie
    if a.intitule and " - " in a.intitule:
        org, reste = a.intitule.split(" - ", 1)
        if len(org) <= 80:
            a.organisme, a.intitule = org.strip(), reste.strip()
    # liens d'action (en-tête) : Dossier actif ou grisé — enregistré, jamais ouvert
    d = re.search(r'href="([^"]*dossier_de_consultation_electronique_[^"]+)"', html)
    if d:
        a.url_dossier, a.dossier = d.group(1).split("?")[0], "actif"
    elif re.search(r'<span[^>]*color:\s*#999999[^>]*>\s*Dossier\s*</span>', html):
        a.dossier = "grise"
    # annonce
    m = re.search(r'<table[^>]*id="annonce"[^>]*>(.*?)</table>\s*(?:<!--endprint-->|$)', html, re.S | re.I)
    corps = m.group(1) if m else html.split("Annonce", 1)[-1]
    corps = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", corps, flags=re.S | re.I)
    tx = texte(corps)
    tx = re.sub(r"^\s*Aper[çc]u de l'annonce\s*", "", tx)
    tx = re.sub(r"\s*Envoyer cette annonce à un coll[èe]gue.*$", "", tx, flags=re.S)
    if re.search(r"FNS SIMPLIFI|Section 5 : Lots|Section 4 : Identification du march", tx):
        a.format, a.texte = "fns", tx
        _champs_fns(tx, a)
    elif re.search(r"^T[ée]l[ée]chargez l'avis", tx) or (re.search(r"\.pdf|showPDF|<iframe", corps, re.I) and len(tx) < 200):
        a.format = "pdf"            # avis PDF (HALPADES) : la page connectée ne propose qu'un lien de téléchargement — jamais suivi
    elif len(tx) > 40:
        a.format, a.texte = "html", tx
        _champs_html(tx, a)
    else:
        a.format = "vide"
    if a.texte:
        a.lieux_execution = codes_depuis_texte(a.texte)
    return a
