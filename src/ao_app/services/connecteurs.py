"""Registre des connecteurs pour l'orchestrateur — reproduit **exactement** les options de ``scripts/collecter.py``.

Chaque descripteur sait : construire le client HTTP de la plateforme (injecté pour lire ``nb_requetes`` en direct),
construire les options par défaut à partir du profil interne, charger l'état précédent depuis le suivi (clés actives à
vérifier, backlog EMP/AWS) et appeler le connecteur validé. Aucune logique de collecte ici ; aucune modification des
connecteurs.

PLACE : ``conserver="toutes"`` (option existante) pour que les consultations examinées puis rejetées soient visibles par
le journal ``examens`` — sans requête réseau supplémentaire (le filtre s'applique après toutes les requêtes ; les fiches
ne sont lues que pour les retenues). Le suivi ne reçoit que les retenues + les clés vérifiées, comme avec
``conserver="retenues"`` (même ensemble ``garder`` que ``CollecteurMpe.collecter``).

Identifiants des plateformes à compte (19/09/2026, préparation multi-entreprise) : chaque descripteur reçoit le
:class:`~ao_app.services.contexte_connexion.ContexteConnexion` de la campagne.
- contexte **par défaut** : clients construits exactement comme avant (AWS lit ``.env`` via ``AuthKeycloak``, EMP construit
  lui-même son client connecté si ``EMP_*`` existent) ;
- contexte **explicite** : AWS reçoit ``AuthKeycloak(identifiants_fn=…)`` (ou une fermeture qui refuse → ``authentification KO``
  sans toucher ``.env``) ; EMP reçoit un ``ClientEmpPrive(identifiants_fn=…)`` par le point d'injection existant de
  ``collecter_emp`` (aucune modification du connecteur), ou ``utiliser_compte=False`` s'il n'y a pas de compte — jamais le
  chemin implicite qui lirait ``.env``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

import requests

from ao_collecte.achatpublic.client import ClientAchatpublic
from ao_collecte.aws.auth import AuthKeycloak
from ao_collecte.aws.client import ClientAws
from ao_collecte.connecteurs import achatpublic, ain, aws, emp, place
from ao_collecte.emp.client import ClientEmp
from ao_collecte.emp.prive import ClientEmpPrive
from ao_collecte.mpe.client import ClientMpe
from ao_collecte.mpe.collecte import OptionsCollecte, ResultatCollecte
from ao_collecte.profil_metier import ProfilMetier
from ao_collecte.suivi import Suivi

from .contexte_connexion import ContexteConnexion, refus_compte_absent

ORDRE_DEFAUT = ["ain", "aws", "place", "emp", "achatpublic"]


@dataclass
class Execution:
    resultat: ResultatCollecte
    cles_pour_suivi: Optional[set[str]] = None      # None = toutes les consultations du résultat vont au suivi


@dataclass
class Descripteur:
    code: str
    nom: str
    plateforme: Any                                             # objet Plateforme* (declarer_plateforme)
    construire_client: Callable[[ContexteConnexion], Any]       # client HTTP de la plateforme, selon le contexte de connexion
    executer: Callable[[ProfilMetier, Any, Optional[Suivi], ContexteConnexion], Execution]


def _ain(profil: ProfilMetier, client: Any, suivi: Optional[Suivi], contexte: ContexteConnexion) -> Execution:
    return Execution(ain.collecter_ain(profil, OptionsCollecte(), client=client))


def _place(profil: ProfilMetier, client: Any, suivi: Optional[Suivi], contexte: ContexteConnexion) -> Execution:
    options = OptionsCollecte(mode_liste="recherche", criteres_recherche=place.criteres_depuis_profil(profil), conserver="toutes")
    cles = [l["cle"] for l in suivi.lister(plateforme="place", etat="active")] if suivi else []
    res = place.collecter_place(profil, options, client=client, cles_a_verifier=cles)
    garder = {c.cle for c in res.retenues} | set(cles)
    return Execution(res, cles_pour_suivi=garder)


def _achatpublic(profil: ProfilMetier, client: Any, suivi: Optional[Suivi], contexte: ContexteConnexion) -> Execution:
    options = achatpublic.options_achatpublic(profil, completer_fiche="candidates", lire_avis="alloties", mots_cles_serveur=False)
    cles = [l["cle"] for l in suivi.lister(plateforme="achatpublic", etat="active")] if suivi else []
    return Execution(achatpublic.collecter_achatpublic(profil, options, client=client, cles_a_verifier=cles))


def _emp(profil: ProfilMetier, client: Any, suivi: Optional[Suivi], contexte: ContexteConnexion) -> Execution:
    options = emp.options_emp(profil, quota_avis=None, ouvrir_avis=True)
    etat = emp.etat_precedent_depuis_suivi(suivi) if suivi else None
    if not contexte.explicite:
        # comportement historique : le connecteur décide lui-même (client connecté si EMP_* dans .env, sinon public)
        return Execution(emp.collecter_emp(profil, options, client=client, etat_precedent=etat))
    fn = contexte.fermeture("emp")
    if fn is None:
        options.utiliser_compte = False          # aucun compte : mode public, le connecteur ne consulte jamais .env
        return Execution(emp.collecter_emp(profil, options, client=client, etat_precedent=etat))
    # point d'injection existant de collecter_emp : même compteur de quota que le client public, identifiants par fermeture
    prive = ClientEmpPrive(emp.PLATEFORME_EMP, quota=getattr(client, "quota", None), identifiants_fn=fn)
    return Execution(emp.collecter_emp(profil, options, client=client, etat_precedent=etat, client_prive=prive))


def _aws(profil: ProfilMetier, client: Any, suivi: Optional[Suivi], contexte: ContexteConnexion) -> Execution:
    options = aws.options_aws(profil, ouvrir_avis=True)
    etat = aws.etat_precedent_depuis_suivi(suivi) if suivi else None
    cles = aws.cles_actives_depuis_suivi(suivi) if suivi else None
    return Execution(aws.collecter_aws(profil, options, client=client, etat_precedent=etat, cles_a_verifier=cles))


def client_aws(contexte: ContexteConnexion) -> ClientAws:
    """Contexte par défaut : ``ClientAws`` historique (``AuthKeycloak`` lit ``.env``). Contexte explicite : la fermeture fournie,
    ou une fermeture qui refuse (``CompteAbsent``) — dans les deux cas la fonction module ``identifiants()`` n'est jamais appelée."""
    if not contexte.explicite:
        return ClientAws(aws.PLATEFORME_AWS)
    session = requests.Session()
    auth = AuthKeycloak(aws.PLATEFORME_AWS, session, identifiants_fn=contexte.fermeture("aws") or refus_compte_absent("AWS Solutions"))
    return ClientAws(aws.PLATEFORME_AWS, auth=auth, session=session)


DESCRIPTEURS: dict[str, Descripteur] = {
    "ain": Descripteur("ain", "Ain", ain.PLATEFORME_AIN, lambda contexte: ClientMpe(ain.PLATEFORME_AIN), _ain),
    "aws": Descripteur("aws", "AWS Solutions", aws.PLATEFORME_AWS, client_aws, _aws),
    "place": Descripteur("place", "PLACE", place.PLATEFORME_PLACE, lambda contexte: ClientMpe(place.PLATEFORME_PLACE), _place),
    "emp": Descripteur("emp", "e-marchespublics", emp.PLATEFORME_EMP, lambda contexte: ClientEmp(emp.PLATEFORME_EMP), _emp),
    "achatpublic": Descripteur("achatpublic", "Achatpublic", achatpublic.PLATEFORME_ACHATPUBLIC,
                               lambda contexte: ClientAchatpublic(achatpublic.PLATEFORME_ACHATPUBLIC), _achatpublic),
}
