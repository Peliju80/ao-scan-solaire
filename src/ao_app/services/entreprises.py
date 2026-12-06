"""Entreprises et utilisateurs de la base **centrale** (phase 2, 19/09/2026) — fondation non branchée sur les routes actuelles.

- une entreprise = un artisan (2 à 3 au plus) ; pas d'organisation N-N ;
- un utilisateur appartient à **une** entreprise (``entreprise_id``) avec un rôle ``admin_site`` | ``gerant`` | ``membre`` ;
  e-mail unique dans toute la base, mot de passe haché scrypt (fonctions de :mod:`ao_app.services.auth`, jamais stocké en clair) ;
- :func:`importer_utilisateur` prépare la reprise du compte existant d'une base métier (``ao.sqlite``) **sans rien modifier à la source**
  et n'est exécutée que sur demande explicite (testée sur une base temporaire).

Depuis la migration du 19/09/2026 (compte initial → entreprise 1), ``central.sqlite`` est la **source d'authentification** de
l'application : ``/connexion`` appelle :meth:`Central.authentifier` (frein anti-force-brute en mémoire, comme avant) et le middleware
revalide chaque requête par :meth:`Central.session_valide` (utilisateur existant et actif, entreprise existante et active, appartenance
inchangée). La table ``utilisateurs`` de ``ao.sqlite`` reste en place (legacy, plus lue pour l'authentification).
"""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

from ..persistance.central import ROLES, ouvrir_central
from .auth import DELAI_BLOCAGE_S, MAX_ECHECS, hacher, normaliser_email, verifier
from .normalisation import maintenant_iso

MDP_MIN = 8
ROLES_GESTION_COMPTES = ("admin_site", "gerant")      # peuvent créer / modifier / supprimer les comptes plateformes de LEUR entreprise


class Central:
    """Accès aux tables ``entreprises`` et ``utilisateurs`` de la base centrale (une connexion par appel)."""

    def __init__(self, chemin: str | Path):
        self.chemin = chemin
        self._echecs: dict[str, tuple[int, float]] = {}      # email → (nb échecs, horodatage du dernier) — mémoire du processus
        self._verrou = threading.Lock()

    def __repr__(self) -> str:
        return f"<Central base={Path(str(self.chemin)).name}>"

    # ---- entreprises ---------------------------------------------------------------------------------------------
    def creer_entreprise(self, nom: str) -> int:
        nom = (nom or "").strip()
        if len(nom) < 2:
            raise ValueError("nom d'entreprise trop court (2 caractères minimum)")
        cnx = ouvrir_central(self.chemin)
        try:
            if cnx.execute("SELECT 1 FROM entreprises WHERE nom=? COLLATE NOCASE", (nom,)).fetchone():
                raise ValueError("une entreprise porte déjà ce nom")
            cur = cnx.execute("INSERT INTO entreprises(nom, actif, cree_le) VALUES (?,1,?)", (nom, maintenant_iso()))
            cnx.commit()
            return cur.lastrowid
        finally:
            cnx.close()

    def entreprises(self) -> list[dict]:
        cnx = ouvrir_central(self.chemin)
        try:
            return [dict(r) for r in cnx.execute("SELECT * FROM entreprises ORDER BY id")]
        finally:
            cnx.close()

    def entreprise(self, entreprise_id: int) -> Optional[dict]:
        cnx = ouvrir_central(self.chemin)
        try:
            r = cnx.execute("SELECT * FROM entreprises WHERE id=?", (entreprise_id,)).fetchone()
            return dict(r) if r else None
        finally:
            cnx.close()

    def definir_profil(self, entreprise_id: int, profil_code: Optional[str]) -> bool:
        """Rattache un profil métier (code de ``profils/metiers/<code>.json``) à l'entreprise ; ``None`` = retour au comportement
        historique (premier profil du dossier). L'existence du fichier est vérifiée par l'appelant (:mod:`ao_app.services.profils`)."""
        code = (profil_code or "").strip() or None
        cnx = ouvrir_central(self.chemin)
        try:
            cur = cnx.execute("UPDATE entreprises SET profil_code=? WHERE id=?", (code, entreprise_id))
            cnx.commit()
            return cur.rowcount == 1
        finally:
            cnx.close()

    def definir_base_metier(self, entreprise_id: int, base_metier: Optional[str]) -> bool:
        """Base métier SQLite de l'entreprise : chemin relatif ``donnees/entreprises/<…>/<nom>.sqlite`` obligatoirement (validé par
        :func:`ao_app.services.espaces.valider_base_metier`, :class:`BaseMetierInvalide` sinon) ; ``None`` = comportement historique
        (``Config.db``). Aucun fichier n'est créé ici : la base naît à la première ouverture (schéma du moteur + migrations)."""
        from .espaces import valider_base_metier          # règle unique (forme ``donnees/entreprises/<…>/<nom>.sqlite``), refus avant écriture
        p = valider_base_metier(base_metier)
        chemin = p.as_posix() if p is not None else None
        cnx = ouvrir_central(self.chemin)
        try:
            cur = cnx.execute("UPDATE entreprises SET base_metier=? WHERE id=?", (chemin, entreprise_id))
            cnx.commit()
            return cur.rowcount == 1
        finally:
            cnx.close()

    def definir_entreprise_active(self, entreprise_id: int, actif: bool) -> bool:
        cnx = ouvrir_central(self.chemin)
        try:
            cur = cnx.execute("UPDATE entreprises SET actif=? WHERE id=?", (int(actif), entreprise_id))
            cnx.commit()
            return bool(cur.rowcount)
        finally:
            cnx.close()

    # ---- utilisateurs --------------------------------------------------------------------------------------------
    def creer_utilisateur(self, entreprise_id: int, email: str, mot_de_passe: str, role: str = "membre") -> int:
        email = normaliser_email(email)
        if "@" not in email or len(email) < 5:
            raise ValueError("adresse e-mail invalide")
        if len(mot_de_passe) < MDP_MIN:
            raise ValueError(f"mot de passe trop court ({MDP_MIN} caractères minimum)")
        if role not in ROLES:
            raise ValueError(f"rôle inconnu : {role!r} (attendu : {', '.join(ROLES)})")
        cnx = ouvrir_central(self.chemin)
        try:
            if not cnx.execute("SELECT 1 FROM entreprises WHERE id=?", (entreprise_id,)).fetchone():
                raise ValueError(f"entreprise inconnue : {entreprise_id}")
            if cnx.execute("SELECT 1 FROM utilisateurs WHERE email=?", (email,)).fetchone():
                raise ValueError("un compte existe déjà pour cette adresse")
            cur = cnx.execute("INSERT INTO utilisateurs(entreprise_id, email, mdp_hash, role, actif, cree_le) VALUES (?,?,?,?,1,?)",
                              (entreprise_id, email, hacher(mot_de_passe), role, maintenant_iso()))
            cnx.commit()
            return cur.lastrowid
        finally:
            cnx.close()

    def utilisateurs(self, entreprise_id: int | None = None) -> list[dict]:
        """Sans ``mdp_hash``."""
        cnx = ouvrir_central(self.chemin)
        try:
            sql = "SELECT id, entreprise_id, email, role, actif, cree_le, dernier_acces_le FROM utilisateurs"
            params: tuple = ()
            if entreprise_id is not None:
                sql += " WHERE entreprise_id=?"
                params = (entreprise_id,)
            return [dict(r) for r in cnx.execute(sql + " ORDER BY id", params)]
        finally:
            cnx.close()

    def utilisateur(self, utilisateur_id: int) -> Optional[dict]:
        cnx = ouvrir_central(self.chemin)
        try:
            r = cnx.execute("SELECT id, entreprise_id, email, role, actif, cree_le, dernier_acces_le FROM utilisateurs WHERE id=?", (utilisateur_id,)).fetchone()
            return dict(r) if r else None
        finally:
            cnx.close()

    def definir_utilisateur_actif(self, utilisateur_id: int, actif: bool) -> bool:
        cnx = ouvrir_central(self.chemin)
        try:
            cur = cnx.execute("UPDATE utilisateurs SET actif=? WHERE id=?", (int(actif), utilisateur_id))
            cnx.commit()
            return bool(cur.rowcount)
        finally:
            cnx.close()

    def changer_mot_de_passe(self, utilisateur_id: int, mot_de_passe: str) -> bool:
        if len(mot_de_passe) < MDP_MIN:
            raise ValueError(f"mot de passe trop court ({MDP_MIN} caractères minimum)")
        cnx = ouvrir_central(self.chemin)
        try:
            cur = cnx.execute("UPDATE utilisateurs SET mdp_hash=? WHERE id=?", (hacher(mot_de_passe), utilisateur_id))
            cnx.commit()
            return bool(cur.rowcount)
        finally:
            cnx.close()

    def nombre_utilisateurs(self) -> int:
        cnx = ouvrir_central(self.chemin)
        try:
            return cnx.execute("SELECT count(*) FROM utilisateurs").fetchone()[0]
        finally:
            cnx.close()

    def bloque_jusqua(self, email: str) -> float:
        with self._verrou:
            nb, quand = self._echecs.get(normaliser_email(email), (0, 0.0))
        return quand + DELAI_BLOCAGE_S if nb >= MAX_ECHECS and time.monotonic() < quand + DELAI_BLOCAGE_S else 0.0

    def session_valide(self, utilisateur_id, entreprise_id) -> Optional[dict]:
        """Revalidation à chaque requête, **en base** (jamais depuis le cookie seul) : utilisateur existant et actif, entreprise existante et
        active, et appartenance identique à celle de la session. Renvoie ``{id, email, entreprise_id, role}`` à jour, sinon ``None``."""
        if utilisateur_id is None or entreprise_id is None:
            return None
        cnx = ouvrir_central(self.chemin)
        try:
            u = cnx.execute("SELECT u.id, u.email, u.entreprise_id, u.role, u.actif, e.actif AS entreprise_active, e.nom AS entreprise_nom "
                            "FROM utilisateurs u JOIN entreprises e ON e.id=u.entreprise_id WHERE u.id=?", (utilisateur_id,)).fetchone()
        finally:
            cnx.close()
        if not u or not u["actif"] or not u["entreprise_active"] or int(u["entreprise_id"]) != int(entreprise_id):
            return None
        return {"id": u["id"], "email": u["email"], "entreprise_id": u["entreprise_id"], "entreprise_nom": u["entreprise_nom"], "role": u["role"]}

    def authentifier(self, email: str, mot_de_passe: str) -> Optional[dict]:
        """``{id, email, entreprise_id, role}`` si le compte et son entreprise sont actifs, sinon ``None`` (message neutre côté appelant).
        ``entreprise_id`` et ``role`` viennent de la base, jamais du navigateur. Frein : 5 échecs → 60 s."""
        email = normaliser_email(email)
        if self.bloque_jusqua(email):
            return None
        cnx = ouvrir_central(self.chemin)
        try:
            u = cnx.execute("SELECT u.id, u.email, u.entreprise_id, u.role, u.mdp_hash, u.actif, e.actif AS entreprise_active, e.nom AS entreprise_nom "
                            "FROM utilisateurs u JOIN entreprises e ON e.id=u.entreprise_id WHERE u.email=?", (email,)).fetchone()
            ok = bool(u) and bool(u["actif"]) and bool(u["entreprise_active"]) and verifier(mot_de_passe, u["mdp_hash"])
            if not u:
                verifier(mot_de_passe, hacher("tempo-constant"))       # temps comparable, compte inconnu
            if ok:
                cnx.execute("UPDATE utilisateurs SET dernier_acces_le=? WHERE id=?", (maintenant_iso(), u["id"]))
                cnx.commit()
        finally:
            cnx.close()
        with self._verrou:
            if ok:
                self._echecs.pop(email, None)
            else:
                nb, _ = self._echecs.get(email, (0, 0.0))
                self._echecs[email] = (nb + 1, time.monotonic())
        return {"id": u["id"], "email": u["email"], "entreprise_id": u["entreprise_id"], "entreprise_nom": u["entreprise_nom"], "role": u["role"]} if ok else None


def importer_utilisateur(chemin_base_metier: str | Path, central: Central, entreprise_id: int, email: str, role: str = "admin_site") -> int:
    """Reprend un compte de la table ``utilisateurs`` d'une base métier (``ao.sqlite`` ou une **copie**) dans la base centrale :
    le hachage scrypt est copié tel quel (aucun mot de passe connu ni demandé), la source est ouverte en **lecture seule** et
    jamais modifiée. À n'exécuter que sur demande explicite du propriétaire ; testé sur une base temporaire."""
    email = normaliser_email(email)
    if role not in ROLES:
        raise ValueError(f"rôle inconnu : {role!r}")
    src = sqlite3.connect(f"file:{Path(chemin_base_metier).as_posix()}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    try:
        u = src.execute("SELECT email, mdp_hash, actif, cree_le, dernier_acces_le FROM utilisateurs WHERE email=?", (email,)).fetchone()
    finally:
        src.close()
    if u is None:
        raise ValueError("compte introuvable dans la base métier")
    cnx = ouvrir_central(central.chemin)
    try:
        if not cnx.execute("SELECT 1 FROM entreprises WHERE id=?", (entreprise_id,)).fetchone():
            raise ValueError(f"entreprise inconnue : {entreprise_id}")
        if cnx.execute("SELECT 1 FROM utilisateurs WHERE email=?", (email,)).fetchone():
            raise ValueError("un compte existe déjà pour cette adresse dans la base centrale")
        cur = cnx.execute("INSERT INTO utilisateurs(entreprise_id, email, mdp_hash, role, actif, cree_le, dernier_acces_le) VALUES (?,?,?,?,?,?,?)",
                          (entreprise_id, u["email"], u["mdp_hash"], role, int(u["actif"]), u["cree_le"], u["dernier_acces_le"]))
        cnx.commit()
        return cur.lastrowid
    finally:
        cnx.close()
