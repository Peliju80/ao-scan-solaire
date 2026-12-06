"""Modèle de données normalisé (indépendant de la plateforme) et configuration d'une plateforme MPE."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, asdict
from typing import Optional


@dataclass
class PlateformeMpe:
    """Paramètres d'une instance Atexo MPE.

    ``prefixe_fiche`` : ``""`` sur l'Ain, ``"/app.php"`` sur PLACE (observé pendant l'audit).
    ``flux_rss`` : nom du flux RSS public listant les consultations en ligne (``None`` si inconnu).
    """
    code: str                       # identifiant court : "ain", "place"
    nom: str
    base_url: str                   # sans slash final
    prefixe_fiche: str = ""
    flux_rss: Optional[str] = "rssOnline.xml"
    taille_page_max: int = 20       # valeur max du select listePageSize observée
    delai_requetes_s: float = 1.0   # politesse : pause entre deux requêtes

    def url_liste_all_cons(self) -> str:
        return f"{self.base_url}/?page=Entreprise.EntrepriseAdvancedSearch&AllCons"

    def url_recherche_avancee(self) -> str:
        return f"{self.base_url}/?page=Entreprise.EntrepriseAdvancedSearch&searchAnnCons"

    def url_liste_unitaire(self, id_: int, org: str) -> str:
        """Liste réduite à une consultation (1 GET = 1 ligne si elle est en ligne, 0 sinon) — observé sur PLACE."""
        return f"{self.base_url}/?page=Entreprise.EntrepriseAdvancedSearch&AllCons&id={id_}&orgAcronyme={org}"

    def url_fiche(self, id_: int, org: str) -> str:
        return f"{self.base_url}{self.prefixe_fiche}/entreprise/consultation/{id_}?orgAcronyme={org}"

    def url_lots(self, id_: int, org: str) -> str:
        # NB : le paramètre s'écrit bien "orgAccronyme" (deux c) sur cette page — observé.
        return f"{self.base_url}/index.php?page=Entreprise.PopUpDetailLots&orgAccronyme={org}&id={id_}"

    def url_rc(self, id_: int, org: str) -> str:
        """Lien de téléchargement du règlement de consultation (jamais appelé par le connecteur)."""
        import base64
        b64 = base64.b64encode(str(id_).encode()).decode()
        return f"{self.base_url}/index.php?page=Entreprise.EntrepriseDownloadReglement&id={b64}&orgAcronyme={org}"

    def url_rss(self) -> Optional[str]:
        return f"{self.base_url}/{self.flux_rss}" if self.flux_rss else None


@dataclass
class Lot:
    numero: Optional[int]
    intitule: str
    description: Optional[str] = None
    categorie: Optional[str] = None
    cpv: list[str] = field(default_factory=list)      # principal en premier, puis secondaires
    lieu: Optional[str] = None                        # libellé libre (Achatpublic : « Lieu d'exécution du lot » de l'avis)
    estimation: Optional[str] = None                  # estimation HT du lot telle qu'affichée (avis)
    date_limite: Optional[str] = None                 # date limite propre au lot si elle existe (ISO)
    statut: Optional[str] = None


@dataclass
class Consultation:
    """Consultation (appel d'offres) normalisée.

    Clé stable : ``cle`` = ``"<plateforme>:<id>:<org>"`` (id entier MPE + acronyme acheteur) ; une plateforme sans
    ``org`` (Achatpublic : ``id`` = PCSLID texte) fournit ``cle`` explicitement (``"achatpublic:<PCSLID>"``).
    Dates au format ISO 8601 avec fuseau (Europe/Paris) quand l'heure est connue.
    """
    plateforme: str
    id: int | str
    org: str
    cle: str = ""
    reference: Optional[str] = None
    intitule: Optional[str] = None
    objet: Optional[str] = None
    type_avis: Optional[str] = None          # "AAPC" (consultation), "AA" (attribution)…
    procedure: Optional[str] = None          # sigle : MAPA, AOO…
    procedure_libelle: Optional[str] = None
    categorie: Optional[str] = None          # Travaux / Fournitures / Services
    organisme: Optional[str] = None          # libellé complet tel qu'affiché
    organisme_nom: Optional[str] = None
    organisme_siren: Optional[str] = None
    organisme_code_postal: Optional[str] = None
    entite_achat: Optional[str] = None
    date_publication: Optional[str] = None
    date_limite: Optional[str] = None
    lieux_execution: list[str] = field(default_factory=list)   # codes département ("01")
    cpv: list[str] = field(default_factory=list)
    lots: list[Lot] = field(default_factory=list)
    nb_lots: Optional[int] = None
    url_fiche: Optional[str] = None
    url_lots: Optional[str] = None
    url_rc: Optional[str] = None
    taille_rc: Optional[str] = None
    taille_dce: Optional[str] = None
    taille_complement: Optional[str] = None
    nb_questions: Optional[int] = None
    date_derniere_reponse: Optional[str] = None          # dernière réponse publique de l'acheteur (ISO) — Achatpublic
    date_limite_questions: Optional[str] = None          # ISO — Achatpublic
    lieu_execution_libelle: Optional[str] = None         # libellé brut du lieu (Achatpublic : « France Métropolitaine », liste…)
    dce: list[dict] = field(default_factory=list)        # métadonnées publiques des archives DCE : {nom, taille, date, id} — jamais téléchargées
    avis: list[dict] = field(default_factory=list)       # avis de publicité : {numero, format, taille, date, type, docs, rectificatif}
    url_avis: Optional[str] = None
    pictos: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)   # "rss", "liste", "fiche", "lots"
    statut: Optional[str] = None             # "en_ligne" (présente dans la liste AllCons) / "rss_seulement"
    collecte_le: Optional[str] = None
    empreinte: Optional[str] = None          # empreinte de l'annonce (liste/RSS/lots)
    empreinte_fiche: Optional[str] = None    # empreinte des éléments de la fiche (tailles, questions)
    profil: dict = field(default_factory=dict)   # résultat du filtre métier
    champs_certains: list[str] = field(default_factory=list)   # champs suivis dont la valeur, même vide, est certaine (lue à chaque
                                                             # scan : ex. e-marchespublics « avis » = lien Rectificatif de la carte)
    complement: dict = field(default_factory=dict)   # informations propres à une plateforme (e-marchespublics : natif/relayé,
                                                     # mots serveur, état d'enrichissement sous quota) — vide ailleurs ; jamais comparé par le suivi

    def __post_init__(self):
        if not self.cle:
            self.cle = f"{self.plateforme}:{self.id}:{self.org}"

    # ---- empreintes -------------------------------------------------------------------------
    def champs_empreinte(self) -> dict:
        return {
            "date_limite": self.date_limite,
            "intitule": self.intitule,
            "objet": self.objet,
            "procedure": self.procedure,
            "categorie": self.categorie,
            "nb_lots": self.nb_lots,
            "lots": [l.intitule for l in self.lots],
            "cpv": sorted(self.cpv),
            "lieux_execution": sorted(self.lieux_execution),
            **({"lots_cpv": sorted({f"{l.numero}:{code}" for l in self.lots for code in l.cpv})} if any(l.cpv for l in self.lots) else {}),
        }

    def champs_empreinte_fiche(self) -> dict:
        d = {
            "taille_rc": self.taille_rc,
            "taille_dce": self.taille_dce,
            "taille_complement": self.taille_complement,
            "nb_questions": self.nb_questions,
        }
        # éléments propres aux plateformes qui les exposent (Achatpublic) — absents = empreinte inchangée pour Ain/PLACE
        if self.dce:
            d["dce"] = [(x.get("nom"), x.get("taille"), x.get("date")) for x in self.dce]
        if self.avis:
            d["avis"] = [(x.get("numero"), x.get("date"), x.get("type")) for x in self.avis]
        if self.date_derniere_reponse:
            d["date_derniere_reponse"] = self.date_derniere_reponse
        return d

    def calculer_empreintes(self) -> None:
        self.empreinte = empreinte(self.champs_empreinte())
        if "fiche" in self.sources:
            self.empreinte_fiche = empreinte(self.champs_empreinte_fiche())

    @property
    def rectificatif(self) -> bool:
        """Vrai si au moins un avis est un rectificatif (type « Rectificatif » ou contenu rectificatif détecté)."""
        return any(a.get("rectificatif") or (a.get("type") or "").lower().startswith("rectificatif") for a in self.avis)

    def texte_profil(self) -> str:
        """Texte sur lequel le filtre métier s'applique : titre + objet + intitulés de lots."""
        parties = [self.intitule or "", self.objet or ""] + [l.intitule for l in self.lots]
        return "\n".join(p for p in parties if p)

    def to_dict(self) -> dict:
        return asdict(self)


def empreinte(donnees: dict) -> str:
    """SHA-256 d'une sérialisation canonique (clés triées, UTF-8)."""
    canon = json.dumps(donnees, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()
