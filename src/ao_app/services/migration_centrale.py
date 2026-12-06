"""Migration du compte initial vers la base centrale (première migration réelle multi-entreprise, 19/09/2026).

Périmètre volontairement minimal :
1. contrôles de la base métier (``integrity_check``, compteurs) ;
2. **sauvegarde horodatée** de ``ao.sqlite`` (API de sauvegarde SQLite, cohérente en mode WAL) puis vérification de la copie ;
3. création de ``central.sqlite`` (migrations de la phase 2) ;
4. création de l'entreprise n° 1 (nom fourni par le propriétaire — jamais deviné) ;
5. import du ou des comptes de ``ao.sqlite.utilisateurs`` : e-mail, **hachage scrypt copié tel quel** (aucun mot de passe connu,
   demandé, réinitialisé ni affiché), ``actif``, dates ; ``entreprise_id = 1``, ``role = admin_site`` ;
6. contrôles finaux (``integrity_check``, ``foreign_key_check``, compteurs) sur les deux bases.

La base métier n'est **jamais modifiée** (ouverte en lecture seule pour l'import ; la sauvegarde lit sans écrire) ; sa table
``utilisateurs`` reste en place (legacy). Rejouer la migration ne duplique rien (entreprise et comptes déjà présents = ignorés).
``comptes_plateformes`` reste vide : le coffre n'est pas alimenté ici. Aucune campagne, AO ou suppression n'est touchée.

Rollback : retirer (ou renommer) ``central.sqlite`` ; ``ao.sqlite`` est intact et sa sauvegarde conservée.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from ..config import Config
from ..persistance.central import ouvrir_central, version_centrale
from .coffre import masquer_login
from .entreprises import Central, importer_utilisateur

COMPTEURS = ("consultations", "campagnes", "suppressions", "utilisateurs", "observations", "versions", "scans")


class MigrationRefusee(RuntimeError):
    """Un contrôle préalable a échoué : rien n'a été écrit."""


def _ro(chemin: Path) -> sqlite3.Connection:
    cnx = sqlite3.connect(f"file:{Path(chemin).as_posix()}?mode=ro", uri=True)
    cnx.row_factory = sqlite3.Row
    return cnx


def controles_base_metier(chemin: str | Path) -> dict:
    """``integrity_check`` + compteurs des tables importantes (lecture seule). Tables absentes → compteur ``None``."""
    chemin = Path(chemin)
    if not chemin.is_file():
        raise MigrationRefusee(f"base métier introuvable : {chemin}")
    cnx = _ro(chemin)
    try:
        integrite = cnx.execute("PRAGMA integrity_check").fetchone()[0]
        tables = {r[0] for r in cnx.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        compteurs = {t: (cnx.execute(f"SELECT count(*) FROM {t}").fetchone()[0] if t in tables else None) for t in COMPTEURS}
        comptes = ([{"id": r["id"], "email_masque": masquer_login(r["email"]), "actif": r["actif"]}
                    for r in cnx.execute("SELECT id, email, actif FROM utilisateurs ORDER BY id")] if "utilisateurs" in tables else [])
        version = cnx.execute("PRAGMA user_version").fetchone()[0]
    finally:
        cnx.close()
    return {"chemin": str(chemin), "integrite": integrite, "compteurs": compteurs, "comptes": comptes, "user_version": version}


def sauvegarder_base(chemin: str | Path, suffixe: str = "avant-migration-centrale") -> Path:
    """Copie cohérente (API ``Connection.backup`` : inclut le WAL, sans écrire dans la source) puis vérification de la copie."""
    chemin = Path(chemin)
    horodatage = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    cible = chemin.with_name(f"{chemin.name}.{horodatage}.{suffixe}.bak")
    n = 1
    while cible.exists():                                   # jamais d'écrasement d'une sauvegarde existante
        n += 1
        cible = chemin.with_name(f"{chemin.name}.{horodatage}-{n}.{suffixe}.bak")
    src = _ro(chemin)
    dst = sqlite3.connect(cible)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    avant, apres = controles_base_metier(chemin), controles_base_metier(cible)
    if apres["integrite"] != "ok" or apres["compteurs"] != avant["compteurs"]:
        raise MigrationRefusee("sauvegarde non conforme (intégrité ou compteurs différents)")
    return cible


def controles_central(chemin: str | Path) -> dict:
    cnx = _ro(Path(chemin))
    try:
        return {
            "chemin": str(chemin),
            "integrite": cnx.execute("PRAGMA integrity_check").fetchone()[0],
            "cles_etrangeres": [tuple(r) for r in cnx.execute("PRAGMA foreign_key_check")],
            "user_version": cnx.execute("PRAGMA user_version").fetchone()[0],
            "entreprises": [dict(r) for r in cnx.execute("SELECT * FROM entreprises ORDER BY id")],       # v2 : + profil_code (NULL = historique)
            "utilisateurs": [{"id": r["id"], "entreprise_id": r["entreprise_id"], "email_masque": masquer_login(r["email"]), "role": r["role"],
                              "actif": r["actif"], "hash_scrypt": r["mdp_hash"].startswith("scrypt$")}
                             for r in cnx.execute("SELECT id, entreprise_id, email, role, actif, mdp_hash FROM utilisateurs ORDER BY id")],
            "comptes_plateformes": cnx.execute("SELECT count(*) FROM comptes_plateformes").fetchone()[0],
        }
    finally:
        cnx.close()


@dataclass
class ResultatMigration:
    executee: bool
    nom_entreprise: str
    sauvegarde: Optional[Path] = None
    entreprise_id: Optional[int] = None
    entreprise_creee: bool = False
    comptes_importes: list[str] = field(default_factory=list)      # e-mails masqués
    comptes_deja_presents: list[str] = field(default_factory=list)
    metier_avant: dict = field(default_factory=dict)
    metier_apres: dict = field(default_factory=dict)
    central: dict = field(default_factory=dict)
    messages: list[str] = field(default_factory=list)


def migrer_compte_initial(config: Config, nom_entreprise: str, executer: bool = False) -> ResultatMigration:
    """Plan (``executer=False`` : aucune écriture, aucune sauvegarde) ou exécution contrôlée. Idempotente."""
    nom = (nom_entreprise or "").strip()
    if len(nom) < 2:
        raise MigrationRefusee("nom d'entreprise requis (fourni par le propriétaire, jamais deviné)")
    res = ResultatMigration(executee=False, nom_entreprise=nom)
    res.metier_avant = controles_base_metier(config.db)
    if res.metier_avant["integrite"] != "ok":
        raise MigrationRefusee("integrity_check de la base métier ≠ ok : migration refusée")
    if not res.metier_avant["comptes"]:
        raise MigrationRefusee("aucun compte dans la table utilisateurs de la base métier : rien à migrer")

    # état de la base centrale (sans la créer en mode plan)
    central_existe = Path(config.central).is_file()
    entreprises = Central(config.central).entreprises() if central_existe else []
    comptes_centraux = {u["email"] for u in Central(config.central).utilisateurs()} if central_existe else set()
    if entreprises and not any(e["nom"].strip().lower() == nom.lower() for e in entreprises):
        raise MigrationRefusee("la base centrale contient déjà une entreprise sous un autre nom : migration refusée (vérifier central.sqlite)")
    existante = next((e for e in entreprises if e["nom"].strip().lower() == nom.lower()), None)
    res.messages.append(f"base centrale : {'existante' if central_existe else 'à créer'} ({config.central})")
    res.messages.append(f"entreprise « {nom} » : {'déjà présente (id ' + str(existante['id']) + ')' if existante else 'à créer (id 1 attendu)'}")
    cnx_ro = _ro(Path(config.db))
    try:
        legacy = [dict(r) for r in cnx_ro.execute("SELECT email FROM utilisateurs ORDER BY id")]
    finally:
        cnx_ro.close()
    for u in legacy:
        (res.comptes_deja_presents if u["email"] in comptes_centraux else res.comptes_importes).append(masquer_login(u["email"]))
    if not executer:
        res.messages.append("PLAN seulement : aucune écriture, aucune sauvegarde (relancer avec executer=True / --executer)")
        return res

    # ---- exécution ----------------------------------------------------------------------------------------------
    res.sauvegarde = sauvegarder_base(config.db)
    central = Central(config.central)
    ouvrir_central(config.central).close()                                    # crée le fichier + migrations
    if existante:
        res.entreprise_id = existante["id"]
    else:
        res.entreprise_id = central.creer_entreprise(nom)
        res.entreprise_creee = True
    if res.entreprise_id != 1 and not existante:
        raise MigrationRefusee(f"l'entreprise créée n'a pas l'identifiant 1 (obtenu {res.entreprise_id}) : vérifier central.sqlite")
    importes = []
    for u in legacy:
        if u["email"] in comptes_centraux:
            continue
        importer_utilisateur(config.db, central, res.entreprise_id, u["email"], role="admin_site")
        importes.append(masquer_login(u["email"]))
    res.comptes_importes = importes
    res.executee = True
    res.central = controles_central(config.central)
    res.metier_apres = controles_base_metier(config.db)
    if res.metier_apres["integrite"] != "ok" or res.metier_apres["compteurs"] != res.metier_avant["compteurs"]:
        raise MigrationRefusee("la base métier a changé pendant la migration : à vérifier immédiatement (sauvegarde disponible)")
    if res.central["integrite"] != "ok" or res.central["cles_etrangeres"]:
        raise MigrationRefusee("contrôles de la base centrale en échec (integrity_check / foreign_key_check)")
    res.messages.append(f"version du schéma central : {res.central['user_version']}")
    return res


def resume(res: ResultatMigration) -> str:
    """Compte rendu lisible, sans aucun secret (e-mails masqués)."""
    lignes = [f"Migration du compte initial — {'EXÉCUTÉE' if res.executee else 'PLAN'} — entreprise « {res.nom_entreprise} »"]
    lignes += [f"  - {m}" for m in res.messages]
    lignes.append(f"  - base métier avant : intégrité {res.metier_avant.get('integrite')} ; compteurs {res.metier_avant.get('compteurs')}")
    lignes.append(f"  - comptes à importer : {', '.join(res.comptes_importes) or 'aucun'} ; déjà présents : {', '.join(res.comptes_deja_presents) or 'aucun'}")
    if res.executee:
        lignes.append(f"  - sauvegarde : {res.sauvegarde}")
        lignes.append(f"  - entreprise id {res.entreprise_id} ({'créée' if res.entreprise_creee else 'existante'})")
        lignes.append(f"  - central : intégrité {res.central['integrite']}, FK {res.central['cles_etrangeres'] or 'ok'}, "
                      f"{len(res.central['entreprises'])} entreprise(s), {len(res.central['utilisateurs'])} utilisateur(s), "
                      f"comptes_plateformes = {res.central['comptes_plateformes']}")
        for u in res.central["utilisateurs"]:
            lignes.append(f"      utilisateur #{u['id']} {u['email_masque']} entreprise {u['entreprise_id']} rôle {u['role']} actif {u['actif']} hash scrypt {u['hash_scrypt']}")
        lignes.append(f"  - base métier après : intégrité {res.metier_apres.get('integrite')} ; compteurs {res.metier_apres.get('compteurs')} "
                      f"({'identiques' if res.metier_apres.get('compteurs') == res.metier_avant.get('compteurs') else 'DIFFÉRENTS'})")
    return "\n".join(lignes)
