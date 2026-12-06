"""Collecte AWS Solutions → :class:`ao_collecte.mpe.collecte.ResultatCollecte` (modèle commun).

Pipeline (architecture validée le 19/09/2026, audit §10-11, décisions du propriétaire) — **compte utilisé pour le jeton seulement,
lecture seule absolue** :

1. **Authentification** Keycloak (jeton en mémoire, renouvelé si besoin — :mod:`auth`).
2. **Deux recherches temporaires** (jamais combinées : mots + CPV = ET côté serveur) : A = mots métier (``carrelage faience chape
   sols``, OU serveur) ; B = ``must_CPV`` (5 codes exacts, dont 45432100 = présélection serveur seulement) ; toutes deux × Travaux ×
   région 84 (lieux d'exécution = les 12 départements) × en cours. Toutes les pages (50 par page, ``totalPages`` lu).
3. **Union dédoublonnée** par ``referenceAWS`` avec provenance (``mots`` / ``cpv`` / ``les_deux``) ; ``uuid`` conservé en secours.
4. **Consultation par candidat** depuis l'élément de liste (titre, référence, acheteur, dates, ``rectifie``, ``annule``, lots en
   libellés) ; **signature de liste** (date limite, objet, référence, lots, rectifie, annule). Si le suivi connaît déjà la consultation
   avec la même signature et un avis déjà lu : détail repris (objet long, CPV, lots complets, lieux, procédure) **sans réouverture**.
5. **Avis public** (1 GET, + 1 si la page est un rectificatif seul → version consolidée) pour les candidats NOUVEAUX, à signature de
   liste **modifiée**, ou dont l'avis n'a jamais été lu : numéro / intitulé / description / CPV / lieu de chaque lot, CPV principal,
   lieu d'exécution principal, procédure, description, rectificatifs « Au lieu de / Lire ». Jamais RC / DCE / question / dépôt.
6. **Vérification unitaire** (1 requête, sans dates) des consultations actives connues absentes des deux recherches → clôturée,
   annulée (``annule``) ou toujours en ligne (les absentes du serveur restent absentes → DISPARU par le suivi générique).
7. **``ProfilMetier``** interne inchangé (mots OU CPV préfixes, fuzzy local, « sol » strict) avec ``recherche_serveur=True`` ; niveau
   ``confirme`` / ``non_confirme`` / ``candidat_incomplet`` ; provenance ``match_source`` ; **mesure 45432100** (découvert par CPV
   seulement, 45432100 sans autre code serveur, pertinence d'après les mots métier des lots).
8. Empreintes ; le suivi SQLite générique fait le reste (NOUVEAU / IDENTIQUE / MODIFIE / REAPPARU / CLOTURE / DISPARU).
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from ..mpe.collecte import ResultatCollecte
from ..mpe.modele import Consultation, Lot
from ..profil_metier import ProfilMetier, prefixe_cpv, racine
from ..mpe.html_utils import normaliser_pour_recherche
from .auth import ErreurAuthentification, masquer
from .client import CaptchaRencontre, ClientAws
from .lieux import codes_depuis_adresse, codes_depuis_principal
from .parse_avis import AvisAws, parser_avis, url_versions
from .parse_liste import ElementAws, parser_element
from .plateforme import PLATEFORME_AWS, PlateformeAws
from .recherche import CriteresAws, RechercheAws, criteres_depuis_profil

log = logging.getLogger(__name__)

CPV_MESURE = "45432100"                                   # code de présélection serveur à évaluer (décision du 19/09/2026)
ETATS_A_LIRE = {"non_tente", "erreur", "captcha", "vide", "sans_url"}


@dataclass
class OptionsAws:
    criteres: Optional[CriteresAws] = None      # défaut : mots + CPV serveur dérivés du profil interne / de la plateforme
    max_pages: Optional[int] = None             # None = toutes les pages de chaque recherche (jamais codé en dur)
    ouvrir_avis: bool = True                    # lecture des avis publics nécessaires (nouveaux, modifiés, jamais lus)
    rouvrir_si_liste_modifiee: bool = True      # signature de liste changée → relecture de l'avis
    verifier_absentes: bool = True              # vérification unitaire des actives connues absentes des recherches
    max_avis: Optional[int] = None              # garde-fou facultatif sur le nombre d'avis ouverts par scan (None = tous)
    conserver: str = "toutes"                   # "toutes" (candidats serveur) | "retenues"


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


def _decouverte(provenances: list[str]) -> str:
    p = set(provenances)
    if "mots" in p and "cpv" in p:
        return "les_deux"
    if "cpv" in p:
        return "cpv"
    if "mots" in p:
        return "mots"
    return "verification"


class CollecteurAws:
    def __init__(self, plateforme: PlateformeAws | None = None, client: ClientAws | None = None):
        self.pf = plateforme or PLATEFORME_AWS
        self.client = client or ClientAws(self.pf)

    # ---- élément de liste → Consultation --------------------------------------------------------------
    def depuis_element(self, el: ElementAws, provenances: list[str], maintenant: str, prior: dict | None = None,
                       categorie: str | None = "Travaux") -> Consultation:
        prior = prior or {}
        prior_comp = prior.get("complement") or {}
        prior_enr = prior_comp.get("enrichissement") or {}
        sig = el.signature_liste()
        c = Consultation(
            plateforme=self.pf.code, id=el.reference_aws, org="", cle=self.pf.cle(el.reference_aws),
            reference=el.ref_acheteur, intitule=el.objet, organisme=el.acheteur, organisme_nom=el.acheteur,
            categorie=categorie, type_avis="AAPC", date_publication=el.date_publication, date_limite=el.date_limite,
            lots=[Lot(numero=l.numero, intitule=l.libelle) for l in el.lots], nb_lots=len(el.lots) if el.lots else None,
            url_fiche=el.url_avis, url_avis=el.url_avis, url_rc=el.url_rc,
            sources=["liste"] if provenances != ["verification"] else ["verification"], champs_certains=["avis"],
            collecte_le=maintenant)
        if el.rectifie:
            c.avis.append({"numero": f"RECT-{el.rectifie}", "type": "Rectificatif", "date": el.rectifie, "rectificatif": True})
        if el.annule:
            c.avis.append({"numero": f"ANNUL-{el.annule}", "type": "Annulation", "date": el.annule})
        c.statut = "cloturee" if (el.annule or _depassee(el.date_limite, maintenant)) else "en_ligne"
        etat = prior_enr.get("etat") or "non_tente"
        if etat == "complet" and not prior_comp.get("detail_connu"):
            etat = "non_tente"
        liste_modifiee = bool(prior) and prior_comp.get("signature_liste") != sig
        c.complement = {
            "uuid": el.uuid, "decouverte": _decouverte(provenances), "recherches": sorted(provenances),
            "signature_liste": sig, "liste_modifiee": liste_modifiee,
            "urls": {"rc": el.url_rc, "dce": el.url_dce, "correspondance": el.url_corres, "demat": el.url_demat},   # jamais appelées
            "demat_source": el.demat_source, "diffusion": el.diffusion, "annule": el.annule, "rectifie": el.rectifie,
            "region_serveur": self.pf.region_serveur,
            "enrichissement": {"etat": etat, "detecte_le": prior_enr.get("detecte_le") or maintenant, "tente_le": prior_enr.get("tente_le"),
                               "url_lue": prior_enr.get("url_lue"), "format": prior_enr.get("format")},
            "detail_connu": etat == "complet",
            "rectificatifs": list(prior_comp.get("rectificatifs") or []),
            "date_limite_avis": prior_comp.get("date_limite_avis"),
        }
        if prior and etat == "complet":
            self._restaurer_detail(c, prior)
        for r in c.complement["rectificatifs"]:          # rectificatifs lus dans l'avis (dates antérieures à « rectifie ») : conservés
            if r.get("date") and not any(x.get("date") == r["date"] for x in c.avis):
                c.avis.append({"numero": f"RECT-{r['date']}", "type": "Rectificatif", "date": r["date"], "rectificatif": True})
        return c

    @staticmethod
    def _restaurer_detail(c: Consultation, prior: dict) -> None:
        """Meilleur état connu (avis déjà lu lors d'un scan précédent) — tant que l'avis n'est pas relu."""
        for champ in ("objet", "procedure_libelle", "cpv", "lieux_execution", "lieu_execution_libelle", "date_publication", "reference"):
            if not getattr(c, champ) and prior.get(champ):
                setattr(c, champ, prior[champ])
        if prior.get("lots"):
            c.lots = [Lot(numero=l.get("numero"), intitule=l.get("intitule") or "", description=l.get("description"),
                          cpv=list(l.get("cpv") or []), lieu=l.get("lieu"), estimation=l.get("estimation")) for l in prior["lots"]]
            c.nb_lots = len(c.lots)
        if "fiche" in (prior.get("sources") or []) and "fiche" not in c.sources:
            c.sources.append("fiche")
        if not c.lieux_execution:                        # ré-analyse hors ligne (parseur de lieux amélioré) sans relire l'avis
            lieux = codes_depuis_principal(c.lieu_execution_libelle)
            for l in c.lots:
                for d in codes_depuis_adresse(l.lieu):
                    if d not in lieux:
                        lieux.append(d)
            c.lieux_execution = lieux

    # ---- avis → Consultation -----------------------------------------------------------------------------
    def _fusionner_avis(self, c: Consultation, a: AvisAws, maintenant: str, url_lue: str | None) -> None:
        enr = c.complement["enrichissement"]
        enr["tente_le"] = maintenant
        enr["url_lue"] = url_lue
        enr["format"] = a.format
        if a.format != "complet":
            enr["etat"] = "vide" if a.format == "vide" else "rectificatif_seul"
            c.complement["detail_connu"] = False
            if a.rectificatifs:
                c.complement["rectificatifs"] = [{"date": r.date, "rubriques": r.rubriques} for r in a.rectificatifs]
            return
        enr["etat"] = "complet"
        c.objet = a.description or a.objet or c.objet
        c.intitule = c.intitule or a.objet
        c.reference = c.reference or a.reference
        c.organisme = c.organisme or a.acheteur
        c.organisme_nom = c.organisme_nom or a.acheteur
        c.categorie = a.type_marche or c.categorie
        c.procedure_libelle = a.procedure_libelle or c.procedure_libelle
        c.date_publication = c.date_publication or a.date_publication
        c.complement["date_limite_avis"] = a.date_limite          # la liste (dateExp) reste la référence : plus fraîche après rectificatif
        c.date_limite = c.date_limite or a.date_limite
        c.cpv = list(dict.fromkeys(a.cpv))
        if a.lots:
            c.lots = list(a.lots)
            c.nb_lots = len(a.lots)
        elif not c.lots and "divisée en lots : non" in (a.forme or "").lower():
            c.nb_lots = 0
        if a.lieux_execution:
            c.lieux_execution = list(a.lieux_execution)
        c.lieu_execution_libelle = a.lieu_principal or c.lieu_execution_libelle
        if a.rectificatifs:
            c.complement["rectificatifs"] = [{"date": r.date, "rubriques": r.rubriques} for r in a.rectificatifs]
            for r in a.rectificatifs:
                if r.date and not any(x.get("date") == r.date for x in c.avis):
                    c.avis.append({"numero": f"RECT-{r.date}", "type": "Rectificatif", "date": r.date, "rectificatif": True})
        c.complement["champs_avis"] = {k: v for k, v in a.champs.items() if k in ("critères d'attribution", "quantité ou étendue", "offres")}
        c.complement["detail_connu"] = True
        if "fiche" not in c.sources:
            c.sources.append("fiche")

    def _lire_avis(self, c: Consultation, maintenant: str, res: ResultatCollecte) -> bool:
        """Ouvre l'avis (et sa version consolidée si la page n'est qu'un rectificatif). Renvoie False si un CAPTCHA impose l'arrêt."""
        enr = c.complement["enrichissement"]
        url = c.url_avis
        if not url:
            enr["etat"] = "sans_url"
            return True
        try:
            a = parser_avis(self.client.ouvrir_avis(url), url)
            if a.format == "rectificatif_seul" and not a.url_consolide:
                # page /Annonces/<ref>.htm d'un rectificatif seul, sans liste des versions : la même publication vue par
                # /avis/index.cfm?fuseaction=pub.affPublication&refPub=<ref> expose le <select> des versions (observé le 19/09/2026)
                u2 = url_versions(url)
                if u2:
                    a2 = parser_avis(self.client.ouvrir_avis(u2), u2)
                    a.url_consolide, a.url_origine = a2.url_consolide, a2.url_origine
            if a.format == "rectificatif_seul" and a.url_consolide:
                rect = list(a.rectificatifs)
                a = parser_avis(self.client.ouvrir_avis(a.url_consolide), a.url_consolide)
                for r in rect:
                    if not any(x.date == r.date for x in a.rectificatifs):
                        a.rectificatifs.append(r)
                url = a.url_consolide or url
        except CaptchaRencontre as exc:
            enr["etat"] = "captcha"
            enr["tente_le"] = maintenant
            res.erreurs.append(f"avis {c.cle}: {exc}")
            res.stats["captcha_rencontre"] = True
            return False
        except Exception as exc:
            enr["etat"] = "erreur"
            enr["tente_le"] = maintenant
            res.erreurs.append(f"avis {c.cle}: {exc.__class__.__name__}: {masquer(str(exc))}")
            return True
        self._fusionner_avis(c, a, maintenant, url)
        return True

    # ---- orchestration -------------------------------------------------------------------------------------
    def collecter(self, profil: ProfilMetier | None = None, options: OptionsAws | None = None,
                  etat_precedent: dict[str, dict] | None = None, cles_a_verifier: list[str] | None = None) -> ResultatCollecte:
        opt = options or OptionsAws()
        criteres = opt.criteres or criteres_depuis_profil(profil, self.pf)
        etat_precedent = etat_precedent or {}
        debut = time.monotonic()
        maintenant = _maintenant()
        res = ResultatCollecte(plateforme=self.pf.code, collecte_le=maintenant, consultations=[])
        categorie = criteres.domaine[0] if len(criteres.domaine) == 1 else None
        res.stats["mots_serveur"] = list(criteres.mots)
        res.stats["cpv_serveur"] = list(criteres.cpv)
        res.stats["region_serveur"] = criteres.region

        # 1-2. authentification + recherches
        try:
            self.client.auth.jeton()
        except ErreurAuthentification as exc:
            res.erreurs.append(f"liste authentification: {exc}")
            res.stats["authentification"] = "KO"
            res.stats["duree_s"] = round(time.monotonic() - debut, 1)
            return res
        res.stats["authentification"] = "OK"
        rr = RechercheAws(self.client, self.pf).executer(criteres, opt.max_pages)
        res.erreurs.extend(rr.erreurs)
        res.stats["recherches"] = {nom: {"total": rr.total_par_recherche.get(nom), "pages": rr.pages_par_recherche.get(nom), "elements": len(el)}
                                   for nom, el in rr.elements_par_recherche.items()}
        res.stats["resultats_bruts"] = sum(len(el) for el in rr.elements_par_recherche.values())

        # 3-4. union → Consultation
        union = rr.union()
        res.stats["liste_lignes"] = len(union)
        res.stats["doublons_mots_cpv"] = sum(1 for _, prov in union.values() if len(prov) > 1)
        res.stats["decouverte"] = {"mots": 0, "cpv": 0, "les_deux": 0}
        index: dict[str, Consultation] = {}
        for ref, (brut, prov) in union.items():
            el = parser_element(brut)
            if el is None:
                continue
            c = self.depuis_element(el, prov, maintenant, etat_precedent.get(self.pf.cle(ref)), categorie)
            res.stats["decouverte"][c.complement["decouverte"]] += 1
            index[c.cle] = c

        # 6. vérification unitaire des actives connues absentes
        verifiees = 0
        if opt.verifier_absentes and cles_a_verifier and not any(e.startswith("liste") for e in res.erreurs):
            rech = RechercheAws(self.client, self.pf)
            for cle in cles_a_verifier:
                if cle in index:
                    continue
                ref = self.pf.id_depuis_cle(cle)
                if not ref:
                    continue
                try:
                    brut = rech.unitaire(ref)
                except Exception as exc:
                    res.erreurs.append(f"verification {cle}: {exc.__class__.__name__}: {masquer(str(exc))}")
                    continue
                verifiees += 1
                el = parser_element(brut) if brut else None
                if el is None:
                    continue                      # inconnue du serveur → absente → DISPARU (suivi générique)
                c = self.depuis_element(el, ["verification"], maintenant, etat_precedent.get(cle), categorie)
                index[c.cle] = c
        res.stats["verifiees_unitairement"] = verifiees
        res.consultations = list(index.values())
        res.stats["candidats"] = len(res.consultations)
        res.stats["annulees"] = sum(1 for c in res.consultations if c.complement.get("annule"))
        res.stats["rectifiees"] = sum(1 for c in res.consultations if c.complement.get("rectifie"))
        res.stats["cloturees_date"] = sum(1 for c in res.consultations if c.statut == "cloturee" and not c.complement.get("annule"))

        # 5. avis publics nécessaires
        a_lire = []
        for c in res.consultations:
            enr = c.complement["enrichissement"]
            if c.statut != "en_ligne" and c.complement["detail_connu"]:
                continue
            if enr["etat"] in ETATS_A_LIRE or not c.complement["detail_connu"]:
                a_lire.append(("jamais_lu", c))
            elif opt.rouvrir_si_liste_modifiee and c.complement["liste_modifiee"]:
                a_lire.append(("liste_modifiee", c))
        res.stats["avis_a_lire"] = {"jamais_lu": sum(1 for m, _ in a_lire if m == "jamais_lu"), "liste_modifiee": sum(1 for m, _ in a_lire if m == "liste_modifiee")}
        ouverts = 0
        if opt.ouvrir_avis:
            for motif, c in a_lire:
                if opt.max_avis is not None and ouverts >= opt.max_avis:
                    break
                c.complement["motif_lecture"] = motif
                if not self._lire_avis(c, maintenant, res):
                    break
                ouverts += 1
        res.stats["avis_ouverts"] = ouverts
        res.stats["avis_non_lus"] = sum(1 for c in res.consultations if not c.complement["detail_connu"] and c.statut == "en_ligne")
        res.stats["lots_inspectes"] = sum(len(c.lots) for c in res.consultations)
        res.stats["lots_avec_cpv"] = sum(1 for c in res.consultations for l in c.lots if l.cpv)
        res.stats["consultations_avec_cpv"] = sum(1 for c in res.consultations if c.cpv or any(l.cpv for l in c.lots))

        # 7. filtre métier + provenance + mesure 45432100
        if profil is not None:
            for c in res.consultations:
                self._qualifier(profil, c, criteres)
            for niveau in ("confirme", "non_confirme", "candidat_incomplet"):
                res.stats[f"niveau_{niveau}"] = sum(1 for c in res.consultations if c.profil.get("niveau") == niveau)
            res.stats["retenues"] = sum(1 for c in res.consultations if c.profil.get("correspond"))
            res.stats["retenues_sols_seulement"] = sum(1 for c in res.consultations if c.profil.get("correspond") and c.profil.get("sols_seulement"))
            res.stats["retenues_fuzzy_implique"] = sum(1 for c in res.consultations if c.profil.get("mots_fuzzy"))
            res.stats["zones"] = {}
            for c in res.consultations:
                z = c.profil.get("zone")
                res.stats["zones"][z] = res.stats["zones"].get(z, 0) + 1
            res.stats["mesure_45432100"] = self._mesure_cpv(res.consultations)
            if opt.conserver == "retenues":
                res.consultations = [c for c in res.consultations if c.profil.get("correspond")]

        for c in res.consultations:
            c.calculer_empreintes()
        res.stats["requetes_http"] = self.client.nb_requetes + getattr(self.client.auth, "nb_requetes", 0)
        res.stats["requetes_recherche"] = self.client.nb_recherches
        res.stats["requetes_avis"] = self.client.nb_avis
        res.stats["connexions"] = getattr(self.client.auth, "nb_connexions", None)
        res.stats["refresh_jeton"] = getattr(self.client.auth, "nb_refresh", None)
        res.stats["octets_recus"] = self.client.octets_recus
        res.stats["duree_s"] = round(time.monotonic() - debut, 1)
        return res

    # ---- qualification --------------------------------------------------------------------------------------
    @staticmethod
    def _qualifier(profil: ProfilMetier, c: Consultation, criteres: CriteresAws) -> None:
        """Profil interne (``recherche_serveur=True`` : un candidat serveur n'est jamais rejeté pour absence de mot), niveau de
        qualification, provenance du match, mesure du code 45432100."""
        temoin = Consultation(plateforme=c.plateforme, id=c.id, org="", intitule=c.intitule or "", categorie=c.categorie,
                              lieux_execution=list(c.lieux_execution))
        titre_suffit = bool(profil.appliquer(temoin).get("criteres"))
        r = profil.appliquer(c, recherche_serveur=True)
        local = [x for x in r.get("criteres", []) if x != "recherche_serveur"]
        detail = c.complement.get("detail_connu")
        niveau = "confirme" if local else ("non_confirme" if detail else "candidat_incomplet")
        if r.get("niveau_metier") == "a_confirmer":
            niveau = "non_confirme"                      # règle v3 : lot « revêtement de sol » générique → à confirmer (DCE)
        sources: list[str] = []
        dec = c.complement.get("decouverte")
        sources.append({"mots": "recherche_mot", "cpv": "recherche_cpv", "les_deux": "les_deux"}.get(dec, "verification"))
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
        cpvs = set(c.cpv) | {code for l in c.lots for code in l.cpv}
        autres_codes = set(criteres.cpv) - {CPV_MESURE}
        mots_hors_sols = [m for m in r.get("mots_trouves", []) if racine(normaliser_pour_recherche(m.split("≈")[0])) != "sol"]
        r["niveau"] = niveau
        r["match_source"] = sources
        r["decouverte"] = dec
        r["titre_suffit"] = titre_suffit
        r["mots_serveur"] = list(criteres.mots)
        r["detail_connu"] = bool(detail)
        r["enrichissement"] = c.complement.get("enrichissement", {}).get("etat")
        r["cpv_45432100"] = CPV_MESURE in cpvs
        r["uniquement_cpv_45432100"] = dec == "cpv" and CPV_MESURE in cpvs and not (cpvs & autres_codes)
        r["mots_metier_hors_sols"] = mots_hors_sols
        c.profil = r

    @staticmethod
    def _mesure_cpv(consultations: list[Consultation]) -> dict:
        """Utilité réelle du code 45432100 (présélection serveur) : découvertes uniquement par lui, pertinence d'après les mots métier
        (carrelage / faïence / chape) des lots, bruit probable sinon (sols souples, parquet, résine…)."""
        avec = [c for c in consultations if c.profil.get("cpv_45432100")]
        seuls = [c for c in avec if c.profil.get("uniquement_cpv_45432100")]
        pertinents = [c for c in seuls if c.profil.get("mots_metier_hors_sols")]
        bruit = [c for c in seuls if not c.profil.get("mots_metier_hors_sols")]

        def _d(c: Consultation) -> dict:
            return {"cle": c.cle, "intitule": (c.intitule or "")[:90], "mots": c.profil.get("mots_trouves"),
                    "lots_45432100": [l.intitule for l in c.lots if CPV_MESURE in l.cpv]}
        return {"resultats_contenant": len(avec), "deja_par_mots": sum(1 for c in avec if c.profil.get("decouverte") in ("mots", "les_deux")),
                "uniquement_cpv": len(seuls), "uniquement_cpv_pertinents": [_d(c) for c in pertinents],
                "uniquement_cpv_bruit_probable": [_d(c) for c in bruit]}
