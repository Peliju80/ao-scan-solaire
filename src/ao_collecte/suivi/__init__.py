"""Persistance locale (SQLite) et détection des changements entre deux collectes — multi-plateformes."""
from .suivi import BilanScan, Suivi  # noqa: F401
from .diff import Changement, comparer  # noqa: F401
