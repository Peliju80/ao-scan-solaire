"""Petits utilitaires HTML (bibliothèque standard uniquement)."""
from __future__ import annotations

import html
import re
import unicodedata

_BALISES = re.compile(r"<script.*?</script>|<style.*?</style>|<!--.*?-->|<[^>]+>", re.S)
_ESPACES = re.compile(r"\s+")


def texte(fragment: str | None) -> str:
    """Supprime balises, scripts, commentaires ; décode les entités ; normalise les espaces."""
    if not fragment:
        return ""
    return _ESPACES.sub(" ", html.unescape(_BALISES.sub(" ", fragment))).strip()


def sans_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def normaliser_pour_recherche(s: str) -> str:
    """Minuscules, sans accents, espaces normalisés — pour les comparaisons de mots-clés."""
    return _ESPACES.sub(" ", sans_accents(s).lower()).strip()
