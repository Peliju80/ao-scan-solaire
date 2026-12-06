"""Paramètres de la plateforme Achatpublic et construction des URLs publiques."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class PlateformeAchatpublic:
    code: str = "achatpublic"
    nom: str = "Achatpublic — La salle des marchés"
    base_url: str = "https://www.achatpublic.com"      # sans slash final
    delai_requetes_s: float = 2.0                        # politesse (audit : 224 requêtes en 511 s, 0 erreur)
    taille_page: int = 10                                # fixe côté serveur (aucun paramètre de taille)

    @property
    def prefixe(self) -> str:
        return f"{self.base_url}/sdm/ent2/gen/"

    def url_accueil(self) -> str:
        return self.prefixe + "accueil.action"

    def url_recherche(self) -> str:
        return self.prefixe + "rechercheCsl.action"

    def url_fiche(self, pcslid: str) -> str:
        return f"{self.prefixe}ficheCsl.action?PCSLID={pcslid}&ongletActif=2"

    def url_avis(self, docs: str, pcslid: str, cyc_num: str | int = 0) -> str:
        return f"{self.base_url}/sdm/ent2/pub/affichageAvis.action?docs={docs}&PCSLID={pcslid}&cycNum={cyc_num}"

    def cle(self, pcslid: str) -> str:
        return f"{self.code}:{pcslid}"

    @staticmethod
    def pcslid_depuis_cle(cle: str) -> Optional[str]:
        code, _, reste = cle.partition(":")
        return reste or None


PLATEFORME_ACHATPUBLIC = PlateformeAchatpublic()
