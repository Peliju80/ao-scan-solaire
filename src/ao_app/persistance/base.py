"""Ouverture de la base pour l'application : schéma du moteur (inchangé) + WAL + migrations additives.

Une connexion par thread (le thread de campagne et chaque requête Web ouvrent la leur) ; le mode WAL, persistant dans
le fichier, permet la lecture pendant l'écriture d'un scan. ``":memory:"`` accepté pour les tests.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from ao_collecte.suivi.base import ouvrir as ouvrir_moteur

from .migrations import migrer


def ouvrir_app(chemin: str | Path, timeout: float = 30.0) -> sqlite3.Connection:
    cnx = ouvrir_moteur(chemin)          # crée le schéma du moteur s'il n'existe pas (CREATE TABLE IF NOT EXISTS)
    if str(chemin) != ":memory:":
        cnx.execute("PRAGMA journal_mode = WAL")
        cnx.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
    migrer(cnx)
    return cnx
