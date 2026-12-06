"""Collecte e-marchespublics → :class:`ao_collecte.mpe.collecte.ResultatCollecte` (modèle commun).

Architecture **hybride** validée par le propriétaire le 19/09/2026 (ré-audit `DOCUMENTATION/audit/e-marchespublics/`, partie D) :

1. **Découverte publique** (inchangée) : recherche temporaire ``POST /notices/search/update`` — catégorie + 12 départements du
   profil interne + une recherche par forme de mot → candidats avec leurs **mots responsables**. Les avis **relayés ``26-…``
   (= « Abonné », contenu payant) sont EXCLUS** dès la liste : jamais enregistrés, jamais ouverts (compteur ``relayes_exclus``).
2. **Espace connecté, lecture seule** (optionnel : identifiants ``EMP_LOGIN``/``EMP_PASSWORD`` dans ``.env`` ; sans eux, mode
   public seul) : « Mes alertes reçues » paginée (hors quota) → lignes **Source = Gratuit** seulement (les « Abonné » ne laissent
   qu'un compteur) : parution, date de fin, statut « Clos », type RECT, actions actives/grisées, **lien Dossier (UUID stable, lu et
   enregistré, JAMAIS ouvert)**, infobulle des lots. Fusion par identifiant EMP avec les candidats publics ; une ligne Gratuit
   **en cours** absente de la recherche publique devient un candidat (``mots_serveur = ["veille_emp"]``).
3. **Enrichissement sous quota commun** (≤ ``quota_avis_par_scan`` pages d'avis par scan, public + connecté confondus, une seule
   session de chaque côté, aucun contournement du reCAPTCHA) : ordre déterministe (priorité 1 : titre muet trouvé par
   carrelage / faïence / chape ; 2 : sol/sols seulement ; 3 : avis déjà lu dont la carte a changé ; 4 : natif déjà qualifié par
   son titre), les plus anciens d'abord ; page connectée ``avis_<id>.html`` de préférence (FNS structuré : lots + CPV + lieu par
   lot), page publique sinon. Les candidats non ouverts restent ``candidat_incomplet`` (backlog repris au scan suivant).
4. **Parsing** : ``objet`` = intitulé / objet du marché (**jamais le texte intégral** — ``None`` si introuvable ; texte conservé
   dans ``complement.texte_avis``, description dans ``complement.description``) ; lots de tous les formats observés ; ré-analyse
   hors ligne du texte conservé aux scans suivants (améliorations du parseur sans quota).
5. **URLs** : ``url_fiche`` = **Dossier** (URL stable sans ``?ong=``) pour un Gratuit hébergé sur EMP en cours ; sinon l'avis
   public (natif connu publiquement) ou l'avis connecté (ligne d'alerte seule). Conservées séparément dans ``complement`` :
   ``url_publique``, ``url_avis_prive``, ``url_dossier``, ``url_source_externe``.
6. ``ProfilMetier`` (mot-clé OU CPV, fuzzy local, « sol » strict) avec ``recherche_serveur=True`` → niveau ``confirme`` /
   ``non_confirme`` / ``candidat_incomplet`` ; les lots pertinents = ``profil.lots_correspondants`` (lots dont l'intitulé ou le
   CPV correspond), jamais le texte général.
7. Empreintes + statistiques ; suivi SQLite générique inchangé (NOUVEAU / IDENTIQUE / MODIFIE / CLOTURE / DISPARU).
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from ..mpe.collecte import ResultatCollecte
from ..mpe.modele import Consultation, Lot
from ..profil_metier import ProfilMetier
from .client import ClientEmp, QuotaAtteint
from .lieux import codes_depuis_lieu
from .parse_alertes import LigneAlerte, a_page_suivante, compteurs, parser_alertes
from .parse_avis import AvisEmp, LONGUEUR_MAX_OBJET, parser_avis, parser_avis_prive, parser_texte
from .parse_liste import CarteEmp
from .plateforme import PLATEFORME_EMP, PlateformeEmp
from .prive import ClientEmpPrive, ErreurEspacePrive, IdentifiantsAbsents, identifiants_disponibles
from .recherche import CriteresEmp, RechercheEmp, criteres_depuis_profil, famille

log = logging.getLogger(__name__)

ETATS_A_ENRICHIR = {"non_tente", "quota", "erreur"}                    # backlog : à ouvrir dès que le quota le permet
ETATS_TERMINAUX = {"complet", "pdf_non_lu", "non_disponible", "externe", "vide"}
ETATS_REPRISE_PRIVE = {"non_disponible", "pdf_non_lu", "vide"}          # lus côté public : une seule reprise via l'avis connecté (priorité 5)
MOT_VEILLE = "veille_emp"                                            # « mot serveur » d'un candidat venu des alertes reçues


@dataclass
class OptionsEmp:
    criteres: Optional[CriteresEmp] = None      # défaut : catégorie + départements + formes des mots du profil interne
    max_pages: Optional[int] = None             # None = toutes les pages de chaque recherche
    ouvrir_avis: bool = True                    # enrichissement des natifs (sous quota)
    quota_avis: Optional[int] = None            # None = quota de la plateforme (20) ; ne peut jamais le dépasser
    rouvrir_si_carte_modifiee: bool = True      # avis déjà lu dont la date limite / le rectificatif change → priorité 3
    conserver: str = "toutes"                   # "toutes" (tous les candidats) | "retenues"
    utiliser_compte: Optional[bool] = None      # espace connecté (lecture seule) si EMP_LOGIN / EMP_PASSWORD sont configurés ;
                                                # None = décidé par ``collecter_emp()`` (vrai client public réel seulement) ; un
                                                # ``CollecteurEmp`` construit directement ne crée JAMAIS de client privé implicite
    lire_alertes: bool = True                   # « Mes alertes reçues » (hors quota)
    avis_via_compte: bool = True                # ouvrir les avis natifs via la page connectée (FNS structuré) plutôt que publique
    inclure_alertes_closes: bool = False        # une ligne Gratuit « Clos » absente du public n'est pas ajoutée (évite les AO morts)


def _maintenant() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _depassee(date_limite: Optional[str], reference: str) -> bool:
    if not date_limite:
        return False
    try:
        dl = datetime.fromisoformat(date_limite)
        ref = datetime.fromisoformat(reference)
        if dl.tzinfo is None:
            dl = dl.replace(tzinfo=ref.tzinfo)
        return dl < ref
    except ValueError:
        return False


def priorite_enrichissement(familles: list[str]) -> int:
    """1 = carrelage / faïence / chape (± sol) ou veille EMP ; 2 = sol / sols seulement."""
    return 2 if familles and set(familles) <= {"sol"} else 1


def _objet_fiable(objet: Optional[str], texte_avis: Optional[str]) -> Optional[str]:
    """Un objet hérité de la base n'est repris que s'il n'est pas le texte intégral (défaut corrigé le 19/09/2026) ni trop long."""
    if not objet or (texte_avis and objet == texte_avis) or len(objet) > LONGUEUR_MAX_OBJET:
        return None
    return objet


class CollecteurEmp:
    def __init__(self, plateforme: PlateformeEmp | None = None, client: ClientEmp | None = None, client_prive: ClientEmpPrive | None = None):
        self.pf = plateforme or PLATEFORME_EMP
        self.client = client or ClientEmp(self.pf)
        self.client_prive = client_prive          # None → construit au scan si des identifiants existent (quota partagé)

    # ---- carte publique → Consultation -------------------------------------------------------------
    def depuis_carte(self, k: CarteEmp, mots: list[str], maintenant: str, prior: dict | None = None,
                     profil: ProfilMetier | None = None) -> Consultation:
        familles = sorted({famille(m) for m in mots if m != MOT_VEILLE})
        c = Consultation(
            plateforme=self.pf.code, id=k.id, org="", cle=self.pf.cle(k.id),
            intitule=k.intitule, organisme=k.organisme, categorie=k.categorie, procedure=k.procedure,
            procedure_libelle=k.procedure_libelle, type_avis="AAPC", date_limite=k.date_limite,
            lieux_execution=codes_depuis_lieu(k.lieu_libelle), lieu_execution_libelle=k.lieu_libelle,
            url_fiche=self.pf.url_avis(k.url), url_avis=self.pf.url_avis(k.url), sources=["liste"], champs_certains=["avis"],
            statut="cloturee" if _depassee(k.date_limite, maintenant) else "en_ligne", collecte_le=maintenant)
        if k.url_rectificatif:
            seg = k.url_rectificatif.rstrip("/").split("/")
            num = seg[-2] if len(seg) >= 2 and seg[-2].isdigit() else seg[-1]
            c.avis = [{"numero": num, "type": "Rectificatif", "url": self.pf.url_avis(k.url_rectificatif), "rectificatif": True}]
        self._complement_initial(c, mots, familles, maintenant, prior, profil, natif=k.natif)
        c.complement.update({"url_publique": self.pf.url_avis(k.url),
                             "url_rectificatif": self.pf.url_avis(k.url_rectificatif) if k.url_rectificatif else None,
                             "liens_grises": list(k.liens_grises), "site_acheteur": k.site_acheteur})
        self._reprendre_prior(c, k.date_limite, bool(k.url_rectificatif), prior)
        return c

    # ---- ligne d'alerte Gratuit seule → Consultation -----------------------------------------------
    def depuis_alerte(self, l: LigneAlerte, maintenant: str, prior: dict | None = None, profil: ProfilMetier | None = None) -> Consultation:
        c = Consultation(
            plateforme=self.pf.code, id=l.id, org="", cle=self.pf.cle(l.id),
            intitule=l.intitule, organisme=l.organisme, categorie="Travaux" if not l.type_avis or "Travaux" in (l.type_avis or "") else None,
            type_avis="AAPC", date_limite=l.date_limite, date_publication=l.parution,
            lieux_execution=codes_depuis_lieu(l.departement), lieu_execution_libelle=l.departement,
            url_fiche=self.pf.url_avis_prive(l.id), url_avis=self.pf.url_avis_prive(l.id), sources=["alertes"], champs_certains=["avis"],
            statut="cloturee" if (l.clos or _depassee(l.date_limite, maintenant)) else "en_ligne", collecte_le=maintenant)
        self._complement_initial(c, [MOT_VEILLE], ["veille"], maintenant, prior, profil, natif=True)
        c.complement.update({"url_publique": (prior or {}).get("complement", {}).get("url_publique"), "url_rectificatif": None,
                             "liens_grises": [], "site_acheteur": None})
        self._reprendre_prior(c, l.date_limite, False, prior)
        self._fusionner_alerte(c, l)
        return c

    def _complement_initial(self, c: Consultation, mots: list[str], familles: list[str], maintenant: str, prior: dict | None,
                            profil: ProfilMetier | None, natif: bool) -> None:
        prior_comp = (prior or {}).get("complement") or {}
        prior_enr = prior_comp.get("enrichissement") or {}
        etat = prior_enr.get("etat") or "non_tente"
        # mot du profil visible dans le titre → qualifiable sans fiche (audit §27 : catégorie A) ; enrichi seulement si le quota le permet
        titre_suffit = bool(profil and profil.appliquer(Consultation(plateforme=self.pf.code, id=c.id, org="", intitule=c.intitule or "",
                                                                        categorie=c.categorie)).get("criteres"))
        c.complement = {
            "natif": natif, "relaye": False, "titre_suffit": titre_suffit,
            "mots_serveur": sorted(mots), "familles": familles, "sol_seulement_serveur": bool(familles) and set(familles) <= {"sol"},
            "enrichissement": {"etat": etat, "priorite": 4 if titre_suffit else priorite_enrichissement(familles),
                               "detecte_le": prior_enr.get("detecte_le") or maintenant,
                               "tente_le": prior_enr.get("tente_le"), "format": prior_enr.get("format"), "source": prior_enr.get("source"),
                               "prive_tente": prior_enr.get("prive_tente", False)},
            "format_avis": prior_comp.get("format_avis"), "texte_avis": prior_comp.get("texte_avis"),
            "description": prior_comp.get("description"),
            "liens_externes": prior_comp.get("liens_externes") or [],
            "dossier": prior_comp.get("dossier"), "pdf_octets": prior_comp.get("pdf_octets"),
            "carte_modifiee": False, "detail_connu": etat == "complet",
            # espace connecté : repris de la base tant que la ligne n'est pas relue (le compte peut être indisponible un scan)
            "source_emp": prior_comp.get("source_emp"), "alerte": prior_comp.get("alerte"),
            "url_dossier": prior_comp.get("url_dossier"), "url_avis_prive": self.pf.url_avis_prive(c.id) if natif else None,
            "url_source_externe": prior_comp.get("url_source_externe"), "source_url": prior_comp.get("source_url"),
            "heberge_emp": prior_comp.get("heberge_emp"), "relais_presse": prior_comp.get("relais_presse"),
            "lots_source": prior_comp.get("lots_source"),
        }

    def _reprendre_prior(self, c: Consultation, date_limite: Optional[str], rectif: bool, prior: dict | None) -> None:
        """Meilleur état connu : reprendre le détail déjà lu (objet, lots, CPV…) tant que l'avis n'est pas relu ; si le texte de
        l'avis est conservé, il est ré-analysé hors ligne (améliorations du parseur appliquées sans rouvrir la page)."""
        etat = c.complement["enrichissement"]["etat"]
        prior_comp = (prior or {}).get("complement") or {}
        if prior and etat in ETATS_TERMINAUX:
            self._restaurer_detail(c, prior)
            if etat == "complet" and prior_comp.get("texte_avis") and prior_comp.get("format_avis") in ("html", "eforms", "fns"):
                self._fusionner_texte(c, parser_texte(prior_comp["texte_avis"], prior_comp["format_avis"]))
            if (prior.get("date_limite") and date_limite and prior["date_limite"] != date_limite) or (rectif and not prior.get("avis")):
                c.complement["carte_modifiee"] = True

    @staticmethod
    def _restaurer_detail(c: Consultation, prior: dict) -> None:
        prior_comp = prior.get("complement") or {}
        for champ in ("reference", "date_publication", "cpv", "nb_lots"):
            if not getattr(c, champ) and prior.get(champ):
                setattr(c, champ, prior[champ])
        if not c.objet:
            c.objet = _objet_fiable(prior.get("objet"), prior_comp.get("texte_avis"))
        if not c.lots and prior.get("lots"):
            c.lots = [Lot(numero=l.get("numero"), intitule=l.get("intitule") or "", description=l.get("description"),
                          cpv=list(l.get("cpv") or []), lieu=l.get("lieu"), estimation=l.get("estimation")) for l in prior["lots"]]
        if prior.get("lieux_execution") and set(prior["lieux_execution"]) - set(c.lieux_execution):
            c.lieux_execution = list(dict.fromkeys(list(c.lieux_execution) + list(prior["lieux_execution"])))
        if "fiche" in (prior.get("sources") or []) and "fiche" not in c.sources:
            c.sources.append("fiche")

    @staticmethod
    def _fusionner_texte(c: Consultation, a: AvisEmp) -> None:
        """Champs recalculés à partir du texte conservé : l'objet est **toujours** celui du parseur courant (``None`` si introuvable —
        c'est ainsi que les anciens objets « texte intégral » de la base sont corrigés au scan suivant)."""
        c.objet = a.objet
        c.complement["description"] = a.description
        if a.lots:
            c.lots = list(a.lots)
            c.nb_lots = len(a.lots)
            c.complement["lots_source"] = "avis"
        if a.cpv:
            c.cpv = list(dict.fromkeys(a.cpv))
        if a.reference and not c.reference:
            c.reference = a.reference
        if a.lieux_execution:
            c.lieux_execution = list(a.lieux_execution)
        if a.date_publication and not c.date_publication:
            c.date_publication = a.date_publication
        c.complement["liens_externes"] = c.complement.get("liens_externes") or list(a.liens_externes)

    # ---- ligne d'alerte → enrichissement d'une Consultation -----------------------------------------
    def _fusionner_alerte(self, c: Consultation, l: LigneAlerte) -> None:
        comp = c.complement
        comp["source_emp"] = l.source
        comp["alerte"] = {"parution": l.parution, "type": l.type_avis, "clos": l.clos, "date_fin": l.date_limite,
                          "actions": sorted(l.actions), "actions_grisees": list(l.actions_grisees),
                          "lots_infobulle": l.lots_infobulle, "rectificatif": l.rectificatif}
        comp["heberge_emp"] = l.heberge_emp
        comp["relais_presse"] = l.relais
        if l.dossier_uuid:
            comp["url_dossier"] = self.pf.url_dossier(l.dossier_uuid)           # enregistrée — jamais ouverte par le connecteur
        if "alertes" not in c.sources:
            c.sources.append("alertes")
        if not c.date_publication and l.parution:
            c.date_publication = l.parution
        if not c.date_limite and l.date_limite:
            c.date_limite = l.date_limite
        if not c.organisme and l.organisme:
            c.organisme = l.organisme
        if l.clos and c.statut == "en_ligne":
            c.statut = "cloturee"
        if not c.lieux_execution and l.departement:
            c.lieux_execution = codes_depuis_lieu(l.departement)
        # lots de l'infobulle : meilleur état tant que l'avis n'est pas lu (les lots de l'avis, plus complets, l'emportent)
        if l.lots and not c.lots:
            c.lots = list(l.lots)
            c.nb_lots = len(l.lots)
            comp["lots_source"] = "infobulle"
        # ligne « RECT » : signal de rectificatif porté par la plateforme (champ certain « avis » → MODIFIE au suivi)
        if l.rectificatif and not any(a.get("source") == "alertes" for a in c.avis):
            c.avis.append({"numero": l.id, "type": "Rectificatif", "url": None, "rectificatif": True, "source": "alertes"})

    # ---- avis → Consultation ----------------------------------------------------------------------
    def _fusionner_avis(self, c: Consultation, a: AvisEmp, maintenant: str, source: str) -> None:
        enr = c.complement["enrichissement"]
        enr["tente_le"] = maintenant
        enr["format"] = a.format
        enr["source"] = source
        c.complement["format_avis"] = a.format
        c.complement["pdf_octets"] = a.pdf_octets
        c.complement["liens_externes"] = list(a.liens_externes)
        if source == "public":
            c.complement["dossier"] = a.dossier
        else:
            if a.url_dossier and not c.complement.get("url_dossier"):
                uuid = self.pf.uuid_dossier(a.url_dossier)
                if uuid:
                    c.complement["url_dossier"] = self.pf.url_dossier(uuid)
            if a.dossier == "actif":
                c.complement["heberge_emp"] = True
            if a.format in ("fns", "html", "pdf"):
                c.complement["source_emp"] = c.complement.get("source_emp") or "Gratuit"     # page lue sans « option payante » = Gratuit
            if a.source_url:
                c.complement["source_url"] = a.source_url
        if a.url_rectificatif and not c.avis:
            seg = a.url_rectificatif.rstrip("/").split("/")
            num = seg[-2] if len(seg) >= 2 and seg[-2].isdigit() else seg[-1]
            c.avis = [{"numero": num, "type": "Rectificatif", "url": self.pf.url_avis(a.url_rectificatif), "rectificatif": True}]
        if a.format in ("eforms", "html", "fns") and a.texte:
            enr["etat"] = "complet"
            c.objet = a.objet                                   # jamais a.texte (décision du 19/09/2026)
            c.complement["description"] = a.description
            c.reference = a.reference or c.reference
            c.date_publication = c.date_publication or a.date_publication      # parution de la liste (stable d'un scan à l'autre) d'abord
            c.date_limite = c.date_limite or a.date_limite
            if a.organisme and not c.organisme:
                c.organisme = a.organisme
            c.cpv = list(dict.fromkeys(list(a.cpv)))
            if a.lots:
                c.lots = list(a.lots)
                c.nb_lots = len(a.lots)
                c.complement["lots_source"] = "avis"
            elif c.complement.get("lots_source") != "infobulle":
                c.lots, c.nb_lots = [], None
            if a.lieux_execution:
                c.lieux_execution = list(a.lieux_execution)
            c.complement["texte_avis"] = a.texte
            if "fiche" not in c.sources:
                c.sources.append("fiche")
        elif a.format == "pdf":
            enr["etat"] = "pdf_non_lu"
        elif a.format in ("non_disponible", "externe"):
            enr["etat"] = a.format
        else:
            enr["etat"] = "vide"
        c.complement["detail_connu"] = enr["etat"] == "complet"

    # ---- URLs ---------------------------------------------------------------------------------------
    def _choisir_urls(self, c: Consultation) -> None:
        comp = c.complement
        comp["url_source_externe"] = (comp.get("liens_externes") or [None])[0] or comp.get("url_source_externe")
        publique = comp.get("url_publique")
        c.url_avis = publique or comp.get("url_avis_prive")
        if comp.get("url_dossier") and c.statut != "cloturee":
            c.url_fiche = comp["url_dossier"]                   # Dossier stable (session requise côté navigateur) — jamais ouvert ici
        else:
            c.url_fiche = publique or comp.get("url_avis_prive")

    # ---- espace connecté ------------------------------------------------------------------------------
    def _preparer_compte(self, opt: OptionsEmp, res: ResultatCollecte) -> Optional[ClientEmpPrive]:
        info = {"utilise": False, "etat": "desactive", "message": None}
        res.stats["compte"] = info
        if not opt.utiliser_compte:
            return None
        if self.client_prive is None:
            # garde-fou : un client public simulé (tests) n'entraîne jamais la création d'un vrai client connecté
            if type(self.client) is not ClientEmp:
                info.update(etat="desactive_client_simule", message="client public non réel : aucun client connecté implicite")
                return None
            if not identifiants_disponibles():
                info.update(etat="identifiants_absents", message="EMP_LOGIN / EMP_PASSWORD non configurés : mode public seul")
                return None
            self.client_prive = ClientEmpPrive(self.pf, quota=self.client.quota)
        else:
            self.client_prive.quota = self.client.quota          # un seul compteur pour les deux clients
        try:
            if not self.client_prive.connecte:
                self.client_prive.connecter()
        except IdentifiantsAbsents as exc:
            info.update(etat="identifiants_absents", message=str(exc))
            return None
        except Exception as exc:  # connexion refusée, réseau, CAPTCHA : mode public seul, aucun secret dans le message
            info.update(etat="erreur_connexion", message=f"{type(exc).__name__}: {exc}")
            res.erreurs.append(f"compte emp: {type(exc).__name__}: {exc}")
            return None
        info.update(utilise=True, etat="connecte")
        return self.client_prive

    def _lire_alertes(self, prive: ClientEmpPrive, res: ResultatCollecte) -> dict[str, LigneAlerte]:
        """Toutes les pages de « Mes alertes reçues » → lignes **Gratuit** par identifiant. Les lignes Abonné ne laissent qu'un compteur."""
        st = {"pages": 0, "lignes": 0, "gratuit": 0, "abonne_ignores": 0, "autres_sources": 0, "gratuit_clos": 0, "gratuit_heberges": 0,
              "gratuit_relais": 0, "gratuit_rect": 0, "dossiers": 0, "compteurs_affiches": None, "erreur": None}
        res.stats["alertes"] = st
        gratuits: dict[str, LigneAlerte] = {}
        page = 1
        try:
            while page <= self.pf.max_pages_alertes:
                html = prive.page_alertes(page)
                st["pages"] += 1
                if page == 1:
                    st["compteurs_affiches"] = compteurs(html)
                for l in parser_alertes(html):
                    st["lignes"] += 1
                    if l.abonne:
                        st["abonne_ignores"] += 1               # AUCUNE donnée conservée
                        continue
                    if not l.gratuit or not l.id:
                        st["autres_sources"] += 1
                        continue
                    if l.id in gratuits:
                        continue
                    gratuits[l.id] = l
                if not a_page_suivante(html, page):
                    break
                page += 1
        except Exception as exc:
            st["erreur"] = f"{type(exc).__name__}: {exc}"
            res.erreurs.append(f"alertes emp (page {page}): {type(exc).__name__}: {exc}")
        st["gratuit"] = len(gratuits)
        st["gratuit_clos"] = sum(1 for l in gratuits.values() if l.clos)
        st["gratuit_heberges"] = sum(1 for l in gratuits.values() if l.heberge_emp)
        st["gratuit_relais"] = sum(1 for l in gratuits.values() if l.relais)
        st["gratuit_rect"] = sum(1 for l in gratuits.values() if l.rectificatif)
        st["dossiers"] = sum(1 for l in gratuits.values() if l.dossier_uuid)
        return gratuits

    # ---- ouverture d'un avis (connecté de préférence, public sinon) -----------------------------------
    def _ouvrir(self, c: Consultation, prive: Optional[ClientEmpPrive], opt: OptionsEmp, maintenant: str, reprise: bool = False) -> Optional[str]:
        """Renvoie la source utilisée (« prive » / « public ») ou ``None`` si rien n'a pu être ouvert. Lève ``QuotaAtteint``.
        ``reprise`` : seconde lecture d'un avis public « non disponible / PDF / vide » via l'espace connecté — jamais de repli public."""
        publique = c.complement.get("url_publique")
        if prive is not None and prive.connecte and opt.avis_via_compte:
            c.complement["enrichissement"]["prive_tente"] = True
            try:
                a = parser_avis_prive(prive.ouvrir_avis(c.id))
            except QuotaAtteint:
                raise
            except ErreurEspacePrive as exc:
                log.warning("avis connecté %s : %s", c.cle, exc)
                a = AvisEmp(format="erreur_prive")
            if a.format in ("fns", "html", "pdf"):
                self._fusionner_avis(c, a, maintenant, "prive")
                return "prive"
            if reprise:
                c.complement["enrichissement"]["tente_le"] = maintenant           # état public conservé, reprise notée, pas de repli
                return "prive"
            if not publique:
                self._fusionner_avis(c, a if a.format != "erreur_prive" else AvisEmp(format="vide"), maintenant, "prive")
                return "prive"
        if publique:
            html = self.client.ouvrir_avis(publique[len(self.pf.base_url):] if publique.startswith(self.pf.base_url) else publique)
            self._fusionner_avis(c, parser_avis(html), maintenant, "public")
            return "public"
        return None

    # ---- orchestration -------------------------------------------------------------------------------
    def collecter(self, profil: ProfilMetier | None = None, options: OptionsEmp | None = None,
                  etat_precedent: dict[str, dict] | None = None) -> ResultatCollecte:
        opt = options or OptionsEmp()
        criteres = opt.criteres or criteres_depuis_profil(profil)
        etat_precedent = etat_precedent or {}
        debut = time.monotonic()
        maintenant = _maintenant()
        res = ResultatCollecte(plateforme=self.pf.code, collecte_le=maintenant, consultations=[])
        quota = min(opt.quota_avis or self.pf.quota_avis_par_scan, self.pf.quota_avis_par_scan)
        self.client.quota.maximum = min(self.client.quota.maximum, quota)

        # 1. recherches publiques (une par forme de mot) → union ; relayés « 26-… » (= Abonné) exclus
        rr = RechercheEmp(self.client).executer(criteres, opt.max_pages)
        res.erreurs.extend(rr.erreurs)
        res.stats["perimetre_serveur"] = rr.nb_perimetre
        res.stats["recherches"] = {m: {"nbResult": rr.nb_par_mot.get(m), "pages": rr.pages_par_mot.get(m), "cartes": len(cs)} for m, cs in rr.cartes_par_mot.items()}
        union: dict[str, tuple[CarteEmp, list[str]]] = {}
        relayes: set[str] = set()
        for mot, cartes in rr.cartes_par_mot.items():
            for k in cartes:
                if not k.natif or self.pf.est_relaye(k.id):
                    relayes.add(k.id)
                    continue
                if k.id in union:
                    union[k.id][1].append(mot)
                else:
                    union[k.id] = (k, [mot])
        res.stats["resultats_bruts"] = sum(len(cs) for cs in rr.cartes_par_mot.values())
        res.stats["relayes_exclus"] = len(relayes)

        # 2. espace connecté (lecture seule) : alertes reçues → lignes Gratuit
        prive = self._preparer_compte(opt, res)
        gratuits: dict[str, LigneAlerte] = {}
        if prive is not None and opt.lire_alertes:
            gratuits = self._lire_alertes(prive, res)

        # 3. Consultation par candidat (meilleur état connu repris depuis le suivi), puis fusion des alertes
        index: dict[str, Consultation] = {}
        for ident, (k, mots) in union.items():
            c = self.depuis_carte(k, mots, maintenant, etat_precedent.get(self.pf.cle(ident)), profil)
            index[ident] = c
        ajoutes = fusionnes = ignores_clos = 0
        for ident, l in gratuits.items():
            if ident in index:
                self._fusionner_alerte(index[ident], l)
                fusionnes += 1
            elif l.clos or (_depassee(l.date_limite, maintenant) and not opt.inclure_alertes_closes):
                if opt.inclure_alertes_closes:
                    index[ident] = self.depuis_alerte(l, maintenant, etat_precedent.get(self.pf.cle(ident)), profil)
                    ajoutes += 1
                else:
                    ignores_clos += 1
            else:
                index[ident] = self.depuis_alerte(l, maintenant, etat_precedent.get(self.pf.cle(ident)), profil)
                ajoutes += 1
        if "alertes" in res.stats:
            res.stats["alertes"].update({"fusionnes": fusionnes, "ajoutes": ajoutes, "clos_ignores": ignores_clos})
        res.consultations = list(index.values())
        res.stats["liste_lignes"] = len(res.consultations)      # « liste active » du suivi = candidats natifs (publics + alertes Gratuit)
        res.stats["candidats"] = len(res.consultations)
        res.stats["natifs"] = len(res.consultations)
        res.stats["relayes"] = 0
        res.stats["sol_seulement_serveur"] = sum(1 for c in res.consultations if c.complement["sol_seulement_serveur"])
        res.stats["rectificatif"] = sum(1 for c in res.consultations if c.avis)
        res.stats["cloturees_date"] = sum(1 for c in res.consultations if c.statut == "cloturee")
        res.stats["avec_dossier"] = sum(1 for c in res.consultations if c.complement.get("url_dossier"))
        res.stats["gratuit_heberges"] = sum(1 for c in res.consultations if c.complement.get("heberge_emp"))
        res.stats["gratuit_relais"] = sum(1 for c in res.consultations if c.complement.get("relais_presse"))

        # 4. enrichissement ciblé sous quota commun
        file_attente: list[tuple[int, str, str, Consultation]] = []
        prive_dispo = prive is not None and prive.connecte and opt.avis_via_compte
        for c in res.consultations:
            enr = c.complement["enrichissement"]
            if enr["etat"] in ETATS_A_ENRICHIR:
                file_attente.append((enr["priorite"], enr["detecte_le"], c.id, c))
            elif opt.rouvrir_si_carte_modifiee and c.complement["carte_modifiee"] and enr["etat"] == "complet":
                file_attente.append((3, enr["detecte_le"], c.id, c))
            elif prive_dispo and enr["etat"] in ETATS_REPRISE_PRIVE and enr.get("source") != "prive" and not enr.get("prive_tente"):
                file_attente.append((5, enr["detecte_le"], c.id, c))          # avis public muet (« non disponible », PDF) : une reprise connectée
        file_attente.sort(key=lambda t: (t[0], t[1], t[2]))
        res.stats["backlog_avant"] = sum(1 for t in file_attente if t[0] in (1, 2))       # fiches nécessaires (titre muet)
        res.stats["relectures_demandees"] = sum(1 for t in file_attente if t[0] == 3)
        res.stats["qualifies_titre_a_enrichir"] = sum(1 for t in file_attente if t[0] == 4)
        res.stats["reprises_connectees_demandees"] = sum(1 for t in file_attente if t[0] == 5)
        ouverts, formats = 0, {}
        if opt.ouvrir_avis:
            for prio, _, _, c in file_attente:
                if self.client.quota.ouvertures >= quota:
                    break
                try:
                    source = self._ouvrir(c, prive, opt, maintenant, reprise=(prio == 5))
                except QuotaAtteint as exc:
                    res.stats["quota_message"] = str(exc)
                    break
                except Exception as exc:
                    c.complement["enrichissement"]["etat"] = "erreur"
                    c.complement["enrichissement"]["tente_le"] = maintenant
                    res.erreurs.append(f"avis {c.cle}: {type(exc).__name__}: {exc}")
                    continue
                if source is None:
                    continue
                ouverts += 1
                f = c.complement["enrichissement"]["format"]
                formats[f] = formats.get(f, 0) + 1
                c.complement["priorite_ouverture"] = prio
        res.stats["avis_ouverts"] = ouverts                                  # pages d'avis réellement lues
        res.stats["avis_demandes"] = self.client.quota.ouvertures            # pages demandées (≤ quota, page reCAPTCHA comprise)
        res.stats["avis_ouverts_par_source"] = dict(self.client.quota.par_source)
        res.stats["quota_avis"] = quota
        res.stats["quota_atteint"] = self.client.quota.ouvertures >= quota
        res.stats["captcha_rencontre"] = bool(self.client.quota.captcha)
        res.stats["avis_formats"] = formats
        res.stats["backlog_apres"] = sum(1 for c in res.consultations if c.complement["enrichissement"]["etat"] in ETATS_A_ENRICHIR and not c.complement["titre_suffit"])
        res.stats["avec_dossier"] = sum(1 for c in res.consultations if c.complement.get("url_dossier"))       # liens Dossier connus (alertes + avis connectés)
        res.stats["gratuit_heberges"] = sum(1 for c in res.consultations if c.complement.get("heberge_emp"))
        res.stats["lots_inspectes"] = sum(len(c.lots) for c in res.consultations)
        res.stats["lots_avec_cpv"] = sum(1 for c in res.consultations for l in c.lots if l.cpv)
        res.stats["consultations_avec_cpv"] = sum(1 for c in res.consultations if c.cpv or any(l.cpv for l in c.lots))
        res.stats["objets_egaux_au_texte"] = sum(1 for c in res.consultations if c.objet and c.objet == c.complement.get("texte_avis"))  # doit rester 0

        # 5. URLs, filtre métier + niveau de qualification
        for c in res.consultations:
            self._choisir_urls(c)
        if profil is not None:
            for c in res.consultations:
                self._qualifier(profil, c)
            res.stats["qualifiables_titre"] = sum(1 for c in res.consultations if c.profil.get("titre_suffit"))
            for niveau in ("confirme", "non_confirme", "candidat_incomplet"):
                res.stats[f"niveau_{niveau}"] = sum(1 for c in res.consultations if c.profil.get("niveau") == niveau)
            res.stats["confirmes_sols_seulement"] = sum(1 for c in res.consultations if c.profil.get("niveau") == "confirme" and c.profil.get("sols_seulement"))
            res.stats["retenues_fuzzy_implique"] = sum(1 for c in res.consultations if c.profil.get("mots_fuzzy"))
            res.stats["avec_lots_pertinents"] = sum(1 for c in res.consultations if c.profil.get("lots_correspondants"))
            if opt.conserver == "retenues":
                res.consultations = [c for c in res.consultations if c.profil.get("correspond")]

        for c in res.consultations:
            c.calculer_empreintes()
        res.stats["requetes_http"] = (getattr(self.client, "nb_requetes", 0) or 0) + (getattr(prive, "nb_requetes", 0) or 0)
        res.stats["requetes_http_compte"] = getattr(prive, "nb_requetes", 0) or 0
        res.stats["octets_recus"] = (getattr(self.client, "octets_recus", 0) or 0) + (getattr(prive, "octets_recus", 0) or 0)
        res.stats["dossiers_ouverts"] = bool(prive is not None and prive.a_ouvert_un_dossier())     # preuve : doit rester False
        res.stats["duree_s"] = round(time.monotonic() - debut, 1)
        return res

    @staticmethod
    def _qualifier(profil: ProfilMetier, c: Consultation) -> None:
        """Applique le profil interne (recherche_serveur=True : un candidat serveur n'est jamais rejeté) et trace le
        niveau de qualification et la provenance du match. La description séparée est évaluée comme source « description »."""
        # 1. le titre seul suffit-il ? (mots du profil visibles dans la carte, sans fiche)
        temoin = Consultation(plateforme=c.plateforme, id=c.id, org="", intitule=c.intitule or "", categorie=c.categorie,
                              lieux_execution=list(c.lieux_execution))
        titre_suffit = bool(profil.appliquer(temoin).get("criteres"))
        # 2. évaluation complète (titre + objet + lots + CPV) — recherche_serveur conserve le candidat
        r = profil.appliquer(c, recherche_serveur=True)
        local = [x for x in r.get("criteres", []) if x != "recherche_serveur"]
        sources: list[str] = ["recherche_serveur"] if MOT_VEILLE not in c.complement.get("mots_serveur", []) or len(c.complement.get("mots_serveur", [])) > 1 else ["veille_emp"]
        for mot, champs in (r.get("champs_source") or {}).items():
            for ch in champs:
                lib = "titre" if ch == "intitule" else ("lot" if ch.startswith("lot") else ch)
                if lib not in sources:
                    sources.append(lib)
        for x in r.get("cpv_trouves") or []:
            lib = "cpv_lot" if str(x.get("source", "")).startswith("lot") else "cpv_consultation"
            if lib not in sources:
                sources.append(lib)
        if r.get("mots_fuzzy"):
            sources.append("fuzzy")
        # 3. description séparée (jamais dans objet) : source additionnelle, ne change pas « correspond » — ignorée si l'analyse
        #    des lots a conclu au rejet (profil v3 : les lots priment) ; avec la règle v3, seul un signal fort (rd « correspond ») compte
        desc = c.complement.get("description")
        if desc and r.get("correspond"):
            td = Consultation(plateforme=c.plateforme, id=c.id, org="", objet=desc, categorie=c.categorie, lieux_execution=list(c.lieux_execution))
            rd = profil.appliquer(td)
            if rd.get("mots_trouves") and (rd.get("correspond") or not profil.regle_lots):
                sources.append("description")
                local = local or ["mots_cles"]
                for m in rd["mots_trouves"]:
                    if m not in r["mots_trouves"]:
                        r["mots_trouves"].append(m)
                r.setdefault("champs_source", {})
                for m in rd.get("champs_source") or {}:
                    r["champs_source"].setdefault(m, []).append("description")
                if "mots_cles" not in r["criteres"]:
                    r["criteres"].insert(0, "mots_cles")
        enr = c.complement.get("enrichissement", {})
        if r.get("niveau_metier") == "a_confirmer":
            niveau = "non_confirme"                      # règle v3 : lot « revêtement de sol » générique → à confirmer (DCE)
        elif local:
            niveau = "confirme"
        elif enr.get("etat") == "complet":
            niveau = "non_confirme"
        else:
            niveau = "candidat_incomplet"
        r["niveau"] = niveau
        r["match_source"] = sources
        r["titre_suffit"] = titre_suffit
        r["mots_serveur"] = c.complement.get("mots_serveur", [])
        r["detail_connu"] = enr.get("etat") == "complet"
        r["enrichissement"] = enr.get("etat")
        r["source_emp"] = c.complement.get("source_emp")
        c.profil = r
