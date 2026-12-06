"""Abstraction d'un fournisseur d'analyse IA — **aucune implémentation active**.

Une implémentation future (OpenAI / Anthropic / Gemini / autre) devra :
- s'enregistrer dans ``FOURNISSEURS`` sous un nom ;
- lire sa clé dans ``.env`` (``AO_IA_*``) au moment de l'appel seulement ;
- ne recevoir que le rapport nettoyé (jamais la base, jamais ``.env``, jamais une page brute) ;
- être appelée uniquement par la route d'analyse explicite, jamais par un scan.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class AnalyseIA:
    fournisseur: str
    modele: str
    resume: str
    hypotheses: list[str] = field(default_factory=list)
    verifications_suggerees: list[str] = field(default_factory=list)
    tokens_entree: int | None = None
    tokens_sortie: int | None = None


class FournisseurIA(Protocol):
    nom: str

    def analyser(self, rapport_nettoye: dict, question: str) -> AnalyseIA: ...


FOURNISSEURS: dict[str, FournisseurIA] = {}     # vide en V1 : aucun fournisseur, aucun appel


def fournisseur_actif() -> FournisseurIA | None:
    """Aucun fournisseur configuré dans cette version → ``None`` (le bouton reste inactif)."""
    return None
