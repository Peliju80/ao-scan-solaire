"""Migrations additives versionnées (``PRAGMA user_version``).

Règles : jamais de ``DROP``, jamais de recréation, jamais de modification d'une colonne existante du moteur de suivi.
Chaque migration est idempotente (``IF NOT EXISTS``, ajout de colonne seulement si absente) et appliquée dans une
transaction. Les 16 scans existants de la base de développement sont rattachés à des campagnes rétro-créées
(``declencheur = 'retro'``) pour que l'interface les affiche sans les modifier.

Tables ajoutées (v1) :
- ``campagnes``            : un lancement global (bouton « Lancer la recherche », CLI, plus tard planificateur) ;
- ``examens``              : journal structuré de chaque consultation **examinée** par un scan (retenue ou rejetée + raison) ;
- ``evenements``           : diagnostic structuré (erreurs des connecteurs parsées + journal ``logging`` capturé), nettoyé ;
- ``utilisateurs``         : comptes de l'application (e-mail + hachage scrypt) — sans rapport avec les comptes des plateformes ;
- ``telechargements_dce``  : emplacement **réservé** pour la phase DCE (aucune ligne écrite en V1).
Colonnes ajoutées à ``scans`` : ``campagne_id``, ``etat``, ``fichier_sortie``, ``demarre_le``, ``termine_le``.

Tables ajoutées (v2, 20/09/2026) :
- ``avis_utilisateur``     : décision manuelle de l'utilisateur sur un AO (``statut = 'na'`` = pas intéressé) — jamais écrite par un scan ;
- ``suppressions``         : mémoire des AO clôturés supprimés volontairement (clé exclue des scans futurs par l'orchestrateur) ;
- ``liens_rectificatifs``  : relation déterministe rectificatif → AO d'origine (``avis.numero`` = ``id_plateforme`` sur la même plateforme).

Colonne ajoutée (v3, 20/09/2026) : ``campagnes.entreprise_id`` (campagne demandée par une entreprise ; lue par le lanceur cron).
Colonnes ajoutées (v4, 21/09/2026) : ``telechargements_dce.utilisateur_id`` / ``entreprise_id`` (statut manuel « Téléchargé » :
``etat = 'telecharge'``, ``version_consultation`` = version au moment du marquage → « modifié depuis » si la version courante a avancé),
``avis_utilisateur.entreprise_id``.
Table ajoutée (v5, 21/09/2026) : ``notes_ao`` (commentaire libre + couleur par AO). ``avis_utilisateur.statut`` accueille aussi
``a_repondre`` / ``depose`` (décisions exclusives avec ``na``), sans changement de schéma.
"""
from __future__ import annotations

import json
import sqlite3

VERSION_SCHEMA = 5

_V1_TABLES = """
CREATE TABLE IF NOT EXISTS campagnes (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    profil           TEXT,
    declencheur      TEXT NOT NULL,          -- manuel | cli | planifie | retro
    plateformes_json TEXT NOT NULL,          -- ordre d'exécution demandé
    etat             TEXT NOT NULL,          -- en_cours | terminee | terminee_avec_erreurs | arretee | echouee | interrompue
    arret_demande    INTEGER NOT NULL DEFAULT 0,
    demarre_le       TEXT NOT NULL,
    termine_le       TEXT,
    progression_json TEXT,                   -- {plateforme: {etat, scan_id, debut, fin, stats, message}}
    bilan_json       TEXT,                   -- totaux normalisés de la campagne
    utilisateur_id   INTEGER,
    message          TEXT
);

CREATE TABLE IF NOT EXISTS examens (
    id                       INTEGER PRIMARY KEY AUTOINCREMENT,
    campagne_id              INTEGER REFERENCES campagnes(id),
    scan_id                  INTEGER NOT NULL REFERENCES scans(id),
    plateforme               TEXT NOT NULL,
    cle                      TEXT NOT NULL,
    intitule                 TEXT,
    categorie                TEXT,
    statut_collecte          TEXT,           -- en_ligne | rss_seulement | cloturee (statut donné par le connecteur)
    lieux_json               TEXT,
    sources_json             TEXT,
    source_serveur           TEXT,           -- comment la plateforme l'a renvoyée (liste, rss, recherche mots/cpv, vérification…)
    correspond               INTEGER NOT NULL,
    criteres_json            TEXT,
    niveau                   TEXT,
    zone                     TEXT,
    raisons_rejet_json       TEXT,
    mots_trouves_json        TEXT,
    cpv_trouves_json         TEXT,
    lots_correspondants_json TEXT,
    detail_lots_connu        INTEGER,
    nb_lots                  INTEGER,
    date_limite              TEXT,
    observe_le               TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_examens_cle ON examens(cle);
CREATE INDEX IF NOT EXISTS ix_examens_scan ON examens(scan_id);

CREATE TABLE IF NOT EXISTS evenements (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    campagne_id  INTEGER REFERENCES campagnes(id),
    scan_id      INTEGER REFERENCES scans(id),
    plateforme   TEXT,
    horodatage   TEXT NOT NULL,
    niveau       TEXT NOT NULL,              -- info | avertissement | erreur
    etape        TEXT,                       -- rss, liste, lots, fiche, avis, verification, authentification, orchestrateur…
    cle          TEXT,
    url          TEXT,                       -- nettoyée
    code_http    INTEGER,
    type_erreur  TEXT,
    message      TEXT NOT NULL,              -- nettoyé (aucun secret)
    source       TEXT NOT NULL               -- erreurs (res.erreurs) | journal (logging) | orchestrateur
);
CREATE INDEX IF NOT EXISTS ix_evenements_campagne ON evenements(campagne_id);
CREATE INDEX IF NOT EXISTS ix_evenements_cle ON evenements(cle);

CREATE TABLE IF NOT EXISTS utilisateurs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    email            TEXT NOT NULL UNIQUE,
    mdp_hash         TEXT NOT NULL,          -- scrypt$n$r$p$sel_hex$hash_hex (jamais le mot de passe)
    cree_le          TEXT NOT NULL,
    actif            INTEGER NOT NULL DEFAULT 1,
    dernier_acces_le TEXT
);

CREATE TABLE IF NOT EXISTS telechargements_dce (
    cle                  TEXT PRIMARY KEY REFERENCES consultations(cle),
    etat                 TEXT NOT NULL,      -- non_telecharge | telecharge | a_mettre_a_jour  (réservé : aucune écriture en V1)
    version_consultation INTEGER,
    mis_a_jour_le        TEXT
);
"""

_V1_COLONNES_SCANS = {
    "campagne_id": "INTEGER REFERENCES campagnes(id)",
    "etat": "TEXT",                 # termine | erreur
    "fichier_sortie": "TEXT",
    "demarre_le": "TEXT",
    "termine_le": "TEXT",
}


def colonnes(cnx: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in cnx.execute(f"PRAGMA table_info({table})")}


def _ajouter_colonnes(cnx: sqlite3.Connection, table: str, defs: dict[str, str]) -> None:
    existantes = colonnes(cnx, table)
    for nom, decl in defs.items():
        if nom not in existantes:
            cnx.execute(f"ALTER TABLE {table} ADD COLUMN {nom} {decl}")


def _executer_script(cnx: sqlite3.Connection, script: str) -> None:
    """Exécute un script instruction par instruction (``executescript`` validerait la transaction en cours)."""
    for instruction in script.split(";"):
        if instruction.strip():
            cnx.execute(instruction)


def _migration_1(cnx: sqlite3.Connection) -> None:
    _executer_script(cnx, _V1_TABLES)
    _ajouter_colonnes(cnx, "scans", _V1_COLONNES_SCANS)
    rattacher_scans_orphelins(cnx)


def rattacher_scans_orphelins(cnx: sqlite3.Connection) -> int:
    """Scans sans campagne (historiques, ou lancés par ``scripts/collecter.py`` qui reste inchangé) → une campagne
    rétro-créée par scan (``declencheur = 'retro'``). Appelé par la migration v1 et à chaque démarrage de l'application."""
    n = 0
    for s in cnx.execute("SELECT * FROM scans WHERE campagne_id IS NULL ORDER BY id").fetchall():
        s = dict(s)
        erreurs = json.loads(s.get("erreurs_json") or "[]")
        etat = "terminee_avec_erreurs" if erreurs else "terminee"
        progression = {s["plateforme"]: {"etat": "termine", "scan_id": s["id"], "debut": s["collecte_le"], "fin": s["enregistre_le"]}}
        bilan = {"nouveaux": s["nb_nouveau"], "modifies": s["nb_modifie"], "identiques": s["nb_identique"], "clotures": s["nb_cloture"],
                 "disparus": s["nb_disparu"], "reapparus": s["nb_reapparu"], "erreurs": len(erreurs), "plateformes_terminees": 1}
        cur = cnx.execute(
            "INSERT INTO campagnes(profil, declencheur, plateformes_json, etat, demarre_le, termine_le, progression_json, bilan_json, message) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (s["profil"], "retro", json.dumps([s["plateforme"]]), etat, s["collecte_le"], s["enregistre_le"],
             json.dumps(progression, ensure_ascii=False), json.dumps(bilan), "scan CLI antérieur à l'application (rattachement automatique)"))
        cnx.execute("UPDATE scans SET campagne_id=?, etat='termine', demarre_le=?, termine_le=? WHERE id=?",
                    (cur.lastrowid, s["collecte_le"], s["enregistre_le"], s["id"]))
        n += 1
    return n


_V2_TABLES = """
CREATE TABLE IF NOT EXISTS avis_utilisateur (
    cle            TEXT PRIMARY KEY REFERENCES consultations(cle),
    statut         TEXT NOT NULL,           -- 'na' (pas intéressé) — seul statut manuel admis pour l'instant
    defini_le      TEXT NOT NULL,
    utilisateur_id INTEGER
);

CREATE TABLE IF NOT EXISTS suppressions (
    cle            TEXT PRIMARY KEY,        -- clé de suivi supprimée (plus de ligne consultations) : exclue des scans futurs
    plateforme     TEXT NOT NULL,
    intitule       TEXT,
    date_limite    TEXT,
    etat           TEXT,                    -- état au moment de la suppression (cloturee / active expirée)
    supprime_le    TEXT NOT NULL,
    utilisateur_id INTEGER
);

CREATE TABLE IF NOT EXISTS liens_rectificatifs (
    cle_rectificatif TEXT NOT NULL REFERENCES consultations(cle),
    cle_origine      TEXT NOT NULL REFERENCES consultations(cle),
    plateforme       TEXT NOT NULL,
    numero_avis      TEXT,
    source           TEXT NOT NULL,         -- 'avis_numero' : avis.numero de l'origine = id_plateforme du rectificatif (exact)
    cree_le          TEXT NOT NULL,
    PRIMARY KEY (cle_rectificatif, cle_origine)
);
CREATE INDEX IF NOT EXISTS ix_liens_rect_origine ON liens_rectificatifs(cle_origine);
"""


def _migration_2(cnx: sqlite3.Connection) -> None:
    _executer_script(cnx, _V2_TABLES)


def _migration_3(cnx: sqlite3.Connection) -> None:
    """v3 (20/09/2026, préparation o2switch) : ``campagnes.entreprise_id`` (entreprise de la base centrale ayant demandé la campagne —
    indispensable au lanceur cron pour reconstruire le contexte de connexion). Colonne nullable : les campagnes antérieures restent NULL."""
    _ajouter_colonnes(cnx, "campagnes", {"entreprise_id": "INTEGER"})


def _migration_4(cnx: sqlite3.Connection) -> None:
    """v4 (21/09/2026, statut manuel « Téléchargé ») : ``telechargements_dce`` (table réservée depuis v1, jamais écrite) reçoit
    ``utilisateur_id`` / ``entreprise_id`` (qui a marqué) ; ``avis_utilisateur`` reçoit ``entreprise_id``. Aucune ligne modifiée."""
    _ajouter_colonnes(cnx, "telechargements_dce", {"utilisateur_id": "INTEGER", "entreprise_id": "INTEGER"})
    _ajouter_colonnes(cnx, "avis_utilisateur", {"entreprise_id": "INTEGER"})


_V5_TABLES = """
CREATE TABLE IF NOT EXISTS notes_ao (
    cle            TEXT PRIMARY KEY REFERENCES consultations(cle),
    texte          TEXT NOT NULL DEFAULT '',   -- note personnelle libre (affichée échappée, jamais interprétée)
    couleur        TEXT NOT NULL DEFAULT '',   -- '' (aucune) | jaune | rouge | vert | bleu
    mis_a_jour_le  TEXT NOT NULL,
    utilisateur_id INTEGER,
    entreprise_id  INTEGER
);
"""


def _migration_5(cnx: sqlite3.Connection) -> None:
    """v5 (21/09/2026, améliorations de l'interface) : table ``notes_ao`` (commentaire + couleur par AO, décision manuelle jamais
    touchée par un scan). Les états « À répondre » / « Déposé » réutilisent ``avis_utilisateur.statut`` (valeurs ``a_repondre`` /
    ``depose``, exclusives avec ``na``) : aucune colonne ajoutée, aucune ligne modifiée."""
    _executer_script(cnx, _V5_TABLES)


MIGRATIONS: list[tuple[int, callable]] = [(1, _migration_1), (2, _migration_2), (3, _migration_3), (4, _migration_4), (5, _migration_5)]


def version(cnx: sqlite3.Connection) -> int:
    return int(cnx.execute("PRAGMA user_version").fetchone()[0])


def migrer(cnx: sqlite3.Connection) -> list[int]:
    """Applique les migrations manquantes ; renvoie les numéros appliqués."""
    appliquees: list[int] = []
    courante = version(cnx)
    for num, fonction in MIGRATIONS:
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
