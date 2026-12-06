"""Paramètres de la plateforme e-marchespublics (site public **et** espace entreprise connecté) et construction des URLs.

Deux applications (audit §1) : ``www`` (Laravel, public) et ``private`` (PHP hérité, espace entreprise « Mes alertes reçues »).
Les URL de l'espace privé construites ici servent soit à la lecture (alertes, avis), soit **uniquement à l'enregistrement**
(``url_dossier`` : le connecteur ne l'ouvre jamais — décision du propriétaire du 19/09/2026, l'ouverture est tracée côté compte).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

_ID_NATIF = re.compile(r"^\d+$")
_ID_RELAYE = re.compile(r"^\d+-\d+$")          # « 26-89910 » : avis relayé d'une autre source (BOAMP/JOUE/portails) = « Abonné » (payant) → EXCLU
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


@dataclass
class PlateformeEmp:
    code: str = "emp"
    nom: str = "e-marchespublics (Dematis) — site public"
    base_url: str = "https://www.e-marchespublics.com"   # sans slash final
    region_slug: str = "auvergne-rhone-alpes"             # page région : pré-remplit les 12 départements et fournit le jeton CSRF
    delai_requetes_s: float = 2.0                          # politesse (audit : ≈ 330 requêtes à 2 s, 100 % HTTP 200)
    taille_page: int = 10                                  # fixe côté serveur (« per_page » ignoré — audit §3.1)
    quota_avis_par_scan: int = 20                          # pages d'avis par scan, public + connecté confondus (audit §6, §19) — JAMAIS dépassé
    base_url_prive: str = "https://private.e-marchespublics.com"   # espace entreprise (session PHP, ISO-8859-15)
    pack: str = "8570"                                     # identifiant d'habillage de la page de connexion observé (audit §12, §18)
    max_pages_alertes: int = 60                            # borne de sécurité de la pagination « Mes alertes reçues » (≤ 500 lignes / 10 par page)

    def url_region(self) -> str:
        return f"{self.base_url}/appel-offre/{self.region_slug}/"

    def url_recherche(self) -> str:
        return f"{self.base_url}/notices/search/update"

    def url_avis(self, chemin: str) -> str:
        """``chemin`` = href relatif d'une carte (``/appel-offre/<région>/<dép>/<commune>/<id>/<acheteur>``)."""
        return chemin if chemin.startswith("http") else f"{self.base_url}{chemin}"

    # ---- espace entreprise connecté (lecture seule) -----------------------------------------------
    def url_connexion(self) -> str:
        """Formulaire de connexion « ancien mode » (``login`` / ``pwd``) — audit §18."""
        return f"{self.base_url_prive}/acces_membre_entreprise?pack={self.pack}&force_legacy=1"

    def url_alertes(self, page: int = 1) -> str:
        return f"{self.base_url_prive}/societe/index.php?rub=alertes_recues&page={int(page)}"

    def url_avis_prive(self, id_: str) -> str:
        return f"{self.base_url_prive}/societe/avis_{id_}.html"

    def url_dossier(self, uuid: str) -> str:
        """URL stable du Dossier (UUID lié à la consultation, identique d'une session à l'autre — vérifié les 18 et 19/09/2026).
        **Enregistrée, jamais ouverte** par le connecteur."""
        return f"{self.base_url_prive}/societe/dossier_de_consultation_electronique_{uuid}.html"

    @staticmethod
    def uuid_dossier(href: str | None) -> Optional[str]:
        """``dossier_de_consultation_electronique_<uuid>.html?ong=alerte`` → ``<uuid>`` (paramètre de contexte retiré)."""
        if not href:
            return None
        m = re.search(r"dossier_de_consultation_electronique_([0-9a-fA-F-]{36})\.html", href)
        return m.group(1).lower() if m and _UUID.match(m.group(1)) else None

    def cle(self, id_: str) -> str:
        return f"{self.code}:{id_}"

    @staticmethod
    def id_depuis_cle(cle: str) -> Optional[str]:
        _, _, reste = cle.partition(":")
        return reste or None

    @staticmethod
    def est_natif(id_: str | None) -> bool:
        """Identifiant entier = avis natif EMP (contenu public) ; ``26-…`` = avis relayé (contenu « Abonné »)."""
        return bool(id_) and bool(_ID_NATIF.match(id_))

    @staticmethod
    def est_relaye(id_: str | None) -> bool:
        return bool(id_) and bool(_ID_RELAYE.match(id_))


PLATEFORME_EMP = PlateformeEmp()
