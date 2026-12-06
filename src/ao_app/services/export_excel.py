"""Export Excel (.xlsx) de la vue courante du tableau des appels d'offres (21/09/2026).

Le contenu vient de :meth:`Catalogue.lignes_export` (mêmes filtres, même ordre que l'écran) ; ce module ne fait que la mise en
forme. ``openpyxl`` est importé à la demande : sans lui, :class:`ExportIndisponible` (message neutre pour l'utilisateur).
Aucun secret, identifiant de compte ou donnée technique interne n'est exporté (colonnes fixées par le catalogue).
"""
from __future__ import annotations

import io
import re
from datetime import date

from .catalogue import LIBELLES_ONGLETS, Catalogue, Filtres

LARGEURS = {"Objet": 60, "Acheteur": 30, "Lieu": 24, "Lots pertinents": 40, "Commentaire / note": 40, "URL de l'AO": 50, "Clé AO-SCAN": 26,
            "Doublon possible": 22, "Statut": 18, "Date publication": 14, "Date clôture": 12}
COULEURS_XLSX = {"jaune": "FFF3B0", "rouge": "F8C9C9", "vert": "CDEFD5", "bleu": "CFE0FA"}
MAX_CELLULE = 32000                      # limite Excel : 32 767 caractères par cellule


class ExportIndisponible(RuntimeError):
    pass


def nom_fichier(filtres: Filtres, jour: date | None = None) -> str:
    """``AO-SCAN_<onglet>_<AAAA-MM-JJ>.xlsx`` — onglet en ASCII sans espace (``telecharges``, ``marches_uniques``…)."""
    onglet = filtres.etat if filtres.etat in LIBELLES_ONGLETS else "tous"
    return f"AO-SCAN_{re.sub(r'[^a-z0-9_]', '', onglet)}_{(jour or date.today()).isoformat()}.xlsx"


def _propre(v):
    """Valeur d'une cellule : texte tronqué à la limite Excel, nombres tels quels."""
    if v is None:
        return ""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    return str(v)[:MAX_CELLULE]


def construire_xlsx(catalogue: Catalogue, filtres: Filtres, jour: date | None = None, zone_hors_69: list[str] | None = None) -> tuple[bytes, str]:
    """→ (contenu .xlsx, nom de fichier). Une feuille nommée d'après l'onglet, en-tête figé, filtre automatique, ligne colorée
    selon la couleur de la note."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError as exc:                       # pragma: no cover
        raise ExportIndisponible("export Excel indisponible : bibliothèque openpyxl absente") from exc
    lignes = catalogue.lignes_export(filtres, zone_hors_69=zone_hors_69)
    wb = Workbook()
    ws = wb.active
    ws.title = re.sub(r"[\/*?:\[\]]", "-", LIBELLES_ONGLETS.get(filtres.etat, "AO"))[:31]     # « N/A » → « N-A » (caractères interdits par Excel)
    colonnes = Catalogue.COLONNES_EXPORT
    ws.append([lib for _, lib in colonnes])
    for cellule in ws[1]:
        cellule.font = Font(bold=True)
        cellule.alignment = Alignment(vertical="top", wrap_text=True)
    for l in lignes:
        ws.append([_propre(l.get(cle)) for cle, _ in colonnes])
        fond = COULEURS_XLSX.get(l.get("note_couleur") or "")
        for cellule in ws[ws.max_row]:
            if isinstance(cellule.value, str) and cellule.value.startswith("="):
                cellule.data_type = "s"           # texte saisi par l'utilisateur (note, objet…) : jamais interprété comme formule
            if fond:
                cellule.fill = PatternFill("solid", fgColor=fond)
    for i, (_, lib) in enumerate(colonnes, 1):
        ws.column_dimensions[get_column_letter(i)].width = LARGEURS.get(lib, 16)
    ws.freeze_panes = "A2"
    if lignes:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(colonnes))}{ws.max_row}"
    tampon = io.BytesIO()
    wb.save(tampon)
    return tampon.getvalue(), nom_fichier(filtres, jour)
