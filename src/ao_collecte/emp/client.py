"""Client HTTP lecture seule pour le site public e-marchespublics (Laravel).

- ``requests.Session`` anonyme (cookies ``laravel_session`` / ``XSRF-TOKEN`` posés par la page région ; le jeton CSRF
  ``_token`` est lu dans ``#paginate[data-csrf]``), User-Agent explicite, politesse, nouvelle tentative simple sur erreur réseau ;
- liste blanche : GET des pages ``/appel-offre/…`` (page région, pages d'avis) et POST de la recherche **temporaire**
  ``/notices/search/update`` (état en session, rien d'enregistré) avec des champs eux-mêmes en liste blanche. Tout le reste
  est refusé avant envoi : connexion, inscription, « Enregistrer ma recherche », DCE (``/dce/captcha``), règlement
  (``/notices/tab/rc``), dépôt, questions, partage, contact ;
- **quota** : au plus ``quota_avis_par_scan`` pages d'avis par scan — compteur :class:`CompteurQuota` **partagé** avec le client
  de l'espace connecté (:mod:`.prive`) : public + connecté confondus, la 21e page n'est jamais demandée. Si le serveur renvoie
  malgré tout la page reCAPTCHA (« pas un robot »), le compteur le note et refuse toute nouvelle ouverture d'avis pour ce scan,
  quel que soit le client. Aucune résolution, aucun renouvellement de session, aucune rotation.

Aucun identifiant n'existe dans ce module (le connecteur ne lit jamais ``EMP_LOGIN`` / ``EMP_PASSWORD``).
"""
from __future__ import annotations

import json
import logging
import re
import time

import requests

from .plateforme import PlateformeEmp

log = logging.getLogger(__name__)

UA = "ao-collecte/0.1 (veille appels d'offres ; lecture seule)"
_URLS_INTERDITES = re.compile(r"login|logout|inscription|enregistr|sauvegard|save|alert|dce|captcha|download|telecharg|"
                              r"depot|deposer|question|partag|contact|favori|notices/tab|attribution|donnee-essentielle|market", re.I)
_GET_AUTORISES = re.compile(r"^/appel-offre(?:/[^/?#]+)*/?$")
_PAGE_AVIS = re.compile(r"^/appel-offre/[^/]+/[^/]+/[^/]+/(?:\d+/\d+|\d+-\d+)$")
_POST_AUTORISES = re.compile(r"^/notices/search/update$")
_CHAMPS_RECHERCHE = {"page", "category", "what", "where", "tri", "notice_type"}


class UrlInterdite(Exception):
    pass


class QuotaAtteint(Exception):
    """Le nombre maximal de pages d'avis pour ce scan est atteint (ou le reCAPTCHA a été rencontré) : on n'ouvre plus rien."""


def est_page_quota(html: str) -> bool:
    """Page servie à la place d'un avis quand le quota anonyme est atteint : aucun onglet, un reCAPTCHA « pas un robot »."""
    return bool(html) and 'id="tabs-1"' not in html and "g-recaptcha" in html


class CompteurQuota:
    """Compteur unique des pages d'avis ouvertes pendant un scan (site public **et** espace connecté)."""

    def __init__(self, maximum: int):
        self.maximum = maximum
        self.ouvertures = 0                 # pages d'avis demandées (toutes sources)
        self.captcha = False                # page reCAPTCHA reçue à la place d'un avis → plus aucune ouverture
        self.par_source: dict[str, int] = {}

    def reserver(self, source: str) -> None:
        """À appeler **avant** d'envoyer la requête : lève ``QuotaAtteint`` plutôt que de demander une page de trop."""
        if self.captcha:
            raise QuotaAtteint("reCAPTCHA déjà rencontré pendant ce scan : aucune nouvelle ouverture d'avis")
        if self.ouvertures >= self.maximum:
            raise QuotaAtteint(f"quota de {self.maximum} pages d'avis atteint pour ce scan")
        self.ouvertures += 1
        self.par_source[source] = self.par_source.get(source, 0) + 1

    def signaler_captcha(self, source: str) -> None:
        self.captcha = True
        raise QuotaAtteint(f"page reCAPTCHA reçue à la place de l'avis ({source}) : arrêt des ouvertures pour ce scan")


class ClientEmp:
    def __init__(self, plateforme: PlateformeEmp, session: requests.Session | None = None,
                 timeout: float = 60.0, tentatives: int = 2, quota: CompteurQuota | None = None):
        self.plateforme = plateforme
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = UA
        self.timeout = timeout
        self.tentatives = tentatives
        self._derniere_requete = 0.0
        self.nb_requetes = 0
        self.octets_recus = 0
        self.quota = quota or CompteurQuota(plateforme.quota_avis_par_scan)
        self.csrf: str | None = None

    # compatibilité : les compteurs sont lus/écrits sur le compteur partagé
    @property
    def ouvertures_avis(self) -> int:
        return self.quota.ouvertures

    @property
    def captcha_rencontre(self) -> bool:
        return self.quota.captcha

    @captcha_rencontre.setter
    def captcha_rencontre(self, valeur: bool) -> None:
        self.quota.captcha = bool(valeur)

    # ---- garde-fous --------------------------------------------------------------------------
    def _verifier_url(self, url: str, methode: str) -> None:
        if not url.startswith(self.plateforme.base_url + "/"):
            raise UrlInterdite(f"hors plateforme : {url}")
        chemin = url[len(self.plateforme.base_url):].split("?")[0].split("#")[0]
        page_avis = methode == "GET" and _PAGE_AVIS.match(chemin)      # une page d'avis publique : les slugs de commune ne sont pas filtrés
        if not page_avis and _URLS_INTERDITES.search(chemin) and not (methode == "POST" and _POST_AUTORISES.match(chemin)):
            raise UrlInterdite(f"URL interdite (compte / écriture / DCE) : {url}")
        if methode == "GET" and not _GET_AUTORISES.match(chemin):
            raise UrlInterdite(f"GET non autorisé (hors liste blanche) : {url}")
        if methode == "POST" and not _POST_AUTORISES.match(chemin):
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
                if "charset" not in rep.headers.get("content-type", ""):
                    rep.encoding = "utf-8"
                log.debug("%s %s -> %s (%d octets)", methode, url, rep.status_code, len(rep.content))
                return rep
            except requests.RequestException as exc:  # réseau / 5xx
                derniere_erreur = exc
                log.warning("échec %s %s (essai %d/%d) : %s", methode, url, essai, self.tentatives, exc)
                time.sleep(2 * essai)
        raise derniere_erreur  # type: ignore[misc]

    # ---- API ---------------------------------------------------------------------------------
    def page_region(self) -> str:
        """Page région (liste publique pré-filtrée) : pose la session et fournit le jeton CSRF de la recherche."""
        html = self._envoyer("GET", self.plateforme.url_region()).text
        m = re.search(r'data-csrf="([^"]+)"', html)
        self.csrf = m.group(1) if m else None
        return html

    def recherche(self, champ: str, valeur) -> dict:
        """Un pas de la recherche publique temporaire (un champ par requête, comme le JavaScript du site).
        ``valeur`` : chaîne, entier ou liste (sérialisée en JSON comme ``what`` / ``where``)."""
        if champ not in _CHAMPS_RECHERCHE:
            raise UrlInterdite(f"champ de recherche non autorisé : {champ}")
        if not self.csrf:
            raise RuntimeError("jeton CSRF absent : appeler page_region() d'abord")
        v = json.dumps(valeur, ensure_ascii=False) if isinstance(valeur, (list, tuple)) else str(valeur)
        rep = self._envoyer("POST", self.plateforme.url_recherche(), data={"_token": self.csrf, champ: v},
                            headers={"X-Requested-With": "XMLHttpRequest", "Referer": self.plateforme.url_region()})
        if "json" not in rep.headers.get("content-type", ""):
            raise RuntimeError("réponse non JSON à la recherche (session perdue ?)")
        return rep.json()

    def ouvrir_avis(self, url: str) -> str:
        """GET d'une page d'avis, sous quota strict. Lève ``QuotaAtteint`` si le quota est consommé ou si le reCAPTCHA
        a déjà été rencontré ; si la page reçue est la page reCAPTCHA, la note et lève ``QuotaAtteint``."""
        self.quota.reserver("public")
        html = self._envoyer("GET", self.plateforme.url_avis(url)).text
        if est_page_quota(html):
            self.quota.signaler_captcha("public")
        return html
