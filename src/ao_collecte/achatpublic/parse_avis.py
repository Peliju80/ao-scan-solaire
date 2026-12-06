"""Parseur de l'avis de publicité rendu en HTML (``pub/affichageAvis.action``), bibliothèque standard uniquement.

Formats observés (audit §5.4) :
- **national** : « Section 1 : Identification de l'acheteur … Section 5 : Lots » avec, par lot, « Description du
  lot », « Code CPV principal », « Estimation de la valeur hors taxes du lot », « Lieu d'exécution du lot » ;
  parfois « Section 4 : Informations rectificatives » (avis rectificatif) ; « Mots clés : … » ;
- **BOAMP ancien** : « Nature et désignation des lots : Lot(s) 1 Gros Oeuvre … » (intitulés seulement) ;
- **libre acheteur** : « Lot = 9 / Intitule = CHAPE FLOTTANTE - CARRELAGE - FAIENCE / … / CPV : 45262321-7 - 45431000-7 » ;
- **court** : « Lot 2: LOT 02 : CARRELAGES - FAÏENCES - CHAPE » ;
- **binaire** (PDF/DOCX servi tel quel) : rien d'exploitable → ``format = "binaire"``.

Les CPV sont lus comme des codes à 8 chiffres (le suffixe « -7 » de contrôle est ignoré) ; le premier code d'un
lot est son CPV principal, les suivants ses CPV secondaires. L'absence de CPV n'est jamais bloquante.
"""
from __future__ import annotations

import html as H
import re
from dataclasses import dataclass, field
from typing import Optional

from ..mpe.html_utils import normaliser_pour_recherche
from ..mpe.modele import Lot
from . import dates

_RX_CPV = re.compile(r"\b(\d{8})(?:-\d)?\b")
_RX_LOT_LIBRE = re.compile(r"Lot\s*=\s*(\d+)\s*/\s*Intitul[ée]?\s*=\s*(.*?)(?=\s*/|\n)(.*?)(?=\n\s*Lot\s*=|\Z)", re.S | re.I)
_RX_LOT_COURT = re.compile(r"^Lot\s*(\d+)\s*:\s*(.+)$", re.I)
_RX_LOT_BOAMP = re.compile(r"^Lot\(s\)\s*(\d+)\s+(.+)$", re.I)
_RX_LOT_PREFIXE = re.compile(r"^\s*lot\s*(?:n[°º]?\s*)?(\d+)\s*[:\-–.]?\s*", re.I)


@dataclass
class AvisAchatpublic:
    format: str = "inconnu"                      # national | boamp | libre | court | texte | binaire
    lots: list[Lot] = field(default_factory=list)
    cpv: list[str] = field(default_factory=list)     # CPV principal (+ secondaires) de la consultation
    intitule: Optional[str] = None
    description: Optional[str] = None
    acheteur: Optional[str] = None
    siret: Optional[str] = None
    ville: Optional[str] = None
    code_postal: Optional[str] = None
    lieu_execution: Optional[str] = None
    date_limite: Optional[str] = None
    date_envoi: Optional[str] = None
    mots_cles: Optional[str] = None
    rectificatif: bool = False                   # « Informations rectificatives » / « rectificatif » dans le texte
    texte_rectificatif: Optional[str] = None
    marche_alloti: Optional[bool] = None
    champs: dict = field(default_factory=dict)   # autres « Libellé : valeur » (tronqués)


def _lignes(html: str) -> list[str]:
    t = re.sub(r"<br\s*/?>|</?(?:div|p|tr|td|table|h\d|li|ul)[^>]*>|<RC/>", "\n", html, flags=re.I)
    t = re.sub(r"</?(?:b|strong)[^>]*>", " ", t, flags=re.I)     # libellés en gras suivis de leur valeur sur la même ligne
    t = re.sub(r"<script.*?</script>|<style.*?</style>", "", t, flags=re.S | re.I)
    t = H.unescape(re.sub(r"<[^>]+>", " ", t))
    return [re.sub(r"\s+", " ", l).strip() for l in t.split("\n") if l.strip()]


def _numero_intitule(brut: str) -> tuple[Optional[int], str]:
    t = " ".join(brut.split())
    m = _RX_LOT_PREFIXE.match(t)
    if m and t[m.end():].strip():
        return int(m.group(1)), t[m.end():].strip(" -:–")
    return None, t


def parser_avis(html: str) -> AvisAchatpublic:
    a = AvisAchatpublic()
    if not html or html.lstrip().startswith("%PDF") or "\x00" in html[:4000] or (len(html) > 200_000 and "<" not in html[:2000]):
        a.format = "binaire"
        return a
    lignes = _lignes(html)
    if not lignes or all(len(l) < 3 for l in lignes):
        a.format = "binaire" if len(html) > 50_000 else "texte"
        return a
    texte_total = "\n".join(lignes)
    a.rectificatif = bool(re.search(r"rectificati", texte_total, re.I))
    if a.rectificatif:
        m = re.search(r"(Informations rectificatives.*?)(?:\n\s*Date d'envoi|\Z)", texte_total, re.S | re.I)
        a.texte_rectificatif = (m.group(1) if m else texte_total)[:1500]

    # ---- format national : « Libellé : valeur » ligne à ligne, lots dans « Section 5 » -----------------------------
    if "Description du lot" in texte_total or re.search(r"Section \d\s*:", texte_total):
        a.format = "national"
        lot: Optional[Lot] = None
        for l in lignes:
            if ":" not in l:
                continue
            k, _, v = l.partition(":")
            k, v = k.strip(), v.strip()
            kn = normaliser_pour_recherche(k)
            if kn == "description du lot":
                num, intit = _numero_intitule(v)
                lot = Lot(numero=num, intitule=intit or v)
                a.lots.append(lot)
            elif lot is not None and kn.startswith("code cpv principal"):
                lot.cpv = list(dict.fromkeys(_RX_CPV.findall(v) + lot.cpv))
            elif lot is not None and kn.startswith(("code cpv secondaire", "codes cpv secondaire", "cpv secondaire")):
                lot.cpv = list(dict.fromkeys(lot.cpv + _RX_CPV.findall(v)))
            elif lot is not None and kn.startswith("lieu d'execution du lot"):
                lot.lieu = v or None
            elif lot is not None and kn.startswith("estimation de la valeur"):
                lot.estimation = v or None
            elif lot is not None and kn.startswith("numero du lot") and v.isdigit():
                lot.numero = int(v)
            elif lot is not None and kn.startswith(("description succincte du lot", "intitule du lot")):
                lot.description = v or None
            elif lot is not None and kn.startswith("date limite") and "lot" in kn:
                lot.date_limite = dates.depuis_texte(v)
            elif kn.startswith("descripteur principal") or kn.startswith("code cpv principal"):
                a.cpv = list(dict.fromkeys(a.cpv + _RX_CPV.findall(v)))
            elif kn.startswith(("descripteur supplementaire", "code cpv secondaire", "codes cpv secondaire")):
                a.cpv = list(dict.fromkeys(a.cpv + _RX_CPV.findall(v)))
            elif kn == "intitule du marche":
                a.intitule = v
            elif kn.startswith("description succincte du marche"):
                a.description = v
            elif kn == "nom complet de l'acheteur":
                a.acheteur = v
            elif kn.startswith("n° national d'identification") or kn.startswith("no national d'identification") or kn == "n national d'identification":
                a.siret = re.sub(r"\D", "", v) or None
            elif kn == "ville":
                a.ville = v
            elif kn == "code postal":
                a.code_postal = v
            elif kn.startswith("lieu principal d'execution"):
                a.lieu_execution = v
            elif kn.startswith("date et heure limite") or kn.startswith("date limite de reception"):
                a.date_limite = dates.depuis_texte(v) or a.date_limite
            elif kn.startswith("date d'envoi du present avis"):
                a.date_envoi = dates.depuis_texte(v)
            elif kn.startswith("mots cles"):
                a.mots_cles = v
            elif kn == "marche alloti":
                a.marche_alloti = v.lower().startswith("oui")
            elif len(k) < 80 and k not in a.champs:
                a.champs[k] = v[:200]
        return a

    # ---- format libre acheteur : « Lot = N / Intitule = … / … / CPV : … » -------------------------------------------
    if re.search(r"Lot\s*=\s*\d+\s*/\s*Intitul", texte_total, re.I):
        a.format = "libre"
        for m in _RX_LOT_LIBRE.finditer(texte_total):
            lot = Lot(numero=int(m.group(1)), intitule=m.group(2).strip())
            mc = re.search(r"CPV\s*:\s*([\d\-\s/;,]+)", m.group(3), re.I)
            if mc:
                lot.cpv = list(dict.fromkeys(_RX_CPV.findall(mc.group(1))))
            a.lots.append(lot)
    # ---- BOAMP ancien : « Lot(s) 1 Gros Oeuvre » ----------------------------------------------------------------------
    elif any(_RX_LOT_BOAMP.match(l) for l in lignes):
        a.format = "boamp"
        for l in lignes:
            m = _RX_LOT_BOAMP.match(l)
            if m:
                a.lots.append(Lot(numero=int(m.group(1)), intitule=m.group(2).strip()))
    # ---- court : « Lot 2: LOT 02 : CARRELAGES … » ---------------------------------------------------------------------
    elif any(_RX_LOT_COURT.match(l) for l in lignes):
        a.format = "court"
        for l in lignes:
            m = _RX_LOT_COURT.match(l)
            if m:
                num, intit = _numero_intitule(m.group(2))
                a.lots.append(Lot(numero=int(m.group(1)), intitule=intit or m.group(2).strip()))
    else:
        a.format = "texte"

    for l in lignes:                      # champs génériques des formats non nationaux
        if ":" in l:
            k, _, v = l.partition(":")
            kn = normaliser_pour_recherche(k.strip())
            if kn.startswith("objet du marche") and not a.intitule:
                a.intitule = v.strip()
            elif kn.startswith("mots cles") and not a.mots_cles:
                a.mots_cles = v.strip()
            elif kn.startswith("date limite de reception") and not a.date_limite:
                a.date_limite = dates.depuis_texte(v)
            elif kn.startswith("lieu d'execution") and not a.lieu_execution:
                a.lieu_execution = v.strip()[:200]
    return a


def rapprocher_lots(lots_fiche: list[Lot], lots_avis: list[Lot]) -> int:
    """Complète les lots de la fiche (référence : numéro + intitulé) avec les CPV / lieu / estimation / description
    lus dans l'avis. Rapprochement par numéro quand les deux numérotations coïncident, sinon par intitulé
    normalisé (inclusion dans un sens ou l'autre). Renvoie le nombre de lots complétés."""
    if not lots_fiche or not lots_avis:
        return 0
    n = 0
    par_numero = {l.numero: l for l in lots_avis if l.numero is not None}
    par_intitule = [(normaliser_pour_recherche(l.intitule), l) for l in lots_avis if l.intitule]
    utilises: set[int] = set()

    def _correspond(lf: Lot) -> Optional[Lot]:
        ni = normaliser_pour_recherche(lf.intitule or "")
        cand = par_numero.get(lf.numero)
        if cand is not None and id(cand) not in utilises:
            nc = normaliser_pour_recherche(cand.intitule or "")
            if not ni or not nc or ni in nc or nc in ni or _jaccard(ni, nc) >= 0.5:
                return cand
        for nc, la in par_intitule:
            if id(la) in utilises or not ni or not nc:
                continue
            if ni == nc or ni in nc or nc in ni or _jaccard(ni, nc) >= 0.6:
                return la
        return None

    paires: list[tuple[Lot, Lot]] = []
    for lf in lots_fiche:
        la = _correspond(lf)
        if la is not None:
            utilises.add(id(la))
            paires.append((lf, la))
    # repli : numérotations cohérentes (majorité des paires à numéro identique) → les lots restants sont appariés
    # par numéro (intitulés trop différents, ex. « Gros-uvre » / « GROS-OEUVRE » après perte d'un caractère)
    if paires and sum(1 for lf, la in paires if lf.numero == la.numero) * 2 >= len(paires):
        for lf in lots_fiche:
            if any(lf is p[0] for p in paires):
                continue
            la = par_numero.get(lf.numero)
            if la is not None and id(la) not in utilises:
                utilises.add(id(la))
                paires.append((lf, la))
    for lf, la in paires:
        if la.cpv:
            lf.cpv = list(dict.fromkeys(lf.cpv + la.cpv))
        lf.lieu = lf.lieu or la.lieu
        lf.estimation = lf.estimation or la.estimation
        lf.description = lf.description or la.description
        lf.date_limite = lf.date_limite or la.date_limite
        n += 1
    return n


def _jaccard(a: str, b: str) -> float:
    sa, sb = set(re.findall(r"[a-z0-9]{3,}", a)), set(re.findall(r"[a-z0-9]{3,}", b))
    return len(sa & sb) / len(sa | sb) if sa and sb else 0.0
