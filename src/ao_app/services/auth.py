"""Authentification de **notre** application (sans aucun rapport avec les comptes des plateformes).

- e-mail (normalisé en minuscules) + mot de passe ;
- hachage ``hashlib.scrypt`` (bibliothèque standard, sel aléatoire 16 octets, n=2^15, r=8, p=1), comparaison en temps
  constant ; le mot de passe n'est jamais stocké ni journalisé ;
- pas d'inscription publique : le premier compte est créé par la CLI (``python scripts/appli.py utilisateur creer <email>``) ;
- frein simple contre la force brute : après 5 échecs consécutifs pour un e-mail, attente de 60 s (en mémoire du processus).
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from typing import Optional

from ..config import Config
from ..persistance import ouvrir_app
from .normalisation import maintenant_iso

_N, _R, _P, _SEL_OCTETS, _LONGUEUR = 2 ** 15, 8, 1, 16, 64
_MAXMEM = 128 * 1024 * 1024        # scrypt n=2^15, r=8 ≈ 34 Mo (au-dessus de la limite OpenSSL par défaut de 32 Mo)
MAX_ECHECS, DELAI_BLOCAGE_S = 5, 60


def hacher(mot_de_passe: str) -> str:
    sel = secrets.token_bytes(_SEL_OCTETS)
    h = hashlib.scrypt(mot_de_passe.encode("utf-8"), salt=sel, n=_N, r=_R, p=_P, dklen=_LONGUEUR, maxmem=_MAXMEM)
    return f"scrypt${_N}${_R}${_P}${sel.hex()}${h.hex()}"


def verifier(mot_de_passe: str, empreinte: str) -> bool:
    try:
        algo, n, r, p, sel, h = empreinte.split("$")
        if algo != "scrypt":
            return False
        calc = hashlib.scrypt(mot_de_passe.encode("utf-8"), salt=bytes.fromhex(sel), n=int(n), r=int(r), p=int(p), dklen=len(h) // 2, maxmem=_MAXMEM)
        return hmac.compare_digest(calc.hex(), h)
    except (ValueError, TypeError):
        return False


def normaliser_email(email: str) -> str:
    return (email or "").strip().lower()


class Utilisateurs:
    def __init__(self, config: Config):
        self.config = config
        self._echecs: dict[str, tuple[int, float]] = {}      # email → (nb échecs, horodatage du dernier)
        self._verrou = threading.Lock()

    def creer(self, email: str, mot_de_passe: str) -> int:
        email = normaliser_email(email)
        if "@" not in email or len(email) < 5:
            raise ValueError("adresse e-mail invalide")
        if len(mot_de_passe) < 8:
            raise ValueError("mot de passe trop court (8 caractères minimum)")
        cnx = ouvrir_app(self.config.db)
        try:
            if cnx.execute("SELECT 1 FROM utilisateurs WHERE email=?", (email,)).fetchone():
                raise ValueError("un compte existe déjà pour cette adresse")
            cur = cnx.execute("INSERT INTO utilisateurs(email, mdp_hash, cree_le, actif) VALUES (?,?,?,1)", (email, hacher(mot_de_passe), maintenant_iso()))
            cnx.commit()
            return cur.lastrowid
        finally:
            cnx.close()

    def changer_mot_de_passe(self, email: str, mot_de_passe: str) -> bool:
        if len(mot_de_passe) < 8:
            raise ValueError("mot de passe trop court (8 caractères minimum)")
        cnx = ouvrir_app(self.config.db)
        try:
            cur = cnx.execute("UPDATE utilisateurs SET mdp_hash=? WHERE email=?", (hacher(mot_de_passe), normaliser_email(email)))
            cnx.commit()
            return bool(cur.rowcount)
        finally:
            cnx.close()

    def lister(self) -> list[dict]:
        cnx = ouvrir_app(self.config.db)
        try:
            return [dict(r) for r in cnx.execute("SELECT id, email, cree_le, actif, dernier_acces_le FROM utilisateurs ORDER BY id")]
        finally:
            cnx.close()

    def nombre(self) -> int:
        cnx = ouvrir_app(self.config.db)
        try:
            return cnx.execute("SELECT count(*) FROM utilisateurs").fetchone()[0]
        finally:
            cnx.close()

    def est_actif(self, utilisateur_id) -> bool:
        """Revalidation à chaque requête (middleware) : compte existant et ``actif = 1``. Un compte désactivé ou supprimé
        perd sa session immédiatement, sans attendre l'expiration du cookie (12 h)."""
        if utilisateur_id is None:
            return False
        cnx = ouvrir_app(self.config.db)
        try:
            u = cnx.execute("SELECT actif FROM utilisateurs WHERE id=?", (utilisateur_id,)).fetchone()
            return bool(u) and bool(u["actif"])
        finally:
            cnx.close()

    def bloque_jusqua(self, email: str) -> float:
        with self._verrou:
            nb, quand = self._echecs.get(normaliser_email(email), (0, 0.0))
        return quand + DELAI_BLOCAGE_S if nb >= MAX_ECHECS and time.monotonic() < quand + DELAI_BLOCAGE_S else 0.0

    def authentifier(self, email: str, mot_de_passe: str) -> Optional[dict]:
        """Renvoie l'utilisateur ({id, email}) ou None. Message d'échec volontairement neutre côté interface."""
        email = normaliser_email(email)
        if self.bloque_jusqua(email):
            return None
        cnx = ouvrir_app(self.config.db)
        try:
            u = cnx.execute("SELECT id, email, mdp_hash, actif FROM utilisateurs WHERE email=?", (email,)).fetchone()
            ok = bool(u) and bool(u["actif"]) and verifier(mot_de_passe, u["mdp_hash"])
            if not ok and not u:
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
        return {"id": u["id"], "email": u["email"]} if ok else None
