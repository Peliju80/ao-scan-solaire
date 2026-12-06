"""Base **centrale** de l'application multi-entreprise (``donnees/central.sqlite``) — fondation de la phase 2 (19/09/2026).

Distincte des bases métier (une par entreprise, ``donnees/entreprises/<id>/ao.sqlite`` — **non créées ni migrées** à ce stade :
la base de développement ``donnees/ao.sqlite`` reste seule et inchangée). Elle ne contient que ce qui est réellement central :

- ``entreprises``          : 2 à 3 artisans au plus ; pas d'organisation N-N ;
- ``utilisateurs``         : un compte = une entreprise (``entreprise_id``), rôle ``admin_site`` | ``gerant`` | ``membre``, hachage scrypt
                             (mêmes fonctions que :mod:`ao_app.services.auth`) ; **aucune copie automatique** du compte existant de
                             ``ao.sqlite`` (préparée par ``services.entreprises.importer_utilisateur``, exécutée seulement sur demande) ;
- ``comptes_plateformes``  : identifiants AWS Solutions / e-marchespublics **chiffrés** par le coffre (:mod:`ao_app.services.coffre`),
                             un compte par (entreprise, plateforme). Aucun secret en clair, jamais la clé.

Migrations versionnées (``PRAGMA user_version``), additives, idempotentes (``IF NOT EXISTS``), appliquées dans une transaction.
La file de campagnes (worker) n'appartient pas à cette phase.

v2 (22/09/2026, multi-entreprise étape 1) : ``entreprises.profil_code`` = code du profil métier (``profils/metiers/<code>.json``) de
l'entreprise. **NULL = comportement historique** (premier profil du dossier, comme avant) : l'entreprise 1 existante reste à NULL, aucune
ligne n'est modifiée par la migration. Résolution centralisée : :func:`ao_app.services.profils.pour_entreprise`.

v3 (22/09/2026, multi-entreprise étape 2) : ``entreprises.base_metier`` = chemin de la base métier SQLite de l'entreprise (relatif à la
racine du projet, ex. ``donnees/entreprises/2/ao.sqlite``, ou absolu). **NULL = comportement historique** : ``Config.db``
(``donnees/ao.sqlite``), inchangé pour l'entreprise 1. Résolution centralisée : :mod:`ao_app.services.espaces`.

Rien de l'application courante (routes, orchestrateur, CLI) ne dépend de cette base : elle n'est ouverte que par les services qui la
demandent explicitement.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

VERSION_CENTRAL = 3
ROLES = ("admin_site", "gerant", "membre")
PLATEFORMES_A_COMPTE = ("aws", "emp")

_V1 = """
CREATE TABLE IF NOT EXISTS entreprises (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    nom      TEXT NOT NULL UNIQUE,
    actif    INTEGER NOT NULL DEFAULT 1,
    cree_le  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS utilisateurs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    entreprise_id    INTEGER NOT NULL REFERENCES entreprises(id),
    email            TEXT NOT NULL UNIQUE,
    mdp_hash         TEXT NOT NULL,              -- scrypt$n$r$p$sel_hex$hash_hex (jamais le mot de passe)
    role             TEXT NOT NULL CHECK (role IN ('admin_site', 'gerant', 'membre')),
    actif            INTEGER NOT NULL DEFAULT 1,
    cree_le          TEXT NOT NULL,
    dernier_acces_le TEXT
);
CREATE INDEX IF NOT EXISTS ix_utilisateurs_entreprise ON utilisateurs(entreprise_id);

CREATE TABLE IF NOT EXISTS comptes_plateformes (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    entreprise_id               INTEGER NOT NULL REFERENCES entreprises(id),
    plateforme                  TEXT NOT NULL CHECK (plateforme IN ('aws', 'emp')),
    login_chiffre               BLOB NOT NULL,   -- jeton Fernet du JSON {e, p, t:'login', v}
    mdp_chiffre                 BLOB NOT NULL,   -- jeton Fernet du JSON {e, p, t:'mdp', v}
    login_masque                TEXT NOT NULL,   -- affichage sans déchiffrement (j***@e***.fr)
    version_cle                 INTEGER NOT NULL DEFAULT 1,
    cree_le                     TEXT NOT NULL,
    modifie_le                  TEXT NOT NULL,
    modifie_par_utilisateur_id  INTEGER REFERENCES utilisateurs(id),
    dernier_test_le             TEXT,
    dernier_test_resultat       TEXT,            -- ok | refuse | captcha | erreur_reseau | erreur (jamais de détail secret)
    UNIQUE(entreprise_id, plateforme)
);
"""


def _executer_script(cnx: sqlite3.Connection, script: str) -> None:
    for instruction in script.split(";"):
        if instruction.strip():
            cnx.execute(instruction)


def _migration_1(cnx: sqlite3.Connection) -> None:
    _executer_script(cnx, _V1)


def _colonnes(cnx: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in cnx.execute(f"PRAGMA table_info({table})")}


def _migration_2(cnx: sqlite3.Connection) -> None:
    """v2 : ``entreprises.profil_code`` (nullable, sans valeur par défaut) — additive, aucune ligne modifiée."""
    if "profil_code" not in _colonnes(cnx, "entreprises"):
        cnx.execute("ALTER TABLE entreprises ADD COLUMN profil_code TEXT")


def _migration_3(cnx: sqlite3.Connection) -> None:
    """v3 : ``entreprises.base_metier`` (nullable, sans valeur par défaut) — additive, aucune ligne modifiée."""
    if "base_metier" not in _colonnes(cnx, "entreprises"):
        cnx.execute("ALTER TABLE entreprises ADD COLUMN base_metier TEXT")


MIGRATIONS_CENTRAL: list[tuple[int, callable]] = [(1, _migration_1), (2, _migration_2), (3, _migration_3)]


def version_centrale(cnx: sqlite3.Connection) -> int:
    return int(cnx.execute("PRAGMA user_version").fetchone()[0])


def migrer_central(cnx: sqlite3.Connection) -> list[int]:
    """Applique les migrations manquantes ; renvoie les numéros appliqués (vide = déjà à jour, aucun effet)."""
    appliquees: list[int] = []
    courante = version_centrale(cnx)
    for num, fonction in MIGRATIONS_CENTRAL:
        if num <= courante:
            continue
        try:
            cnx.execute("BEGIN")
            fonction(cnx)
            cnx.execute(f"PRAGMA user_version = {num}")
            cnx.execute("COMMIT")
        except Exception:
            cnx.execute("ROLLBACK")
            raise
        appliquees.append(num)
    return appliquees


def ouvrir_central(chemin: str | Path, timeout: float = 30.0) -> sqlite3.Connection:
    """Ouvre (et crée si besoin) la base centrale ; ``":memory:"`` accepté pour les tests. Clés étrangères actives."""
    if str(chemin) != ":memory:":
        Path(chemin).parent.mkdir(parents=True, exist_ok=True)
    cnx = sqlite3.connect(str(chemin))
    cnx.row_factory = sqlite3.Row
    cnx.execute("PRAGMA foreign_keys = ON")
    if str(chemin) != ":memory:":
        cnx.execute("PRAGMA journal_mode = WAL")
        cnx.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
    migrer_central(cnx)
    return cnx


def tables(cnx: sqlite3.Connection) -> list[str]:
    return [r[0] for r in cnx.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
