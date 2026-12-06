"""« Mes alertes reçues » de l'espace entreprise (``private…/societe/index.php?rub=alertes_recues&page=N``) → ``LigneAlerte``.

Structure observée (audit §20-21, ré-audit lecture seule du 19/09/2026 : 19 pages, 182 lignes) — tableau ``td_G`` de 10 colonnes :

1. Gestion : étoile favori / mémo / corbeille (**liens GET d'écriture** : ``&f=<id>``, ``memo_pop.php``, ``&procedure_trash=<id>`` —
   jamais suivis) ou « Clos » (consultation close) ; pour les lignes « Abonné » : ``alert('Vous devez être abonné…')`` ;
2. Source : ``Gratuit`` + identifiant entier **ou** ``Abonné`` (identifiant ``26-…`` visible seulement dans la loupe) ;
3. Département ; 4. Parution (``jj/mm/aaaa``) ; 5. Organisme (« Accès abonnés » pour un Abonné) ;
6. Objet : lien ``avis_<id>.html?ong=alerte`` (Gratuit) ou ``option_payante.html`` (Abonné) ;
7. Lots : loupe → infobulle ``#loupe_<id>`` « Mots clés ou titre des lots » (mots surlignés par des ``<span>``) ;
8. Type : vide, ``AAPC``, ``RECT``, « Avis de marché Procédure ouverte »… ; 9. Actions : Avis, Dossier, Dépots, Historique,
   Questions, Formulaires (actifs = ``<a href>``, grisés = ``<span style="color: #999999">``) ;
10. Date Fin (``jj/mm/aaaa à HHhMM`` / ``HH:MM`` / ``HH h MM``), en rouge quand elle est dépassée.

Décisions du propriétaire (19/09/2026) : **Source = Abonné → ignorée totalement** (seul un compteur est produit : aucun champ n'est
conservé) ; Source = Gratuit → exploitable ; le lien Dossier est **lu et enregistré, jamais ouvert**.
"""
from __future__ import annotations

import html as H
import re
from dataclasses import dataclass, field
from typing import Optional

from ..mpe.html_utils import texte
from ..mpe.modele import Lot
from .dates import depuis_texte
from .parse_avis import lots_depuis_texte
from .plateforme import PlateformeEmp

_RX_LIGNE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S | re.I)
_RX_TD = re.compile(r'<td class="td_G"[^>]*>(.*?)</td>', re.S | re.I)
_RX_LOUPE = re.compile(r'<div id="loupe_([\w-]+)" class="tooltip">(.*?)</div>', re.S)
_RX_ACTION = re.compile(r'<a href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_RX_GRISE = re.compile(r'<span style="color:\s*(?:grey|#999999)[^"]*">(.*?)</span>', re.S | re.I)
_RX_ID_SOURCE = re.compile(r"</b>\s*</span>\s*<br\s*/?>\s*([\w-]+)", re.S)
_RX_PAGE_SUIVANTE = r"rub=alertes_recues[^'\"]*page={n}\b"
_RX_LOT_INFOBULLE = re.compile(r"-\s*Lot\s*(?:n°\s*)?(\d{1,3})\s*:\s*(.+?)(?=\s*-\s*Lot\s*(?:n°\s*)?\d{1,3}\s*:|\s*\.\.\.Voir annonce|$)", re.S)
_RX_NUM_PREFIXE = re.compile(r"^(?:Lot\s*)?0*(\d{1,3})\s*[-:–]\s*(.+)$", re.I)

SOURCE_GRATUIT = "Gratuit"
SOURCE_ABONNE = "Abonné"


@dataclass
class LigneAlerte:
    id: Optional[str]
    source: str                                 # « Gratuit » / « Abonné » / autre libellé brut
    departement: Optional[str] = None
    parution: Optional[str] = None              # ISO (date)
    organisme: Optional[str] = None
    intitule: Optional[str] = None
    url_avis: Optional[str] = None              # href relatif « avis_<id>.html?ong=alerte »
    type_avis: Optional[str] = None             # « AAPC », « RECT », « Avis de marché Procédure ouverte »…
    date_limite: Optional[str] = None           # ISO
    date_limite_brute: Optional[str] = None
    clos: bool = False                          # « Clos » affiché dans la colonne Gestion
    date_fin_depassee_affichee: bool = False    # date de fin en rouge
    actions: dict[str, str] = field(default_factory=dict)      # libellé → href (Avis, Dossier, Dépots, Historique, Questions, Formulaires)
    actions_grisees: list[str] = field(default_factory=list)
    dossier_uuid: Optional[str] = None          # UUID du lien Dossier (stable, lu dans le href — la page n'est JAMAIS ouverte)
    lots_infobulle: Optional[str] = None        # texte brut de l'infobulle « Mots clés ou titre des lots »
    lots: list[Lot] = field(default_factory=list)              # lots reconnus dans l'infobulle (format « - Lot k : … » seulement)

    @property
    def gratuit(self) -> bool:
        return self.source == SOURCE_GRATUIT

    @property
    def abonne(self) -> bool:
        return self.source == SOURCE_ABONNE

    @property
    def rectificatif(self) -> bool:
        return bool(self.type_avis) and self.type_avis.upper().startswith("RECT")

    @property
    def heberge_emp(self) -> bool:
        """Consultation hébergée sur e-marchespublics : Dossier **ou** Dépôts proposé (actif) — le DCE est sur la plateforme."""
        return any(k in self.actions for k in ("Dossier", "Dépots", "Dépôts", "Depots"))

    @property
    def relais(self) -> bool:
        """Avis natif « Gratuit » relayé (presse / autre portail) : Dossier grisé alors que la consultation est en cours."""
        return self.gratuit and not self.heberge_emp and not self.clos and ("Dossier" in self.actions_grisees)


def _infobulles(html: str) -> dict[str, str]:
    out = {}
    for m in _RX_LOUPE.finditer(html or ""):
        frag = re.search(r"<p>(.*?)</p>", m.group(2), re.S)
        brut = frag.group(1) if frag else m.group(2)
        brut = re.sub(r"</?span[^>]*>", "", brut)             # surlignages : « <span>sol</span>s » → « sols » (sans espace parasite)
        out[m.group(1)] = texte(brut)
    return out


def lots_depuis_infobulle(brut: str | None) -> list[Lot]:
    """« - Lot 1 : Lot 02 : Désamiantage/Démolition- Lot 2 : Lot 03 : Gros oeuvre » → lots (numéro de la plateforme quand il est
    répété dans le libellé, sinon rang) ; « - Lot n° 1: - <adresse> : 1 - Déconstruction » → « Déconstruction ». Un texte sans
    motif « Lot k : » (liste de fournitures, intitulés concaténés) ne produit **aucun** lot : il reste dans ``lots_infobulle``."""
    if not brut:
        return []
    lots: list[Lot] = []
    for m in _RX_LOT_INFOBULLE.finditer(brut):
        rang, brut_lot = int(m.group(1)), m.group(2).strip()
        lieu = None
        # « - <adresse> : <libellé> » (format observé sur certaines lignes) : le libellé est après le dernier « : »
        if brut_lot.startswith("-") and " : " in brut_lot:
            lieu, libelle = [x.strip(" -–:.;") for x in brut_lot.rsplit(" : ", 1)]
        else:
            libelle = brut_lot.strip(" -–:.;")
        mn = _RX_NUM_PREFIXE.match(libelle)
        num, intitule = (int(mn.group(1)), mn.group(2)) if mn else (rang, libelle)
        intitule = " ".join(intitule.split()).strip(" -–:.;")
        if 2 <= len(intitule) <= 200:
            lots.append(Lot(numero=num, intitule=intitule, lieu=lieu or None))
    if not lots:
        # « LOT N° 01 - GROS-OEUVRE LOT N° 02 - ÉTANCHÉITÉ … » : mêmes formats que dans le texte d'un avis (jamais un texte libre)
        lots = lots_depuis_texte(brut)
    return lots


def parser_alertes(html: str) -> list[LigneAlerte]:
    """Toutes les lignes de la page (Gratuit **et** Abonné) : le tri Gratuit / Abonné est fait par l'appelant, qui ne conserve
    des lignes Abonné qu'un compteur."""
    out: list[LigneAlerte] = []
    bulles = _infobulles(html)
    for m in _RX_LIGNE.finditer(html or ""):
        row = m.group(1)
        if 'class="lien_objet"' not in row:
            continue
        tds = _RX_TD.findall(row)
        if len(tds) < 9:
            continue
        src_txt = texte(tds[1])
        source = src_txt.split()[0] if src_txt else "inconnue"
        source = SOURCE_ABONNE if source.lower().startswith("abonn") else source
        mid = _RX_ID_SOURCE.search(tds[1])
        ident = mid.group(1) if mid else None
        if not ident:
            md = re.search(r'id="demo_([\w-]+)"', row)
            ident = md.group(1) if md else None
        actions = {texte(lib): H.unescape(href) for href, lib in _RX_ACTION.findall(tds[8])}
        grisees = [texte(x) for x in _RX_GRISE.findall(tds[8])]
        brut_fin = texte(tds[-1])
        lien_objet = re.search(r'href="([^"]+)"', tds[5])
        l = LigneAlerte(
            id=ident, source=source,
            departement=texte(tds[2]) or None, parution=depuis_texte(texte(tds[3])), organisme=texte(tds[4]) or None,
            intitule=texte(tds[5]) or None, url_avis=H.unescape(lien_objet.group(1)) if lien_objet else None,
            type_avis=texte(tds[7]) or None, date_limite=depuis_texte(brut_fin), date_limite_brute=brut_fin or None,
            clos=bool(re.search(r"<span[^>]*>\s*Clos\s*</span>", tds[0])),
            date_fin_depassee_affichee="#FF0000" in tds[-1].upper(),
            actions=actions, actions_grisees=grisees,
            dossier_uuid=PlateformeEmp.uuid_dossier(actions.get("Dossier")),
            lots_infobulle=bulles.get(ident) if ident else None)
        l.lots = lots_depuis_infobulle(l.lots_infobulle)
        out.append(l)
    return out


def a_page_suivante(html: str, page: int) -> bool:
    return bool(re.search(_RX_PAGE_SUIVANTE.format(n=page + 1), html or ""))


def compteurs(html: str) -> dict:
    """Encadré « Marchés correspondant à votre activité : N consultables gratuitement … N marches disponibles en accès premium »."""
    t = texte(html or "")
    g = re.search(r"(\d+)\s+consultables? gratuitement", t)
    p = re.search(r"(\d+)\s+march[ée]s? disponibles? en acc[èe]s premium", t)
    return {"gratuits_affiches": int(g.group(1)) if g else None, "premium_affiches": int(p.group(1)) if p else None}
