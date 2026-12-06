"""Paramètres de la plateforme AWS Solutions et construction des URLs (audit du 19/09/2026, validé le 19/09/2026)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

_REF = re.compile(r"^([A-Z0-9]+)-(\d+)$")     # « MPI-1859852 », « DL-77191 », « CG42-62473 » : préfixe hôte + IDM numérique


@dataclass
class PlateformeAws:
    code: str = "aws"
    nom: str = "AWS Solutions (awsolutions.fr) — API de recherche authentifiée + avis publics"
    base_url: str = "https://awsolutions.fr"                     # sans slash final
    api_prefixe: str = "/apiSelenee/"
    realm: str = "selenee"
    client_id: str = "selenee-web"                               # client public Keycloak du bundle (Direct Access Grant autorisé)
    delai_requetes_s: float = 1.5                                # politesse (audit : ~130 requêtes, 0 erreur)
    taille_page: int = 50                                        # fixe côté serveur (« size » non paramétrable)
    region_serveur: str = "84"                                   # Auvergne-Rhône-Alpes = FR84 = exactement les 12 départements du profil
    domaine_serveur: tuple[str, ...] = ("Travaux",)
    cpv_serveur: tuple[str, ...] = ("45430000", "45431000", "45262321", "44112200", "45432100")   # codes EXACTS (must_CPV) ;
    # 45432100 = présélection serveur seulement (décision du 19/09/2026), le profil métier global reste inchangé
    marge_jeton_s: int = 30                                      # renouvellement du jeton d'accès avant son expiration
    hotes_avis: tuple[str, ...] = field(default_factory=lambda: ("marches-publics.info", "aws-achat.info", "marchespublics-eurolegales.com"))

    # ---- URLs -----------------------------------------------------------------------------------
    def url_token(self) -> str:
        return f"{self.base_url}/auth/realms/{self.realm}/protocol/openid-connect/token"

    def url_api(self, route: str) -> str:
        return f"{self.base_url}{self.api_prefixe}{route}"

    def url_recherche(self) -> str:
        return self.url_api("apiSearch/searchConsultations")

    # ---- identifiants -----------------------------------------------------------------------------
    def cle(self, reference_aws: str) -> str:
        return f"{self.code}:{reference_aws}"

    @staticmethod
    def id_depuis_cle(cle: str) -> Optional[str]:
        _, _, reste = cle.partition(":")
        return reste or None

    @staticmethod
    def idm(reference_aws: str | None) -> Optional[str]:
        """Partie numérique de ``referenceAWS`` (= paramètre ``IDM`` des URL RC/DCE/questions — jamais appelées)."""
        m = _REF.match(reference_aws or "")
        return m.group(2) if m else None


PLATEFORME_AWS = PlateformeAws()
