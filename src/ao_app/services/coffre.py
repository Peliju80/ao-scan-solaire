"""Coffre des identifiants de plateformes (AWS Solutions, e-marchespublics) — chiffrement réversible **authentifié**, par entreprise.

Phase 2 (19/09/2026) : fondation **non branchée** sur le fonctionnement courant (le bouton de recherche reste en mode ``.env``).

Principes :
- clé : ``AO_CREDENTIALS_KEY`` (clé Fernet, 32 octets base64 url-safe), fournie **uniquement** par la configuration / l'environnement
  (:meth:`Coffre.depuis_config`) ou injectée explicitement (tests : clés temporaires en mémoire). Jamais écrite en base, jamais
  journalisée, jamais dans ``repr`` ;
- algorithme : ``cryptography.fernet`` (AES-128-CBC + HMAC-SHA256, jeton versionné et horodaté) — toute altération ou mauvaise clé =
  ``InvalidToken`` → :class:`DechiffrementRefuse` ;
- **liaison** du chiffré à son propriétaire : le clair est un JSON ``{"e": entreprise_id, "p": plateforme, "t": "login"|"mdp", "v": valeur}``
  vérifié à la lecture → un blob déplacé (autre entreprise, autre plateforme, autre type) est refusé (:class:`BlobDeplace`) ;
- rotation : plusieurs clés acceptées en lecture (``MultiFernet``), la première chiffre ; ``version_cle`` par ligne ;
  :meth:`Coffre.rechiffrer_tout` réécrit avec la clé courante ;
- les valeurs déchiffrées ne sont renvoyées que par :meth:`lire_pour_connexion` / :meth:`fermeture` (au moment de la connexion) ;
  :meth:`etat` ne déchiffre rien et ne renvoie que ``login_masque``.

Le module ``cryptography`` est importé **paresseusement** : l'application démarre sans lui tant que le coffre n'est pas utilisé.
"""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Callable, Optional, Sequence

from ..config import Config
from ..persistance.central import PLATEFORMES_A_COMPTE, ouvrir_central
from .normalisation import maintenant_iso

TYPES = ("login", "mdp")
RESULTATS_TEST = ("ok", "refuse", "captcha", "erreur_reseau", "erreur")
IdentifiantsFn = Callable[[], tuple[str, str]]


class ErreurCoffre(RuntimeError):
    """Base des erreurs du coffre. Aucun message ne contient de valeur secrète ni de clé."""


class CleAbsente(ErreurCoffre):
    """``AO_CREDENTIALS_KEY`` non définie."""


class CleInvalide(ErreurCoffre):
    """Clé mal formée (pas une clé Fernet : 32 octets base64 url-safe)."""


class DechiffrementRefuse(ErreurCoffre):
    """Jeton altéré ou chiffré avec une clé inconnue du coffre."""


class BlobDeplace(ErreurCoffre):
    """Le contenu déchiffré n'appartient pas à (entreprise, plateforme, type) demandé : ligne déplacée ou falsifiée."""


class CompteInexistant(ErreurCoffre):
    """Aucun compte enregistré pour cette entreprise et cette plateforme."""


class DependanceAbsente(ErreurCoffre):
    """Le module ``cryptography`` n'est pas installé (``pip install -r requirements-web.txt``)."""


def _fernet():
    try:
        from cryptography.fernet import Fernet, InvalidToken, MultiFernet
    except ImportError as exc:                              # pragma: no cover - dépend de l'installation
        raise DependanceAbsente("module cryptography absent : pip install -r requirements-web.txt") from exc
    return Fernet, InvalidToken, MultiFernet


def generer_cle() -> str:
    """Clé Fernet neuve (chaîne ASCII). Réservée aux tests et à la future commande d'installation — jamais appelée par l'application."""
    Fernet, _, _ = _fernet()
    return Fernet.generate_key().decode("ascii")


def masquer_login(login: str) -> str:
    """Affichage déterministe sans le login complet : ``jean@example.fr`` → ``j***@e***.fr`` ; ``jdupont`` → ``j***``."""
    login = (login or "").strip()
    if not login:
        return "***"
    if "@" in login:
        local, _, domaine = login.rpartition("@")
        if "." in domaine:
            nom, _, tld = domaine.rpartition(".")
            return f"{local[:1]}***@{nom[:1]}***.{tld}"
        return f"{local[:1]}***@{domaine[:1]}***"
    return f"{login[:1]}***"


def _verifier_plateforme(plateforme: str) -> str:
    if plateforme not in PLATEFORMES_A_COMPTE:
        raise ValueError(f"plateforme sans compte : {plateforme!r} (attendu : {', '.join(PLATEFORMES_A_COMPTE)})")
    return plateforme


def _etat_vide(plateforme: str) -> dict:
    return {"plateforme": plateforme, "configure": False, "login_masque": None, "version_cle": None, "cree_le": None,
            "modifie_le": None, "modifie_par_utilisateur_id": None, "dernier_test_le": None, "dernier_test_resultat": None}


def etat_compte(chemin_central: str | Path, entreprise_id: int, plateforme: str) -> dict:
    """État affichable d'un compte **sans clé et sans déchiffrement** (page « Mes plateformes » même si ``AO_CREDENTIALS_KEY`` manque) :
    jamais le login complet, jamais le mot de passe."""
    _verifier_plateforme(plateforme)
    if not Path(str(chemin_central)).is_file() and str(chemin_central) != ":memory:":
        return _etat_vide(plateforme)
    cnx = ouvrir_central(chemin_central)
    try:
        l = cnx.execute("SELECT * FROM comptes_plateformes WHERE entreprise_id=? AND plateforme=?", (entreprise_id, plateforme)).fetchone()
    finally:
        cnx.close()
    if l is None:
        return _etat_vide(plateforme)
    return {"plateforme": plateforme, "configure": True, "login_masque": l["login_masque"], "version_cle": l["version_cle"],
            "cree_le": l["cree_le"], "modifie_le": l["modifie_le"], "modifie_par_utilisateur_id": l["modifie_par_utilisateur_id"],
            "dernier_test_le": l["dernier_test_le"], "dernier_test_resultat": l["dernier_test_resultat"]}


def etats_comptes(chemin_central: str | Path, entreprise_id: int) -> dict[str, dict]:
    return {pf: etat_compte(chemin_central, entreprise_id, pf) for pf in PLATEFORMES_A_COMPTE}


def retirer_compte(chemin_central: str | Path, entreprise_id: int, plateforme: str) -> bool:
    """Supprime la ligne chiffrée (entreprise, plateforme) — sans clé (aucun déchiffrement nécessaire). Aucun effet ailleurs."""
    _verifier_plateforme(plateforme)
    cnx = ouvrir_central(chemin_central)
    try:
        cur = cnx.execute("DELETE FROM comptes_plateformes WHERE entreprise_id=? AND plateforme=?", (entreprise_id, plateforme))
        cnx.commit()
        return bool(cur.rowcount)
    finally:
        cnx.close()


class Coffre:
    """Accès aux ``comptes_plateformes`` de la base centrale. ``cles`` : la première chiffre, toutes déchiffrent (rotation)."""

    def __init__(self, chemin_central: str | Path, cles: str | Sequence[str], version_cle: int = 1):
        self.chemin = chemin_central
        self.version_cle = int(version_cle)
        liste = [cles] if isinstance(cles, str) else list(cles)
        liste = [c.strip() if isinstance(c, str) else c for c in liste]
        if not liste or not liste[0]:
            raise CleAbsente("AO_CREDENTIALS_KEY absente : définir la clé du coffre dans .env (jamais dans le code ni dans Git)")
        Fernet, self._InvalidToken, MultiFernet = _fernet()
        fernets = []
        for i, c in enumerate(liste):
            try:
                fernets.append(Fernet(c.encode("ascii") if isinstance(c, str) else c))
            except (ValueError, TypeError, AttributeError):
                raise CleInvalide(f"clé n° {i + 1} du coffre invalide : une clé Fernet est attendue (32 octets base64 url-safe)") from None
        self._multi = MultiFernet(fernets)
        self._nb_cles = len(fernets)
        del liste, fernets

    @classmethod
    def depuis_config(cls, config: Config, cles_anciennes: Sequence[str] = (), version_cle: int = 1) -> "Coffre":
        """Clé lue par ``Config`` (environnement puis ``.env`` : ``AO_CREDENTIALS_KEY``)."""
        if not config.cle_coffre:
            raise CleAbsente("AO_CREDENTIALS_KEY absente : définir la clé du coffre dans .env (jamais dans le code ni dans Git)")
        return cls(config.central, [config.cle_coffre, *cles_anciennes], version_cle=version_cle)

    def __repr__(self) -> str:      # jamais de clé
        return f"<Coffre base={Path(str(self.chemin)).name} cles={self._nb_cles} version_cle={self.version_cle}>"

    # ---- chiffrement ---------------------------------------------------------------------------------------------
    def _chiffrer(self, entreprise_id: int, plateforme: str, type_: str, valeur: str) -> bytes:
        clair = json.dumps({"e": int(entreprise_id), "p": plateforme, "t": type_, "v": valeur}, ensure_ascii=False).encode("utf-8")
        try:
            return self._multi.encrypt(clair)
        finally:
            clair = None  # type: ignore[assignment]

    def _dechiffrer(self, jeton: bytes, entreprise_id: int, plateforme: str, type_: str) -> str:
        try:
            clair = self._multi.decrypt(bytes(jeton))
        except self._InvalidToken:
            raise DechiffrementRefuse(f"déchiffrement refusé pour {plateforme} / entreprise {entreprise_id} : clé inconnue ou jeton altéré") from None
        try:
            d = json.loads(clair.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise BlobDeplace(f"contenu inattendu pour {plateforme} / entreprise {entreprise_id}") from None
        finally:
            clair = None  # type: ignore[assignment]
        if not isinstance(d, dict) or d.get("e") != int(entreprise_id) or d.get("p") != plateforme or d.get("t") != type_ or not isinstance(d.get("v"), str):
            raise BlobDeplace(f"blob {type_} refusé : il n'appartient pas à ({plateforme}, entreprise {entreprise_id}) — ligne déplacée ou falsifiée")
        return d["v"]

    # ---- écriture -------------------------------------------------------------------------------------------------
    def definir(self, entreprise_id: int, plateforme: str, login: str, mot_de_passe: str, utilisateur_id: int | None = None) -> None:
        """Crée ou remplace le compte (entreprise, plateforme). Les deux valeurs sont obligatoires ; rien n'est journalisé."""
        _verifier_plateforme(plateforme)
        if not isinstance(login, str) or not login.strip() or not isinstance(mot_de_passe, str) or not mot_de_passe:
            raise ValueError("login et mot de passe obligatoires")
        login = login.strip()
        quand = maintenant_iso()
        cnx = ouvrir_central(self.chemin)
        try:
            if not cnx.execute("SELECT 1 FROM entreprises WHERE id=?", (entreprise_id,)).fetchone():
                raise ValueError(f"entreprise inconnue : {entreprise_id}")
            cnx.execute(
                "INSERT INTO comptes_plateformes(entreprise_id, plateforme, login_chiffre, mdp_chiffre, login_masque, version_cle, cree_le, modifie_le, modifie_par_utilisateur_id) "
                "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(entreprise_id, plateforme) DO UPDATE SET login_chiffre=excluded.login_chiffre, "
                "mdp_chiffre=excluded.mdp_chiffre, login_masque=excluded.login_masque, version_cle=excluded.version_cle, modifie_le=excluded.modifie_le, "
                "modifie_par_utilisateur_id=excluded.modifie_par_utilisateur_id, dernier_test_le=NULL, dernier_test_resultat=NULL",
                (entreprise_id, plateforme, self._chiffrer(entreprise_id, plateforme, "login", login),
                 self._chiffrer(entreprise_id, plateforme, "mdp", mot_de_passe), masquer_login(login), self.version_cle, quand, quand, utilisateur_id))
            cnx.commit()
        finally:
            cnx.close()
            login = mot_de_passe = None  # type: ignore[assignment]

    def modifier(self, entreprise_id: int, plateforme: str, login: str | None = None, mot_de_passe: str | None = None,
                 utilisateur_id: int | None = None) -> bool:
        """Modification partielle d'un compte existant : une valeur vide / ``None`` = **conservée**, une valeur renseignée = remplacée.
        L'ancienne valeur conservée est relue en mémoire le temps du rechiffrement, jamais renvoyée. ``False`` si rien à modifier."""
        _verifier_plateforme(plateforme)
        login = (login or "").strip()
        mot_de_passe = mot_de_passe or ""
        if not login and not mot_de_passe:
            return False
        ancien_login, ancien_mdp = self.lire_pour_connexion(entreprise_id, plateforme)      # CompteInexistant si absent
        try:
            self.definir(entreprise_id, plateforme, login or ancien_login, mot_de_passe or ancien_mdp, utilisateur_id=utilisateur_id)
        finally:
            ancien_login = ancien_mdp = login = mot_de_passe = None  # type: ignore[assignment]
        return True

    def retirer(self, entreprise_id: int, plateforme: str) -> bool:
        return retirer_compte(self.chemin, entreprise_id, plateforme)

    def noter_test(self, entreprise_id: int, plateforme: str, resultat: str) -> bool:
        """Résultat d'un test de connexion (mot-code seulement, jamais de message brut)."""
        _verifier_plateforme(plateforme)
        if resultat not in RESULTATS_TEST:
            raise ValueError(f"résultat de test inconnu : {resultat!r}")
        cnx = ouvrir_central(self.chemin)
        try:
            cur = cnx.execute("UPDATE comptes_plateformes SET dernier_test_le=?, dernier_test_resultat=? WHERE entreprise_id=? AND plateforme=?",
                              (maintenant_iso(), resultat, entreprise_id, plateforme))
            cnx.commit()
            return bool(cur.rowcount)
        finally:
            cnx.close()

    # ---- lecture -------------------------------------------------------------------------------------------------
    def _ligne(self, cnx: sqlite3.Connection, entreprise_id: int, plateforme: str) -> Optional[sqlite3.Row]:
        return cnx.execute("SELECT * FROM comptes_plateformes WHERE entreprise_id=? AND plateforme=?", (entreprise_id, plateforme)).fetchone()

    def lire_pour_connexion(self, entreprise_id: int, plateforme: str) -> tuple[str, str]:
        """``(login, mot_de_passe)`` en clair — à n'appeler qu'au moment de la connexion, sans conserver le résultat."""
        _verifier_plateforme(plateforme)
        cnx = ouvrir_central(self.chemin)
        try:
            l = self._ligne(cnx, entreprise_id, plateforme)
        finally:
            cnx.close()
        if l is None:
            raise CompteInexistant(f"aucun compte {plateforme} pour l'entreprise {entreprise_id}")
        return (self._dechiffrer(l["login_chiffre"], entreprise_id, plateforme, "login"),
                self._dechiffrer(l["mdp_chiffre"], entreprise_id, plateforme, "mdp"))

    def fermeture(self, entreprise_id: int, plateforme: str) -> IdentifiantsFn:
        """Fermeture ``() -> (login, mdp)`` pour ``ContexteConnexion`` / ``identifiants_fn`` : lit et déchiffre **au moment de l'appel**."""
        _verifier_plateforme(plateforme)

        def lire() -> tuple[str, str]:
            return self.lire_pour_connexion(entreprise_id, plateforme)
        return lire

    def etat(self, entreprise_id: int, plateforme: str) -> dict:
        """État affichable : jamais le login complet, jamais le mot de passe, aucun déchiffrement (= :func:`etat_compte`)."""
        return etat_compte(self.chemin, entreprise_id, plateforme)

    def etats(self, entreprise_id: int) -> dict[str, dict]:
        return {pf: self.etat(entreprise_id, pf) for pf in PLATEFORMES_A_COMPTE}

    # ---- rotation -------------------------------------------------------------------------------------------------
    def rechiffrer_tout(self) -> int:
        """Rotation : relit chaque compte avec l'ensemble des clés, réécrit avec la clé courante et ``self.version_cle``.
        Transactionnel : une ligne illisible (clé inconnue, blob déplacé) annule tout."""
        cnx = ouvrir_central(self.chemin)
        n = 0
        try:
            cnx.execute("BEGIN")
            for l in cnx.execute("SELECT id, entreprise_id, plateforme, login_chiffre, mdp_chiffre FROM comptes_plateformes ORDER BY id").fetchall():
                e, pf = l["entreprise_id"], l["plateforme"]
                login = self._dechiffrer(l["login_chiffre"], e, pf, "login")
                mdp = self._dechiffrer(l["mdp_chiffre"], e, pf, "mdp")
                cnx.execute("UPDATE comptes_plateformes SET login_chiffre=?, mdp_chiffre=?, version_cle=?, modifie_le=? WHERE id=?",
                            (self._chiffrer(e, pf, "login", login), self._chiffrer(e, pf, "mdp", mdp), self.version_cle, maintenant_iso(), l["id"]))
                login = mdp = None  # type: ignore[assignment]
                n += 1
            cnx.execute("COMMIT")
            return n
        except Exception:
            cnx.execute("ROLLBACK")
            raise
        finally:
            cnx.close()


_RX_CLE = re.compile(r"^[A-Za-z0-9_-]{43}=$")


def cle_semble_valide(cle: str) -> bool:
    """Contrôle de forme sans instancier Fernet (diagnostic futur ; ne journalise rien)."""
    return bool(cle) and bool(_RX_CLE.match(cle.strip()))
