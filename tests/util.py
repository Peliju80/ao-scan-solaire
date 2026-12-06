"""Accès aux fixtures (captures de l'audit Ain, 18/09/2026, données personnelles masquées)."""
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"


def lire(nom: str, binaire: bool = False):
    p = FIXTURES / nom
    return p.read_bytes() if binaire else p.read_text(encoding="utf-8")
