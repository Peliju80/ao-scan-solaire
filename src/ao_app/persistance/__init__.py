"""Persistance de l'application : ouverture de la base de suivi (WAL) et migrations **additives** versionnées.

Le schéma du moteur (`ao_collecte.suivi.base`, 6 tables) n'est jamais modifié ni recréé : les tables et colonnes de
l'application sont ajoutées à côté (``PRAGMA user_version``). La base **centrale** (``central.py`` : entreprises, utilisateurs,
comptes de plateformes chiffrés) est un fichier distinct, non branché sur le fonctionnement courant (phase 2)."""
from .base import ouvrir_app
from .central import VERSION_CENTRAL, migrer_central, ouvrir_central
from .migrations import VERSION_SCHEMA, migrer, rattacher_scans_orphelins

__all__ = ["ouvrir_app", "migrer", "VERSION_SCHEMA", "rattacher_scans_orphelins", "ouvrir_central", "migrer_central", "VERSION_CENTRAL"]
