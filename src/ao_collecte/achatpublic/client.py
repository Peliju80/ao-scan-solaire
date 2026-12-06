"""Client HTTP lecture seule pour Achatpublic.

- ``requests.Session`` (cookie de session anonyme ``PROD_APC_ID`` conservé : requis par ``affichageAvis``),
  User-Agent explicite, politesse entre requêtes, nouvelle tentative simple sur erreur réseau ;
- liste blanche : seuls les GET vers les pages publiques (accueil, fiche, avis, suggestions CPV) et le POST de
  recherche temporaire ``rechercheCsl.action`` sont possibles. Tout ce qui écrit, télécharge ou touche au
  compte est refusé avant envoi (connexion, sauvegarde de recherche, favoris, retrait/téléchargement de
  DCE/RC, ``getDceDetails``, questions, réponses, messagerie, espace personnel). Aucun identifiant n'existe
  dans ce module.
"""
from __future__ import annotations

import logging
import re
import time
from urllib.parse import urlencode

import requests

from .plateforme import PlateformeAchatpublic

log = logging.getLogger(__name__)

UA = "ao-collecte/0.1 (veille appels d'offres ; lecture seule)"
_URLS_INTERDITES = re.compile(
    r"login|logout|saveRecherche|deleteRecherche|espace/|favori|panier|telecharg|download|getDceDetails|"
    r"repondre|question|messag|depot|coffreFort|compteconfort|inscription|signature|upload", re.I)
_GET_AUTORISES = re.compile(r"/sdm/ent2/gen/(accueil|ficheCsl|rechercheCsl)\.action|/sdm/ent2/pub/affichageAvis\.action|"
                            r"/sdm/test/ajaxSuggest\.do|/robots\.txt")
_POST_AUTORISES = re.compile(r"/sdm/ent2/gen/rechercheCsl\.action$")
_CHAMPS_INTERDITS = re.compile(r"savedRecherche|saveRecherche|login|password|favori|answer", re.I)


class UrlInterdite(Exception):
    pass


class ClientAchatpublic:
    def __init__(self, plateforme: PlateformeAchatpublic, session: requests.Session | None = None,
                 timeout: float = 60.0, tentatives: int = 2):
        self.plateforme = plateforme
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = UA
        self.timeout = timeout
        self.tentatives = tentatives
        self._derniere_requete = 0.0
        self.nb_requetes = 0
        self.octets_recus = 0

    # ---- garde-fous --------------------------------------------------------------------------
    def _verifier_url(self, url: str, methode: str) -> None:
        if not url.startswith(self.plateforme.base_url):
            raise UrlInterdite(f"hors plateforme : {url}")
        chemin = url[len(self.plateforme.base_url):].split("?")[0]
        if _URLS_INTERDITES.search(chemin):
            raise UrlInterdite(f"URL interdite (écriture/retrait/compte) : {url}")
        if methode == "GET" and not _GET_AUTORISES.search(chemin):
            raise UrlInterdite(f"GET non autorisé (hors liste blanche) : {url}")
        if methode == "POST" and not _POST_AUTORISES.search(chemin):
            raise UrlInterdite(f"POST non autorisé (seule la recherche temporaire est permise) : {url}")

    def _politesse(self) -> None:
        attente = self.plateforme.delai_requetes_s - (time.monotonic() - self._derniere_requete)
        if attente > 0:
            time.sleep(attente)

    def _envoyer(self, methode: str, url: str, **kw) -> requests.Response:
        self._verifier_url(url, methode)
        derniere_erreur = None
        for essai in range(1, self.tentatives + 1):
            self._politesse()
            try:
                rep = self.session.request(methode, url, timeout=self.timeout, **kw)
                self._derniere_requete = time.monotonic()
                self.nb_requetes += 1
                self.octets_recus += len(rep.content)
                rep.raise_for_status()
                m = re.search(r"charset=([\w\-]+)", rep.headers.get("content-type", ""))
                rep.encoding = (m.group(1).replace("ISO8859_1", "iso-8859-1") if m else "utf-8")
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

    def post_recherche(self, valeurs: dict[str, str]) -> str:
        """POST du formulaire de recherche **temporaire** (``accept-charset="ISO-8859-15"``). Refuse tout champ de
        sauvegarde / compte."""
        for k in valeurs:
            if _CHAMPS_INTERDITS.search(k):
                raise UrlInterdite(f"champ de formulaire interdit : {k}")
        corps = urlencode(valeurs, encoding="iso-8859-15", errors="replace")
        return self._envoyer("POST", self.plateforme.url_recherche(), data=corps,
                             headers={"Content-Type": "application/x-www-form-urlencoded; charset=ISO-8859-15"}).text
