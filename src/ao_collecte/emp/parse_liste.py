"""Cartes de résultats de la recherche publique (page région ou fragment ``view`` de la réponse JSON) → ``CarteEmp``.

Ce que la carte **restitue** (audit §26) : identifiant (segment de l'URL), titre complet, acheteur, lieu (CP + ville de
l'acheteur / département pour un relayé), « Travaux - Procédure Adaptée », date et heure limite, lien « Rectificatif »,
liens RC / Dossier / Questions grisés (``a-muted``), lien « Accéder au site acheteur ». Elle ne restitue **ni** l'objet,
**ni** la référence, **ni** les lots, **ni** les CPV, **ni** d'extrait du mot trouvé.
"""
from __future__ import annotations

import html as H
import re
from dataclasses import dataclass, field
from typing import Optional

from ..mpe.html_utils import texte
from .dates import depuis_texte
from .plateforme import PlateformeEmp

_RX_CARTE = re.compile(r'<div class="box">(.*?)<div class="box-footer">(.*?)</div>\s*</div>\s*</div>', re.S)
_PROCEDURES = {
    "procédure adaptée": "MAPA", "appel d'offres ouvert": "AOO", "appel d'offres restreint": "AOR",
    "procédure négociée": "PN", "procédure concurrentielle avec négociation": "PCN", "dialogue compétitif": "DC",
    "sourcing": "SOURCING", "autre": "AUTRE",
}


@dataclass
class CarteEmp:
    id: str
    url: str                                   # href relatif « /appel-offre/<région>/<dép>/<commune>/<id>/<acheteur> »
    natif: bool
    intitule: Optional[str] = None
    organisme: Optional[str] = None
    site_acheteur: Optional[str] = None
    lieu_libelle: Optional[str] = None
    categorie: Optional[str] = None            # Travaux / Services / Fournitures
    procedure_libelle: Optional[str] = None
    procedure: Optional[str] = None            # sigle
    date_limite: Optional[str] = None          # ISO
    date_limite_brute: Optional[str] = None
    url_rectificatif: Optional[str] = None     # lien « Rectificatif » (avis rectificatif = autre identifiant)
    liens_grises: list[str] = field(default_factory=list)   # RC / Dossier / Questions indisponibles (a-muted)
    onglets: list[str] = field(default_factory=list)


def parser_cartes(html: str) -> list[CarteEmp]:
    out: list[CarteEmp] = []
    for m in _RX_CARTE.finditer(html or ""):
        corps, pied = m.group(1), m.group(2)
        u = re.search(r'href=["\']?(/appel-offre/[^\s>#"\']+)', pied)
        if not u:
            continue
        url = H.unescape(u.group(1))
        seg = url.rstrip("/").split("/")
        ident = seg[-2] if re.fullmatch(r"\d+", seg[-2]) else seg[-1]
        t = re.search(r'texttruncate noselect"[^>]*>(.*?)</div>', corps, re.S)
        o = re.search(r'box-body-top">\s*<span>(.*?)</span>', corps, re.S)
        s = re.search(r'body-top-action">\s*<a href="([^"]+)"', corps)
        l = re.search(r'fa-map-marker-alt"[^>]*></i>(.*?)</p>', corps, re.S)
        n = re.search(r'fa-file-alt"></i>(.*?)</p>', corps, re.S)
        dl = re.search(r'Date limite[^<]*<span class="pink">(.*?)</span>', corps, re.S)
        cat, proc_lib, proc = None, None, None
        if n:
            nat = texte(n.group(1))
            if " - " in nat:
                cat, proc_lib = [x.strip() for x in nat.split(" - ", 1)]
            else:
                cat = nat or None
            if proc_lib:
                proc = _PROCEDURES.get(proc_lib.lower())
        r = re.search(r'class="footer-form-a footer-rectif"\s+href="([^"]+)"', pied)
        grises = [texte(x) for x in re.findall(r'<a\s+class="a-muted"\s*>(.*?)</a>', pied, re.S)]
        onglets = [texte(x) for x in re.findall(r'</i>&nbsp;\s*([^<]{1,20}?)\s*</a>', pied)]
        brut = texte(dl.group(1)) if dl else None
        out.append(CarteEmp(
            id=ident, url=url, natif=PlateformeEmp.est_natif(ident),
            intitule=texte(t.group(1)) if t else None, organisme=texte(o.group(1)) if o else None,
            site_acheteur=H.unescape(s.group(1)) if s else None, lieu_libelle=texte(l.group(1)) if l else None,
            categorie=cat, procedure_libelle=proc_lib, procedure=proc,
            date_limite=depuis_texte(brut), date_limite_brute=brut,
            url_rectificatif=H.unescape(r.group(1)) if r else None, liens_grises=grises, onglets=onglets))
    return out


def csrf_depuis_page(html: str) -> Optional[str]:
    m = re.search(r'data-csrf="([^"]+)"', html or "")
    return m.group(1) if m else None


def nb_resultats_depuis_page(html: str) -> Optional[int]:
    m = re.search(r'result-number[^>]*>\s*([\d\s]+)<', html or "")
    return int(re.sub(r"\D", "", m.group(1))) if m else None
