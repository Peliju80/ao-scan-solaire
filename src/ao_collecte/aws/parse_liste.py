"""Élément JSON de ``searchConsultations`` → :class:`ElementAws` (champs nécessaires seulement).

Champs lus (audit §3.4) : ``referenceAWS`` (identifiant stable), ``uuid`` (secours), ``refAcheteur``, ``objet``, ``acheteurNom``,
``datePub``, ``dateExp`` (UTC), ``rectifie``, ``annule``, ``lots[] {numero, libelle, uuid}``, ``urlAnnonce`` (avis public — la seule URL
suivie), ``urlRC`` / ``urlDCE`` / ``urlCorres`` / ``urlDemat`` (conservées comme métadonnées, **jamais appelées**), ``diffusion``.
Le bloc ``fournisseurs`` (trace des retraits/dépôts de l'entreprise du compte) n'est **pas** lu.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .dates import date_seule, depuis_utc

_TIRETS = str.maketrans({"–": "-", "—": "-", "‒": "-", " ": " "})


def normaliser_libelle(s: str | None) -> str:
    """Espaces normalisés, tirets typographiques (– —) → « - » : la liste JSON et l'avis HTML diffèrent parfois sur ce seul point
    (observé le 19/09/2026 : « Serrurerie – Menuiseries » / « Serrurerie - Menuiseries »), ce qui créerait de faux MODIFIE."""
    return " ".join(str(s or "").translate(_TIRETS).split())


@dataclass
class LotListe:
    numero: Optional[int]
    numero_brut: Optional[str]
    libelle: str
    uuid: Optional[str] = None


@dataclass
class ElementAws:
    reference_aws: str
    uuid: Optional[str] = None
    ref_acheteur: Optional[str] = None
    objet: Optional[str] = None
    acheteur: Optional[str] = None
    date_publication: Optional[str] = None      # ISO date
    date_limite: Optional[str] = None           # ISO Europe/Paris
    date_limite_brute: Optional[str] = None     # valeur UTC telle que reçue (signature de liste)
    rectifie: Optional[str] = None              # ISO date
    annule: Optional[str] = None                # ISO date
    lots: list[LotListe] = field(default_factory=list)
    url_avis: Optional[str] = None
    url_rc: Optional[str] = None
    url_dce: Optional[str] = None
    url_corres: Optional[str] = None
    url_demat: Optional[str] = None
    demat_source: Optional[str] = None
    diffusion: Optional[str] = None

    def signature_liste(self) -> dict:
        """Ce que la liste permet de surveiller sans ouvrir l'avis (audit §16) : date limite, objet, référence, lots, rectifie, annule."""
        return {"dateExp": self.date_limite_brute, "objet": " ".join((self.objet or "").split()), "refAcheteur": self.ref_acheteur,
                "rectifie": self.rectifie, "annule": self.annule,
                "lots": sorted([(l.numero_brut or ""), " ".join(l.libelle.split())] for l in self.lots)}      # listes : stable après JSON


def _num(v) -> Optional[int]:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def parser_element(e: dict) -> Optional[ElementAws]:
    ref = (e.get("referenceAWS") or "").strip()
    if not ref:
        return None
    lots = []
    for l in e.get("lots") or []:
        lib = normaliser_libelle(l.get("libelle"))
        if not lib and l.get("numero") is None:
            continue
        lots.append(LotListe(numero=_num(l.get("numero")), numero_brut=(str(l.get("numero")).strip() if l.get("numero") is not None else None),
                             libelle=lib, uuid=l.get("uuid")))
    return ElementAws(
        reference_aws=ref, uuid=e.get("uuid"), ref_acheteur=(e.get("refAcheteur") or None),
        objet=normaliser_libelle(e.get("objet")) or None, acheteur=(e.get("acheteurNom") or "").strip() or None,
        date_publication=depuis_utc(e.get("datePub")), date_limite=depuis_utc(e.get("dateExp")), date_limite_brute=e.get("dateExp"),
        rectifie=date_seule(e.get("rectifie")), annule=date_seule(e.get("annule")), lots=lots,
        url_avis=e.get("urlAnnonce") or e.get("urlAvis") or None, url_rc=e.get("urlRC"), url_dce=e.get("urlDCE"),
        url_corres=e.get("urlCorres"), url_demat=e.get("urlDemat"), demat_source=e.get("urlDematSource"), diffusion=e.get("diffusion"))
