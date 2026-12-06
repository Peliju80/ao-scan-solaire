"""Client HTTP lecture seule pour AWS Solutions : API JSON de recherche (jeton Bearer) + pages d'avis publiques.

Garde-fous (toute requête hors liste est refusée **avant** envoi — ``UrlInterdite``) :
- **liste blanche** :
    POST ``<base>/auth/realms/<realm>/protocol/openid-connect/token``  (connexion / refresh — via :class:`AuthKeycloak`)
    POST ``<base>/apiSelenee/apiSearch/searchConsultations``            (recherche TEMPORAIRE : rien n'est enregistré côté compte —
                                                                        vérifié dans le bundle JS pendant l'audit)
    GET  pages d'avis publiques (hôtes ``marches-publics.info``, ``aws-achat.info``, ``marchespublics-eurolegales.com`` et leurs
         sous-domaines) : chemins ``/Annonces/<ref>.htm`` ou ``/avis/index.cfm?fuseaction=pub.affPublication…`` uniquement ;
- **liste noire prioritaire** (79 routes d'écriture relevées dans le bundle + actions des sites AWS) : notifications, contacts,
  profil, entreprise (tiers), abonnements, alertes, favoris, canaux/salons, correspondance, questions (``entCom``), dépôt
  (``demat``, ``prepaDepot``), retrait/DCE/RC (``dematEnt``, ``dce.dRC``), téléchargements, CAPTCHA, connexion navigateur, déconnexion.
- détection de CAPTCHA sur toute page HTML reçue → ``CaptchaRencontre`` (aucune résolution) ;
- politesse (``delai_requetes_s``), User-Agent explicite, nouvelle tentative simple sur erreur réseau, un seul rejeu sur 401
  (jeton renouvelé) ; compteurs ``nb_requetes`` / ``octets_recus`` ; les URL journalisées sont masquées.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Optional
from urllib.parse import urlparse

import requests

from .auth import UA, AuthKeycloak, ErreurAuthentification, masquer
from .plateforme import PLATEFORME_AWS, PlateformeAws

log = logging.getLogger(__name__)

_NOIR = re.compile(r"notification|contact|profil|entreprise|tiers|abonn|alert|favori|channel|salon|inviter|correspond|question|"
                   r"entCom|depos|depot|demat|prepaDepot|candidat|lock|retrait|retire|dce|\bdRC\b|telecharg|download|upload|"
                   r"fileStore|captcha|identif|login|logout|inscription|password|forget|update|modif|miseAjour|save|add|del|"
                   r"remove|create|creer|publier|participer|terminer|refuser|set[A-Z]|convert|intentions|rfi|prevision|"
                   r"donneesEssentielles|nlp|mia", re.I)
_ROUTE_RECHERCHE = "apiSearch/searchConsultations"
_AVIS_CHEMINS = re.compile(r"^/Annonces/[\w.-]+\.htm$|^//?avis/index\.cfm$", re.I)
_AVIS_FUSEACTION = re.compile(r"(?:^|&)fuseaction=pub\.affPublication(?:&|$)", re.I)
_CAPTCHA = re.compile(r"g-recaptcha|recaptcha/api|hcaptcha|turnstile|captcha", re.I)


class UrlInterdite(Exception):
    pass


class CaptchaRencontre(Exception):
    """Une page HTML contenant un CAPTCHA a été reçue : la lecture s'arrête, rien n'est tenté."""


class ClientAws:
    def __init__(self, plateforme: PlateformeAws | None = None, auth: AuthKeycloak | None = None,
                 session: requests.Session | None = None, timeout: float = 90.0, tentatives: int = 2):
        self.plateforme = plateforme or PLATEFORME_AWS
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = UA
        self.auth = auth or AuthKeycloak(self.plateforme, self.session, timeout)
        self.timeout = timeout
        self.tentatives = tentatives
        self._derniere_requete = 0.0
        self.nb_requetes = 0
        self.octets_recus = 0
        self.nb_recherches = 0
        self.nb_avis = 0

    # ---- garde-fous ----------------------------------------------------------------------------
    def _verifier_url(self, url: str, methode: str) -> None:
        u = urlparse(url)
        if u.scheme != "https":
            raise UrlInterdite(f"https obligatoire : {masquer(url)}")
        base = urlparse(self.plateforme.base_url).netloc
        if u.netloc == base:
            if methode == "POST" and url == self.plateforme.url_token():
                return
            if not url.startswith(self.plateforme.url_api("")):
                raise UrlInterdite(f"chemin hors API : {masquer(url)}")
            route = url[len(self.plateforme.url_api("")):].split("?")[0]
            if methode != "POST" or route != _ROUTE_RECHERCHE:
                raise UrlInterdite(f"route interdite (seule la recherche temporaire est autorisée) : {methode} {route}")
            return
        # hôtes d'avis publics : GET seulement, chemin d'avis seulement, liste noire sur toute l'URL
        if methode != "GET":
            raise UrlInterdite(f"seul GET est autorisé hors awsolutions.fr : {masquer(url)}")
        if not any(u.netloc == h or u.netloc.endswith("." + h) for h in self.plateforme.hotes_avis):
            raise UrlInterdite(f"hôte d'avis inconnu : {u.netloc}")
        chemin = u.path
        if not _AVIS_CHEMINS.match(chemin) or (chemin.lower().endswith("index.cfm") and not _AVIS_FUSEACTION.search(u.query)):
            raise UrlInterdite(f"URL externe non autorisée (pas une page d'avis) : {masquer(url)}")
        if _NOIR.search(chemin) or any(_NOIR.search(p) for p in u.query.split("&") if not p.lower().startswith("fuseaction=pub.affpublication")):
            raise UrlInterdite(f"URL externe interdite (lecture seule) : {masquer(url)}")

    def _politesse(self) -> None:
        attente = self.plateforme.delai_requetes_s - (time.monotonic() - self._derniere_requete)
        if attente > 0:
            time.sleep(attente)

    def _envoyer(self, methode: str, url: str, **kw) -> requests.Response:
        self._verifier_url(url, methode)
        derniere: Optional[Exception] = None
        for essai in range(1, self.tentatives + 1):
            self._politesse()
            try:
                rep = self.session.request(methode, url, timeout=self.timeout, **kw)
                self._derniere_requete = time.monotonic()
                self.nb_requetes += 1
                self.octets_recus += len(rep.content)
                log.debug("%s %s -> %s (%d octets)", methode, masquer(url), rep.status_code, len(rep.content))
                return rep
            except requests.RequestException as exc:  # réseau
                derniere = exc
                log.warning("échec %s %s (essai %d/%d) : %s", methode, masquer(url), essai, self.tentatives, exc.__class__.__name__)
                time.sleep(2 * essai)
        raise derniere  # type: ignore[misc]

    # ---- API de recherche -------------------------------------------------------------------------
    def rechercher(self, corps: dict) -> dict:
        """POST ``searchConsultations`` avec le jeton courant ; un 401 provoque un renouvellement forcé du jeton et un seul rejeu."""
        url = self.plateforme.url_recherche()
        for tentative in (1, 2):
            entetes = {"Authorization": "Bearer " + self.auth.jeton(forcer=tentative == 2),
                       "Content-Type": "application/json;charset=UTF-8", "Accept": "application/json"}
            rep = self._envoyer("POST", url, headers=entetes, data=json.dumps(corps, ensure_ascii=False).encode("utf-8"))
            entetes = None  # type: ignore[assignment]
            if rep.status_code == 401 and tentative == 1:
                log.info("AWS : 401 sur la recherche — renouvellement du jeton et rejeu")
                continue
            if rep.status_code == 401:
                raise ErreurAuthentification("recherche refusée (401) malgré un jeton renouvelé")
            if rep.status_code >= 400:
                raise RuntimeError(f"recherche AWS : HTTP {rep.status_code} {masquer(rep.text[:200])}")
            if "json" not in rep.headers.get("content-type", ""):
                raise RuntimeError("recherche AWS : réponse non JSON")
            self.nb_recherches += 1
            return rep.json()
        raise RuntimeError("inatteignable")

    # ---- avis publics -----------------------------------------------------------------------------
    def ouvrir_avis(self, url: str) -> str:
        """GET d'une page d'avis publique (sans jeton, sans cookie de compte). Liste noire appliquée à l'URL demandée et finale."""
        rep = self._envoyer("GET", url, allow_redirects=True)
        self._verifier_url(rep.url, "GET")
        rep.raise_for_status()
        if "charset" not in rep.headers.get("content-type", ""):
            rep.encoding = "utf-8"
        html = rep.text
        if _CAPTCHA.search(html):
            raise CaptchaRencontre(f"CAPTCHA détecté sur {masquer(rep.url)} — aucune résolution tentée")
        self.nb_avis += 1
        return html

    def fermer(self) -> None:
        self.auth.oublier()
        self.session.close()
