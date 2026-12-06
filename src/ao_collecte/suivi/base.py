"""Base SQLite locale (développement) — schéma multi-plateformes.

Tables
- ``plateformes``    : plateformes connues (ain, place…).
- ``scans``          : une ligne par exécution de collecte (plateforme, dates, profil, statistiques, bilan).
- ``consultations``  : état courant par clé stable ``<plateforme>:<id>:<org>`` (première détection, dernière
                       observation, état actif/clôturée/disparue, dernier instantané complet, profil).
- ``versions``       : instantané complet à chaque changement (v1 = première détection) — historique.
- ``changements``    : détail champ par champ entre deux versions (valeur avant / après, JSON).
- ``observations``   : statut attribué à chaque consultation à chaque scan (NOUVEAU, IDENTIQUE, MODIFIE,
                       CLOTURE, DISPARU, REAPPARU) — trace complète de la vie d'un AO.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS plateformes (
    code        TEXT PRIMARY KEY,
    nom         TEXT,
    base_url    TEXT
);

CREATE TABLE IF NOT EXISTS scans (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    plateforme      TEXT NOT NULL REFERENCES plateformes(code),
    collecte_le     TEXT NOT NULL,          -- ISO 8601 (début de la collecte)
    enregistre_le   TEXT NOT NULL,          -- ISO 8601 (écriture en base)
    rss_genere_le   TEXT,
    profil          TEXT,                   -- code du profil métier appliqué (NULL = aucun)
    liste_complete  INTEGER NOT NULL,       -- 1 si la liste des consultations actives a été lue sans erreur
    stats_json      TEXT,
    erreurs_json    TEXT,
    nb_nouveau      INTEGER DEFAULT 0,
    nb_identique    INTEGER DEFAULT 0,
    nb_modifie      INTEGER DEFAULT 0,
    nb_cloture      INTEGER DEFAULT 0,
    nb_disparu      INTEGER DEFAULT 0,
    nb_reapparu     INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS consultations (
    cle                     TEXT PRIMARY KEY,   -- "<plateforme>:<id>:<org>"
    plateforme              TEXT NOT NULL REFERENCES plateformes(code),
    id_plateforme           TEXT NOT NULL,
    org                     TEXT,
    reference               TEXT,
    intitule                TEXT,
    organisme               TEXT,
    date_limite             TEXT,               -- dernière valeur connue (ISO)
    url_fiche               TEXT,
    etat                    TEXT NOT NULL,      -- 'active' | 'cloturee' | 'disparue'
    etat_depuis             TEXT NOT NULL,
    premiere_detection_le   TEXT NOT NULL,
    derniere_observation_le TEXT NOT NULL,      -- dernier scan où la consultation était présente (liste ou RSS)
    version_courante        INTEGER NOT NULL,
    sources_json            TEXT,               -- sources de la dernière observation
    profil_code             TEXT,               -- profil métier ayant provoqué la correspondance (NULL sinon)
    profil_correspond       INTEGER DEFAULT 0,
    profil_detail_json      TEXT,
    donnees_json            TEXT NOT NULL       -- dernier instantané complet (Consultation.to_dict)
);
CREATE INDEX IF NOT EXISTS ix_consultations_plateforme_etat ON consultations(plateforme, etat);
CREATE INDEX IF NOT EXISTS ix_consultations_date_limite ON consultations(date_limite);

CREATE TABLE IF NOT EXISTS versions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    cle             TEXT NOT NULL REFERENCES consultations(cle),
    version         INTEGER NOT NULL,
    scan_id         INTEGER NOT NULL REFERENCES scans(id),
    observe_le      TEXT NOT NULL,
    empreinte       TEXT,
    empreinte_fiche TEXT,
    sources_json    TEXT,
    donnees_json    TEXT NOT NULL,
    UNIQUE(cle, version)
);

CREATE TABLE IF NOT EXISTS changements (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    cle             TEXT NOT NULL REFERENCES consultations(cle),
    scan_id         INTEGER NOT NULL REFERENCES scans(id),
    version_avant   INTEGER NOT NULL,
    version_apres   INTEGER NOT NULL,
    champ           TEXT NOT NULL,
    avant_json      TEXT,
    apres_json      TEXT,
    detail_json     TEXT,                       -- ex. lots ajoutés / retirés
    detecte_le      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_changements_cle ON changements(cle);

CREATE TABLE IF NOT EXISTS observations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    cle         TEXT NOT NULL REFERENCES consultations(cle),
    scan_id     INTEGER NOT NULL REFERENCES scans(id),
    statut      TEXT NOT NULL,                  -- NOUVEAU | IDENTIQUE | MODIFIE | CLOTURE | DISPARU | REAPPARU
    version     INTEGER,
    present     INTEGER NOT NULL,               -- 1 si vue dans ce scan (liste ou RSS)
    actif       INTEGER NOT NULL,               -- 1 si présente dans la liste des consultations actives
    detail      TEXT,
    observe_le  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_observations_cle ON observations(cle);
CREATE INDEX IF NOT EXISTS ix_observations_scan ON observations(scan_id);
"""


def ouvrir(chemin: str | Path) -> sqlite3.Connection:
    """Ouvre (et crée si besoin) la base ; ``":memory:"`` accepté pour les tests."""
    if str(chemin) != ":memory:":
        Path(chemin).parent.mkdir(parents=True, exist_ok=True)
    cnx = sqlite3.connect(str(chemin))
    cnx.row_factory = sqlite3.Row
    cnx.execute("PRAGMA foreign_keys = ON")
    cnx.executescript(SCHEMA)
    return cnx
