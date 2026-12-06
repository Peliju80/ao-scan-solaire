"""Construction du :class:`~ao_app.services.contexte_connexion.ContexteConnexion` d'UNE entreprise (phase 3, 19/09/2026).

    entreprise X → coffre → comptes AWS / EMP de X → ContexteConnexion → connecteurs (via ``Orchestrateur.lancer(contexte=…)``)

Trois modes, documentés dans ``DOCUMENTATION/interface/application-v1.md`` §14 :

- **MODE HISTORIQUE** — ``ContexteConnexion.par_defaut()`` : les connecteurs lisent eux-mêmes ``AWS_SOLUTIONS_*`` / ``EMP_*`` dans
  l'environnement ou ``.env``. Réservé à ``scripts/collecter.py`` et ``appli.py campagne`` (CLI) ; [LANCER LA RECHERCHE] et le lanceur
  cron utilisent :func:`contexte_depuis_config` (coffre de l'entreprise) depuis le 19/09/2026 ;
- **MODE ENTREPRISE AVEC COFFRE** — un compte existe dans ``comptes_plateformes`` pour (entreprise, plateforme) : la fermeture du coffre
  est utilisée (lecture + déchiffrement au moment de la connexion seulement). **Le coffre gagne toujours**, fallback ou non ;
- **MODE ENTREPRISE SANS COMPTE** — aucun compte dans le coffre :
    - si ``AO_APP_ENV_FALLBACK_ENTREPRISE`` == ``entreprise_id`` : **fallback historique** pour cette plateforme = les fonctions
      ``identifiants()`` des connecteurs (mêmes lectures qu'en mode historique, aucune écriture dans ``os.environ`` par ce service) ;
    - sinon : AWS = **absent** (``CompteAbsent`` → ``authentification KO``, la campagne continue), EMP = **public** seulement
      (``utiliser_compte = False``). Jamais d'héritage silencieux des identifiants d'une autre entreprise ni du ``.env``.

``AO_APP_ENV_FALLBACK_ENTREPRISE`` vide → aucun fallback pour personne ; valeur non entière → :class:`ConfigurationInvalide` (sans valeur
dans le message). Ce service ne reçoit jamais d'identifiant : seulement ``entreprise_id``, un :class:`~ao_app.services.coffre.Coffre` et la
:class:`~ao_app.config.Config`. Aucun secret n'est lu ici (``coffre.etat()`` ne déchiffre pas) ; rien n'est mis en cache.
"""
from __future__ import annotations

from typing import Optional

from ao_collecte.aws import auth as _aws_auth
from ao_collecte.emp import prive as _emp_prive

from ..config import Config
from ..persistance.central import PLATEFORMES_A_COMPTE, ouvrir_central
from .coffre import Coffre, ErreurCoffre, etat_compte
from .contexte_connexion import ContexteConnexion, IdentifiantsFn

ORIGINE_COFFRE = "coffre"
ORIGINE_ENV = "env_historique"
ORIGINE_ABSENT = "absent"        # AWS sans compte : refus explicite
ORIGINE_PUBLIC = "public"        # EMP sans compte : site public seulement


class ConfigurationInvalide(ValueError):
    """``AO_APP_ENV_FALLBACK_ENTREPRISE`` mal renseignée. Le message ne reproduit pas la valeur."""


class EntrepriseInconnue(ValueError):
    """Entreprise absente de la base centrale ou désactivée."""


class CoffreIndisponible(RuntimeError):
    """Un compte chiffré existe pour l'entreprise mais le coffre ne peut pas être ouvert (``AO_CREDENTIALS_KEY`` absente / invalide,
    ``cryptography`` manquant) : la campagne est refusée — jamais de repli sur d'autres identifiants. Message sans secret."""


def _fallback_aws() -> tuple[str, str]:
    """Mode historique AWS : la fonction du connecteur, résolue à l'appel (environnement puis ``.env``)."""
    return _aws_auth.identifiants()


def _fallback_emp() -> tuple[str, str]:
    """Mode historique EMP : idem (``IdentifiantsAbsents`` → le connecteur reste en mode public, comme avant)."""
    return _emp_prive.identifiants()


FALLBACK_HISTORIQUE: dict[str, IdentifiantsFn] = {"aws": _fallback_aws, "emp": _fallback_emp}


def entreprise_fallback(config: Config) -> Optional[int]:
    """Identifiant de la seule entreprise autorisée au fallback ``.env`` ; ``None`` si la variable est vide."""
    v = (config.env_fallback_entreprise or "").strip()
    if not v:
        return None
    if not v.isdigit() or int(v) <= 0:
        raise ConfigurationInvalide("AO_APP_ENV_FALLBACK_ENTREPRISE doit être l'identifiant entier positif d'une entreprise, ou rester vide")
    return int(v)


def contexte_pour_entreprise(entreprise_id: int, coffre: Coffre | None, config: Config) -> ContexteConnexion:
    """Contexte explicite de l'entreprise : coffre d'abord, fallback historique seulement pour l'entreprise autorisée, sinon absent/public.
    ``coffre=None`` = coffre indisponible : un compte chiffré existant → :class:`CoffreIndisponible` (jamais de repli)."""
    if isinstance(entreprise_id, bool) or not isinstance(entreprise_id, int) or entreprise_id <= 0:
        raise ValueError("entreprise_id doit être un entier positif")
    autorise = entreprise_fallback(config) == entreprise_id            # validation de la variable même si l'entreprise n'est pas concernée
    chemin = coffre.chemin if coffre is not None else config.central
    cnx = ouvrir_central(chemin)
    try:
        e = cnx.execute("SELECT actif FROM entreprises WHERE id=?", (entreprise_id,)).fetchone()
    finally:
        cnx.close()
    if e is None or not e["actif"]:
        raise EntrepriseInconnue(f"entreprise {entreprise_id} inconnue ou désactivée")
    fermetures: dict[str, IdentifiantsFn] = {}
    origines: dict[str, str] = {}
    for pf in PLATEFORMES_A_COMPTE:
        if etat_compte(chemin, entreprise_id, pf)["configure"]:        # aucun déchiffrement ici
            if coffre is None:
                raise CoffreIndisponible(f"un compte {pf} chiffré existe pour cette entreprise mais le coffre est indisponible "
                                         "(AO_CREDENTIALS_KEY absente ou invalide sur le serveur) : campagne refusée, aucun identifiant utilisé")
            fermetures[pf] = coffre.fermeture(entreprise_id, pf)
            origines[pf] = ORIGINE_COFFRE
        elif autorise:
            fermetures[pf] = FALLBACK_HISTORIQUE[pf]
            origines[pf] = ORIGINE_ENV
        else:
            origines[pf] = ORIGINE_ABSENT if pf == "aws" else ORIGINE_PUBLIC
    return ContexteConnexion.explicite_avec(origines=origines, **fermetures)


def contexte_depuis_config(entreprise_id: int, config: Config) -> ContexteConnexion:
    """Chemin de l'application Web : ``entreprise_id`` (session revalidée) → coffre ouvert avec la configuration serveur →
    :func:`contexte_pour_entreprise`. Coffre inutilisable → ``coffre=None`` (refus seulement si un compte chiffré existe)."""
    try:
        coffre: Coffre | None = Coffre.depuis_config(config)
    except ErreurCoffre:
        coffre = None
    return contexte_pour_entreprise(entreprise_id, coffre, config)

