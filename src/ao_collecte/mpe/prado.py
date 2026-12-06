"""Rejeu des postbacks PRADO (framework des pages legacy MPE) en HTTP pur.

Une page PRADO porte son état dans ``PRADO_PAGESTATE`` ; toute action (changement de taille de
page, aller à la page N, tri) est un POST sur la même URL contenant tous les champs du formulaire
``main_form`` + ``PRADO_POSTBACK_TARGET`` (identifiant du contrôle déclencheur).

Garde-fou : :func:`verifier_cible_autorisee` refuse tout contrôle qui n'est pas dans la liste
blanche (pagination, tri, « Lancer la recherche »). Les contrôles d'écriture (``saveRecherche``,
``validateButton``, panier, suppression…) ne peuvent donc pas être déclenchés par ce module.
"""
from __future__ import annotations

import html
import re

CIBLES_AUTORISEES = (
    "resultSearch$listePageSizeTop",
    "resultSearch$numPageTop",
    "resultSearch$DefaultButtonTop",
    "AdvancedSearch$lancerRecherche",
)
CIBLES_INTERDITES_MOTIFS = re.compile(
    r"saveRecherche|sauvegarde|rechercheName|validateButton|modifierRecherche|Supression|Suppression|panier|Panier|"
    r"Telechargement|Download|Inscription|envoyer|Viadeo",
    re.I,
)
# Champs du formulaire de recherche qui, renseignés, enregistreraient une recherche/alerte dans un compte :
# un postback « recherche temporaire » ne doit jamais les porter (contrôle sur le corps final du POST).
_CHAMPS_ECRITURE_COMPTE = re.compile(r"sauvegardeRecherche|sauvegardeAlerte|rechercheName", re.I)

_FORM = re.compile(r'<form[^>]*name="main_form"[^>]*>(.*?)</form>', re.S)
_INPUT = re.compile(r"<input\b([^>]*)>", re.I)
_SELECT = re.compile(r"<select\b([^>]*)>(.*?)</select>", re.S | re.I)
_ATTR = lambda a, n: (re.search(rf'{n}="([^"]*)"', a) or [None, None])[1]


class CibleInterdite(Exception):
    pass


def champs_formulaire(page_html: str) -> dict[str, str]:
    """Reconstitue ce qu'un navigateur enverrait : hidden/text (valeur), select (option choisie),
    checkbox/radio cochés. Les boutons submit ne sont pas inclus (ajoutés par le postback)."""
    m = _FORM.search(page_html)
    corps = m.group(1) if m else page_html
    champs: dict[str, str] = {}
    for im in _INPUT.finditer(corps):
        a = im.group(1)
        nom = _ATTR(a, "name")
        if not nom:
            continue
        typ = (_ATTR(a, "type") or "text").lower()
        if typ in ("submit", "button", "image", "file"):
            continue
        if typ in ("checkbox", "radio") and "checked" not in a:
            continue
        valeur = _ATTR(a, "value")
        if valeur is None and typ == "checkbox":
            valeur = "on"   # valeur par défaut d'une case cochée sans attribut value (comportement navigateur) — écart n° 4
        champs[html.unescape(nom)] = html.unescape(valeur or "")
    for sm in _SELECT.finditer(corps):
        nom = _ATTR(sm.group(1), "name")
        if not nom:
            continue
        opts = sm.group(2)
        choisi = re.search(r'<option[^>]*selected[^>]*value="([^"]*)"', opts) or \
            re.search(r'<option[^>]*value="([^"]*)"[^>]*selected', opts) or \
            re.search(r'<option[^>]*value="([^"]*)"', opts)
        champs[html.unescape(nom)] = html.unescape(choisi.group(1)) if choisi else ""
    return champs


def verifier_cible_autorisee(cible: str) -> None:
    if CIBLES_INTERDITES_MOTIFS.search(cible) or not any(cible.endswith(c) for c in CIBLES_AUTORISEES):
        raise CibleInterdite(f"contrôle PRADO non autorisé : {cible}")


def charge_postback(page_html: str, cible: str, valeurs: dict[str, str] | None = None) -> dict[str, str]:
    """Construit le corps du POST pour déclencher ``cible`` (UniqueID PRADO, ex.
    ``ctl0$CONTENU_PAGE$resultSearch$DefaultButtonTop``) après application de ``valeurs``."""
    verifier_cible_autorisee(cible)
    champs = champs_formulaire(page_html)
    if "PRADO_PAGESTATE" not in champs:
        raise ValueError("PRADO_PAGESTATE introuvable : page inattendue")
    for k, v in (valeurs or {}).items():
        if CIBLES_INTERDITES_MOTIFS.search(k):
            raise CibleInterdite(f"champ interdit dans le postback : {k}")
        champs[k] = v
    champs["PRADO_POSTBACK_TARGET"] = cible
    champs["PRADO_POSTBACK_PARAMETER"] = ""
    for k, v in champs.items():
        if _CHAMPS_ECRITURE_COMPTE.search(k) and v.strip():
            raise CibleInterdite(f"champ de sauvegarde renseigné dans le formulaire ({k}) : postback refusé")
    return champs
