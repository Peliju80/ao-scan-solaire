"""Emplacement réservé à l'agent IA de diagnostic.

Principe (validé le 19/09/2026) : SCAN NORMAL = 0 appel IA. Diagnostic classique = 0 appel IA. Une analyse IA ne sera
possible que sur clic explicite ([ANALYSER AVEC L'IA]) et uniquement sur un rapport **nettoyé** (`services.diagnostic.rapport`).
Aucun fournisseur (OpenAI, Anthropic, Gemini…) n'est implémenté ni configuré dans cette version ; aucune clé n'est lue.
Ce paquet ne doit jamais être importé par l'orchestrateur, les connecteurs ou le suivi (test d'isolation)."""
from .fournisseur import AnalyseIA, FournisseurIA, FOURNISSEURS, fournisseur_actif

__all__ = ["AnalyseIA", "FournisseurIA", "FOURNISSEURS", "fournisseur_actif"]
