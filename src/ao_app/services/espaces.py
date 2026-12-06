"""Espace de données d'UNE entreprise (multi-entreprise, étape 2 — 22/09/2026) : base métier SQLite + dossier de sorties.

    entreprise (base centrale) → ``base_metier`` → chemin de la base métier → Catalogue / Diagnostic / Orchestrateur / Suivi

Règles :
- ``entreprises.base_metier`` **NULL** = comportement historique : ``Config.db`` (``donnees/ao.sqlite``) et ``Config.sorties`` —
  l'entreprise 1 reste exactement sur ses fichiers actuels, rien n'est déplacé ;
- renseigné = chemin **relatif à la racine du projet, obligatoirement sous ``donnees/entreprises/``** (``donnees/entreprises/<id>/ao.sqlite``,
  extension ``.sqlite``) — validation centralisée :func:`valider_base_metier` (étape 2B, 22/09/2026) : chemin absolu, ``..``, chemin hors
  de ce répertoire, ``donnees/ao.sqlite``, ``central.sqlite`` → :class:`BaseMetierInvalide`, jamais de repli silencieux vers la base
  historique (une entreprise mal configurée ne verra rien plutôt que les données d'une autre) ; les sorties JSON de collecte vont à
  côté de la base (``<dossier de la base>/sorties/``) ;
- une base métier n'existe pour une entreprise que par ce chemin : chaque base porte ses propres consultations, versions,
  observations, campagnes, décisions, notes — un même AO (même clé) vit indépendamment dans chaque base ;
- :func:`bases_metier` = toutes les bases distinctes connues (base historique + celles des entreprises), pour les traitements
  globaux (lanceur cron, campagne active, sauvegarde, migrations au démarrage). La base centrale absente → base historique seule.

Aucune écriture ici ; l'ouverture (création du schéma + migrations) reste :func:`ao_app.persistance.ouvrir_app`.
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..config import Config

REPERTOIRE_BASES = Path("donnees") / "entreprises"       # seul emplacement autorisé pour les bases métier des entreprises (hors historique)


class BaseMetierInvalide(ValueError):
    """``entreprises.base_metier`` ne désigne pas un fichier ``.sqlite`` sous ``donnees/entreprises/`` du projet."""


def valider_base_metier(valeur: Optional[str], racine: "Path | None" = None, interdits: tuple[Path, ...] = ()) -> Optional[Path]:
    """Règle unique : ``None`` / vide → ``None`` (historique) ; sinon chemin **relatif**, sans ``..`` ni composant vide, de la forme
    ``donnees/entreprises/<…>/<nom>.sqlite`` (au moins un sous-dossier). Avec ``racine`` : la résolution finale (``resolve()``, liens
    symboliques compris) doit rester sous ``<racine>/donnees/entreprises/`` et ne jamais coïncider avec un chemin ``interdits`` (base
    historique, base centrale). Renvoie le chemin relatif normalisé, ou lève :class:`BaseMetierInvalide` (message sans autre donnée)."""
    texte = (valeur or "").strip()
    if not texte:
        return None
    p = Path(texte.replace("\\", "/"))
    parts = p.parts
    if p.is_absolute() or p.anchor or any(x in ("..", "", ".") for x in parts) or any(":" in x for x in parts):
        raise BaseMetierInvalide(f"base_metier « {texte} » : chemin absolu ou traversée de répertoire interdits")
    if len(parts) < 4 or Path(*parts[:2]) != REPERTOIRE_BASES or p.suffix.lower() != ".sqlite":
        raise BaseMetierInvalide(f"base_metier « {texte} » : attendu {REPERTOIRE_BASES.as_posix()}/<entreprise>/<nom>.sqlite")
    if racine is not None:
        autorise = (Path(racine) / REPERTOIRE_BASES).resolve()
        final = (Path(racine) / p).resolve()
        if autorise not in final.parents:
            raise BaseMetierInvalide(f"base_metier « {texte} » : résolution hors de {REPERTOIRE_BASES.as_posix()}/")
        if any(final == Path(i).resolve() for i in interdits):
            raise BaseMetierInvalide(f"base_metier « {texte} » : chemin réservé (base historique ou centrale)")
    return p


@dataclass(frozen=True)
class EspaceEntreprise:
    entreprise_id: Optional[int]
    db: Path
    sorties: Path
    profil_code: Optional[str] = None        # ``entreprises.profil_code`` (NULL = historique), résolu par services.profils
    historique: bool = True                  # True = base ``Config.db`` (base_metier NULL)


def chemin_base_metier(config: Config, base_metier: Optional[str]) -> Path:
    """NULL / vide → ``Config.db`` (historique, inchangé) ; sinon chemin validé (:func:`valider_base_metier` avec la racine du projet,
    ``Config.db`` et ``Config.central`` interdits) résolu depuis la racine — jamais de repli en cas de valeur invalide."""
    p = valider_base_metier(base_metier, Path(config.racine), (Path(config.db), Path(config.central)))
    return Path(config.db) if p is None else Path(config.racine) / p


def sorties_pour(config: Config, db: Path) -> Path:
    """Dossier des sorties JSON : ``Config.sorties`` pour la base historique, ``<dossier de la base>/sorties`` sinon."""
    return Path(config.sorties) if Path(db) == Path(config.db) else Path(db).parent / "sorties"


def espace_pour_entreprise(config: Config, entreprise: Optional[dict]) -> EspaceEntreprise:
    """Espace d'une ligne ``entreprises`` (dict de :class:`ao_app.services.entreprises.Central`) ; ``None`` = espace historique."""
    e = entreprise or {}
    db = chemin_base_metier(config, e.get("base_metier"))
    return EspaceEntreprise(entreprise_id=e.get("id"), db=db, sorties=sorties_pour(config, db), profil_code=e.get("profil_code"),
                            historique=(db == Path(config.db)))


def espace_historique(config: Config) -> EspaceEntreprise:
    return espace_pour_entreprise(config, None)


def bases_metier(config: Config) -> list[Path]:
    """Toutes les bases métier distinctes : la base historique d'abord, puis celles déclarées par les entreprises (actives ou non —
    une base existante reste sauvegardée et migrée). Base centrale absente → ``[Config.db]``."""
    bases: list[Path] = [Path(config.db)]
    if Path(config.central).is_file():
        # lecture seule, sans migration : une base centrale antérieure à la v3 (colonne absente) = toutes les entreprises en historique
        cnx = sqlite3.connect(f"file:{Path(config.central).as_posix()}?mode=ro", uri=True)
        try:
            colonnes = {r[1] for r in cnx.execute("PRAGMA table_info(entreprises)")}
            lignes = cnx.execute("SELECT base_metier FROM entreprises ORDER BY id").fetchall() if "base_metier" in colonnes else []
        finally:
            cnx.close()
        for (base_metier,) in lignes:
            try:
                chemin = chemin_base_metier(config, base_metier)
            except BaseMetierInvalide as exc:               # entreprise mal configurée : ignorée par les traitements globaux, jamais bloquante
                logging.getLogger(__name__).warning("base métier ignorée : %s", exc)
                continue
            if chemin not in bases:
                bases.append(chemin)
    return bases
