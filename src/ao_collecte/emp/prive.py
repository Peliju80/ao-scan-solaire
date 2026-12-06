"""Client HTTP **lecture seule stricte** de l'espace entreprise e-marchespublics (``private.e-marchespublics.com``).

Périmètre autorisé par le propriétaire (19/09/2026) : connexion (ancien mode, ``login``/``pwd``), lecture paginée de « Mes alertes
reçues », lecture d'une page d'avis ``avis_<id>.html`` sous le **quota commun** de pages d'avis (compteur partagé avec le client
public — jamais plus de ``quota_avis_par_scan`` au total par scan).

**Interdit — refusé avant envoi** (liste blanche d'URLs **et** de paramètres, liste noire prioritaire) : Dossier
(``dossier_de_consultation_electronique_…`` — le lien est lu dans les listes et enregistré, la page n'est **jamais** ouverte : son
ouverture est tracée côté compte), ``/dce/getfile.php``, dépôt, question, formulaire, historique/journal, favori (``&f=``),
corbeille (``&procedure_trash=``), mémo (``memo_pop``), options/validation du profil de veille (``alertes_options``,
``alertes_valide``), compte, migration « nouveau mode » (``verify_auth_information``), ``option_payante`` (contenu Abonné),
recherche manuelle, et tout POST autre que le formulaire de connexion.

Identifiants : ``EMP_LOGIN`` / ``EMP_PASSWORD`` lus dans l'environnement ou dans ``.env`` **au moment de la connexion**, jamais
conservés, jamais journalisés, absents de tout message d'erreur. Sans identifiants : :func:`identifiants` lève
:class:`IdentifiantsAbsents` et le connecteur reste en mode public.

Aucun CAPTCHA n'est contourné : une page reCAPTCHA arrête les ouvertures d'avis (compteur commun) ; sur une page de liste, elle
arrête l'usage de l'espace connecté pour ce scan.
"""
from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import parse_qs, urlparse

import requests

from .client import CompteurQuota, QuotaAtteint, UA, UrlInterdite
from .parse_avis import est_page_captcha_prive, est_page_connexion
from .plateforme import PlateformeEmp

log = logging.getLogger(__name__)

VAR_LOGIN = "EMP_LOGIN"
VAR_MDP = "EMP_PASSWORD"
RACINE_PROJET = Path(__file__).resolve().parents[3]

# liste noire prioritaire (chemins, rubriques, paramètres) : tout ce qui écrit, télécharge, paie ou sort de la lecture des listes/avis
_NOIR = re.compile(r"dossier_de_consultation|getfile|dce|telecharg|download|zip|deposer|depot|question|formulaire|journal|historique|"
                   r"memo|favori|procedure_trash|corbeille|poubelle|supprim|delete|modif|valid|enregistr|save|ajout|add|upload|sign|"
                   r"message|envoi|repondre|reponse|candidat|compte|coordonn|notification|deconnex|logout|alertes_options|alertes_valide|"
                   r"verify_auth|inscription|password|mot_de_passe|payer|abonn|option_payante|rech_complete|rech_auto|profil_veille|"
                   r"critere_veille|zone_alertes|mes_marches|centre_messagerie|les_requetes|dcexpress", re.I)
_RUB_BLANCHE = {"alertes_recues"}
_PARAMS_BLANCS = {"rub", "page"}
_RX_AVIS = re.compile(r"^/societe/avis_(\d+)\.html$")


class IdentifiantsAbsents(RuntimeError):
    """``EMP_LOGIN`` / ``EMP_PASSWORD`` non configurés : le connecteur fonctionne en mode public. Message sans secret."""


class ErreurEspacePrive(RuntimeError):
    """Connexion refusée, session perdue, page inattendue ou CAPTCHA sur une page de liste. Message sans secret."""


def charger_env(chemin: Path | None = None) -> None:
    """Complète ``os.environ`` avec ``.env`` (``CLE=valeur``) sans écraser l'existant. Valeurs jamais journalisées."""
    p = chemin or (RACINE_PROJET / ".env")
    if not p.exists():
        return
    for ligne in p.read_text(encoding="utf-8").splitlines():
        ligne = ligne.strip()
        if not ligne or ligne.startswith("#") or "=" not in ligne:
            continue
        cle, _, val = ligne.partition("=")
        cle = cle.strip()
        if cle and cle not in os.environ:
            os.environ[cle] = val.strip().strip('"').strip("'")


def identifiants() -> tuple[str, str]:
    """Identifiants lus à l'instant de l'appel (environnement puis ``.env``). Ne jamais les conserver."""
    if VAR_LOGIN not in os.environ or VAR_MDP not in os.environ:
        charger_env()
    login, mdp = os.environ.get(VAR_LOGIN, "").strip(), os.environ.get(VAR_MDP, "").strip()
    if not login or not mdp:
        raise IdentifiantsAbsents(f"{VAR_LOGIN} / {VAR_MDP} non configurés (environnement ou .env) : espace connecté non utilisé")
    return login, mdp


def identifiants_disponibles() -> bool:
    try:
        identifiants()
        return True
    except IdentifiantsAbsents:
        return False


def _encodage(rep: requests.Response) -> None:
    ct = rep.headers.get("content-type", "")
    m = re.search(r"charset=([\w\-]+)", ct)
    if m:
        rep.encoding = m.group(1).lower().replace("x-iso-8859-15", "iso-8859-15")
    else:
        tete = rep.content[:3000].decode("ascii", "ignore")
        mm = re.search(r'<meta[^>]*charset=["\']?([\w\-]+)', tete, re.I)
        rep.encoding = (mm.group(1).lower().replace("x-iso-8859-15", "iso-8859-15") if mm else "iso-8859-15")


class ClientEmpPrive:
    def __init__(self, plateforme: PlateformeEmp, session: requests.Session | None = None, timeout: float = 90.0,
                 tentatives: int = 2, quota: CompteurQuota | None = None, identifiants_fn: Callable[[], tuple[str, str]] | None = None):
        self.plateforme = plateforme
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = UA
        self.timeout = timeout
        self.tentatives = tentatives
        self.quota = quota or CompteurQuota(plateforme.quota_avis_par_scan)
        self._identifiants = identifiants_fn or identifiants
        self._derniere_requete = 0.0
        self.nb_requetes = 0
        self.octets_recus = 0
        self.connecte = False
        self.journal: list[tuple[str, str, int, int]] = []       # (méthode, URL sans secret, statut, octets) — preuve des accès effectués

    # ---- garde-fous --------------------------------------------------------------------------
    def _verifier_url(self, url: str, methode: str) -> None:
        u = urlparse(url)
        if u.scheme != "https" or f"{u.scheme}://{u.netloc}" != self.plateforme.base_url_prive:
            raise UrlInterdite(f"hors espace privé e-marchespublics : {url}")
        chemin = u.path or "/"
        q = parse_qs(u.query, keep_blank_values=True)
        if _NOIR.search(chemin) or any(_NOIR.search(f"{k}={v}") for k, vs in q.items() for v in vs if k != "rub"):
            raise UrlInterdite(f"URL interdite (écriture / DCE / compte / contenu payant) : {url}")
        if methode == "POST":
            if chemin != "/acces_membre_entreprise":
                raise UrlInterdite(f"POST interdit (seule la connexion est autorisée) : {url}")
            return
        if methode != "GET":
            raise UrlInterdite(f"méthode {methode} interdite")
        if chemin in ("/acces_membre_entreprise", "/societe/", "/societe"):      # connexion et page d'accueil (atterrissage après connexion)
            return
        if chemin == "/societe/index.php":
            if set(q) - _PARAMS_BLANCS:
                raise UrlInterdite(f"paramètre hors liste blanche {sorted(set(q) - _PARAMS_BLANCS)} : {url}")
            if q.get("rub", [None])[0] not in _RUB_BLANCHE:
                raise UrlInterdite(f"rubrique hors liste blanche : {url}")
            return
        if _RX_AVIS.match(chemin) and not q:
            return
        raise UrlInterdite(f"GET hors liste blanche (alertes reçues, avis) : {url}")

    def _politesse(self) -> None:
        attente = self.plateforme.delai_requetes_s - (time.monotonic() - self._derniere_requete)
        if attente > 0:
            time.sleep(attente)

    def _envoyer(self, methode: str, url: str, **kw) -> requests.Response:
        self._verifier_url(url, methode)
        derniere = None
        for essai in range(1, self.tentatives + 1):
            self._politesse()
            try:
                rep = self.session.request(methode, url, timeout=self.timeout, **kw)
                self._derniere_requete = time.monotonic()
                self.nb_requetes += 1
                self.octets_recus += len(rep.content)
                # une redirection peut mener hors liste blanche : chaque URL traversée et l'URL finale sont vérifiées aussi
                for h in rep.history:
                    self._verifier_url(h.url, methode if h.url == url else "GET")
                    self.journal.append((methode, h.url, h.status_code, len(h.content)))
                self._verifier_url(rep.url, methode if rep.url == url else "GET")
                self.journal.append((methode, rep.url, rep.status_code, len(rep.content)))
                rep.raise_for_status()
                _encodage(rep)
                log.debug("%s %s -> %s (%d octets)", methode, url, rep.status_code, len(rep.content))
                return rep
            except requests.RequestException as exc:  # réseau / 5xx — le message ne contient pas les données POST
                derniere = exc
                log.warning("échec %s %s (essai %d/%d) : %s", methode, url, essai, self.tentatives, type(exc).__name__)
                time.sleep(2 * essai)
        raise ErreurEspacePrive(f"échec réseau {methode} {url} : {type(derniere).__name__}")

    # ---- connexion ---------------------------------------------------------------------------
    def connecter(self) -> bool:
        """Connexion « ancien mode » (audit §18). Les identifiants ne vivent que dans cette méthode."""
        login, mdp = self._identifiants()
        url = self.plateforme.url_connexion()
        page = self._envoyer("GET", url).text
        form = re.search(r'<form[^>]*id="signin".*?</form>', page, re.S)
        if not form or not re.search(r'name="login"', form.group(0)) or not re.search(r'name="pwd"', form.group(0)):
            raise ErreurEspacePrive("formulaire de connexion « ancien mode » introuvable (structure changée ou migration SSO ?)")
        champs: dict[str, str] = {}
        for m in re.finditer(r"<input\b([^>]*)>", form.group(0)):
            a = m.group(1)
            n = re.search(r'name="([^"]*)"', a)
            v = re.search(r'value="([^"]*)"', a)
            if n:
                champs[n.group(1)] = v.group(1) if v else ""
        champs["login"], champs["pwd"] = login, mdp
        try:
            rep = self._envoyer("POST", url, data={k: v.encode("iso-8859-15", "replace") for k, v in champs.items()},
                                allow_redirects=True, headers={"Referer": url})
        finally:
            login = mdp = None
            champs.clear()
        html = rep.text
        if est_page_captcha_prive(html):
            raise ErreurEspacePrive("CAPTCHA à la connexion : arrêt (aucune résolution)")
        self.connecte = bool(re.search(r"(?i)bienvenue|mes alertes re[çc]ues|recherche automatique", html)) and not re.search(r'name="pwd"', html)
        if not self.connecte:
            raise ErreurEspacePrive("connexion refusée par la plateforme (identifiants ou mode de connexion) — aucun secret dans ce message")
        return True

    # ---- lecture ------------------------------------------------------------------------------
    def page_alertes(self, page: int) -> str:
        if not self.connecte:
            raise ErreurEspacePrive("non connecté")
        html = self._envoyer("GET", self.plateforme.url_alertes(page)).text
        if est_page_connexion(html):
            self.connecte = False
            raise ErreurEspacePrive("session perdue (page de connexion servie à la place des alertes)")
        if est_page_captcha_prive(html):
            raise ErreurEspacePrive("CAPTCHA sur une page de liste : arrêt de l'espace connecté pour ce scan")
        return html

    def ouvrir_avis(self, id_: str) -> str:
        """Page d'avis connectée, sous le quota commun (réservation avant envoi ; page reCAPTCHA → arrêt de toutes les ouvertures)."""
        if not self.connecte:
            raise ErreurEspacePrive("non connecté")
        if not re.fullmatch(r"\d+", str(id_)):
            raise UrlInterdite(f"identifiant d'avis natif attendu (entier) : {id_!r} — les avis relayés/Abonné ne sont jamais ouverts")
        self.quota.reserver("prive")
        html = self._envoyer("GET", self.plateforme.url_avis_prive(str(id_))).text
        if est_page_captcha_prive(html):
            self.quota.signaler_captcha("prive")
        if est_page_connexion(html):
            self.connecte = False
            raise ErreurEspacePrive("session perdue (page de connexion servie à la place de l'avis)")
        return html

    # ---- preuves ------------------------------------------------------------------------------
    def urls_visitees(self) -> list[str]:
        return [u for _, u, _, _ in self.journal]

    def a_ouvert_un_dossier(self) -> bool:
        return any("dossier_de_consultation" in u or "getfile" in u for u in self.urls_visitees())
