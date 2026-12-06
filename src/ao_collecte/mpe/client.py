"""Client HTTP lecture seule pour une plateforme MPE.

- ``requests.Session`` (cookies ``PHPSESSID``/``SERVERID`` conservés), User-Agent explicite ;
- pause de politesse entre requêtes, nouvelle tentative simple sur erreur réseau ;
- liste blanche : seuls les GET vers la plateforme et les POST de postback PRADO autorisés
  (:mod:`ao_collecte.mpe.prado`) sont possibles. Aucun identifiant n'est utilisé.
"""
from __future__ import annotations

import logging
import time

import requests

from . import prado
from .modele import PlateformeMpe

log = logging.getLogger(__name__)

UA = "ao-collecte/0.1 (veille appels d'offres ; lecture seule)"
_URLS_INTERDITES = (
    "DemandeTelechargementDce", "DownloadReglement", "DownloadComplement", "InscriptionBourse",
    "/login", "logout", "panierEntreprise", "GestionRecherches", "EntrepriseModal",
)


class UrlInterdite(Exception):
    pass


class ClientMpe:
    def __init__(self, plateforme: PlateformeMpe, session: requests.Session | None = None,
                 timeout: float = 60.0, tentatives: int = 2):
        self.plateforme = plateforme
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = UA
        self.timeout = timeout
        self.tentatives = tentatives
        self._derniere_requete = 0.0
        self.nb_requetes = 0

    # ---- garde-fous --------------------------------------------------------------------------
    def _verifier_url(self, url: str) -> None:
        if not url.startswith(self.plateforme.base_url):
            raise UrlInterdite(f"hors plateforme : {url}")
        if any(m in url for m in _URLS_INTERDITES):
            raise UrlInterdite(f"URL interdite (écriture/retrait/compte) : {url}")

    def _politesse(self) -> None:
        attente = self.plateforme.delai_requetes_s - (time.monotonic() - self._derniere_requete)
        if attente > 0:
            time.sleep(attente)

    def _envoyer(self, methode: str, url: str, **kw) -> requests.Response:
        self._verifier_url(url)
        derniere_erreur = None
        for essai in range(1, self.tentatives + 1):
            self._politesse()
            try:
                rep = self.session.request(methode, url, timeout=self.timeout, **kw)
                self._derniere_requete = time.monotonic()
                self.nb_requetes += 1
                rep.raise_for_status()
                rep.encoding = rep.encoding or "utf-8"
                log.debug("%s %s -> %s (%d octets)", methode, url, rep.status_code, len(rep.content))
                return rep
            except requests.RequestException as exc:  # réseau / 5xx
                derniere_erreur = exc
                log.warning("échec %s %s (essai %d/%d) : %s", methode, url, essai, self.tentatives, exc)
                time.sleep(2 * essai)
        raise derniere_erreur  # type: ignore[misc]

    # ---- API ---------------------------------------------------------------------------------
    def get(self, url: str) -> str:
        return self._envoyer("GET", url).text

    def get_octets(self, url: str) -> bytes:
        return self._envoyer("GET", url).content

    def postback(self, url: str, page_html: str, cible: str, valeurs: dict[str, str] | None = None) -> str:
        """Rejoue un postback PRADO (pagination, tri, lancer la recherche) sur ``url``."""
        corps = prado.charge_postback(page_html, cible, valeurs)
        return self._envoyer("POST", url, data=corps).text
