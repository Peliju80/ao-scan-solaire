"""Collecte publique Achatpublic → :class:`ao_collecte.mpe.collecte.ResultatCollecte` (modèle commun).

Étapes (toutes en lecture seule, sans compte) :
1. **Liste** : recherche temporaire ``rechercheCsl.action`` avec la nature et les départements du profil (dates
   vides = consultations encore ouvertes, comportement serveur), pagination absolue (10 cartes/page). Chaque carte
   devient une ``Consultation`` ``en_ligne`` (clé ``achatpublic:<PCSLID>``).
   Variante ``mots_cles_serveur`` : une recherche par mot du profil (pré-filtre serveur, sous-chaîne, sans flou)
   → union ; plus rapide mais ne voit ni les fautes ni la description — non recommandée par défaut.
2. **Fiche** de chaque candidate (catégorie + zone compatibles, marchés uniques compris — le mot-clé peut être
   dans la description) : intitulés de **lots** (toujours présents), description, CPV, dates, métadonnées DCE,
   liste des avis, compteur de questions. C'est cette lecture systématique qui garantit qu'un lot
   « CARRELAGE-FAIENCE » d'une « Construction de la salle des fêtes » est vu.
3. **Avis** (``affichageAvis``, format XML rendu en HTML) des candidates alloties : CPV / lieu / estimation par
   lot rapprochés des lots de la fiche ; SIRET ; détection d'un rectificatif. Les avis PDF/DOCX sont ignorés.
4. **Filtre métier** local (``ProfilMetier`` : mots-clés tolérants OU CPV, catégorie, zone) — raison de chaque
   correspondance tracée dans ``Consultation.profil``.
5. **Vérification des absentes** : clés actives connues du suivi absentes de la liste → 1 GET fiche (clôturée ?
   disparue ? encore ouverte mais sortie du périmètre ?) avant que le suivi ne conclue.
6. Empreintes + statistiques. Aucun téléchargement, aucun ``getDceDetails``.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from ..mpe.collecte import CollecteurMpe, ResultatCollecte
from ..mpe.modele import Consultation
from ..profil_metier import ProfilMetier, racine
from ..mpe.html_utils import normaliser_pour_recherche
from .client import ClientAchatpublic
from .lieux import codes_depuis_libelle
from .parse_avis import parser_avis, rapprocher_lots
from .parse_fiche import FicheAchatpublic, parser_fiche
from .parse_liste import CarteAchatpublic, parser_liste
from .plateforme import PlateformeAchatpublic
from .recherche import CriteresAchatpublic

log = logging.getLogger(__name__)


@dataclass
class OptionsAchatpublic:
    criteres: Optional[CriteresAchatpublic] = None   # défaut : nature + départements du profil, dates vides
    max_pages: Optional[int] = None                  # None = toutes
    completer_fiche: str = "candidates"              # "candidates" (catégorie + zone compatibles) | "toutes" | "retenues" | "aucune"
    lire_avis: str = "alloties"                      # "alloties" (candidates alloties, avis XML) | "retenues" | "aucun"
    verifier_absentes: bool = True                   # clés actives connues absentes de la liste → GET fiche
    conserver: str = "toutes"                        # "toutes" | "retenues"
    mots_cles_serveur: bool = False                  # mode rapide (pré-filtre serveur par mots du profil) — voir module


def criteres_depuis_profil(profil: ProfilMetier | None) -> CriteresAchatpublic:
    if profil is None:
        return CriteresAchatpublic(nature=None, departements=[])
    return CriteresAchatpublic(nature=profil.categorie, departements=list(profil.departements))


def mots_serveur(profil: ProfilMetier) -> list[str]:
    """Mots envoyés au serveur en mode rapide : racine sans accent (« carrelage », « faience », « chape ») ; les mots
    de ≤ 4 lettres gardent leur forme complète (« sols » : « sol » attraperait « isolation »)."""
    out = []
    for mot in profil.mots_cles:
        n = normaliser_pour_recherche(mot)
        r = racine(n)
        out.append(n if len(r) <= 4 else r)
    return list(dict.fromkeys(out))


def retenue_par_lots_seulement(c: Consultation) -> bool:
    """Vrai si la correspondance ne tient qu'aux lots (aucun mot-clé dans le titre/l'objet, aucun CPV de la
    consultation) — le cas « Construction de la salle des fêtes / Lot 10 CARRELAGE-FAIENCE »."""
    p = c.profil or {}
    cs = p.get("champs_source") or {}
    cpv = p.get("cpv_trouves") or []
    if not cs and not cpv:
        return False
    mots_lots = all(all(ch.startswith("lot") for ch in chs) for chs in cs.values())
    cpv_lots = all(x.get("source", "").startswith("lot") for x in cpv)
    return mots_lots and cpv_lots


class CollecteurAchatpublic:
    def __init__(self, plateforme: PlateformeAchatpublic | None = None, client: ClientAchatpublic | None = None):
        self.pf = plateforme or PlateformeAchatpublic()
        self.client = client or ClientAchatpublic(self.pf)

    # ---- liste ---------------------------------------------------------------------------------
    def lire_liste(self, criteres: CriteresAchatpublic, max_pages: Optional[int] = None) -> tuple[list[CarteAchatpublic], dict]:
        """Toutes les pages de la recherche temporaire. Renvoie (cartes, infos) ; ``infos`` : nb_resultats annoncé,
        nb_pages, maintenance éventuelle."""
        cartes: list[CarteAchatpublic] = []
        infos: dict = {}
        page_num = 0
        vus: set[str] = set()
        while True:
            page = parser_liste(self.client.post_recherche(criteres.valeurs_formulaire(page_num)))
            if page_num == 0:
                infos = {"nb_resultats": page.nb_resultats, "nb_pages": page.nb_pages, "maintenance": page.maintenance}
                if page.maintenance:
                    log.warning("Achatpublic : bandeau de maintenance affiché — %s", page.maintenance)
                if page.aucun_resultat:
                    log.info("recherche « %s » : aucun résultat", criteres.resume)
                    return [], infos
            if page.page_courante not in (None, page_num + 1):
                log.warning("pagination : page %s obtenue au lieu de %s", page.page_courante, page_num + 1)
            for c in page.cartes:
                if c.pcslid not in vus:
                    vus.add(c.pcslid)
                    cartes.append(c)
            page_num += 1
            if not page.cartes or not page.nb_pages or page_num >= page.nb_pages or (max_pages and page_num >= max_pages):
                break
        if infos.get("nb_resultats") is not None and not max_pages and len(cartes) != infos["nb_resultats"]:
            log.warning("liste : %d cartes lues pour %s annoncées", len(cartes), infos["nb_resultats"])
        log.info("recherche « %s » : %s résultats annoncés, %d cartes lues sur %d page(s)", criteres.resume, infos.get("nb_resultats"), len(cartes), page_num)
        return cartes, infos

    # ---- conversions ---------------------------------------------------------------------------
    def depuis_carte(self, k: CarteAchatpublic) -> Consultation:
        c = Consultation(plateforme=self.pf.code, id=k.pcslid, org="", cle=self.pf.cle(k.pcslid),
                         reference=k.reference, intitule=k.intitule, categorie=k.nature, procedure=k.procedure,
                         procedure_libelle=k.procedure, organisme=k.organisme, date_limite=k.date_limite,
                         lieux_execution=codes_depuis_libelle(k.lieu_execution), lieu_execution_libelle=k.lieu_execution,
                         nb_lots=k.nb_lots, pictos=list(k.pictos), url_fiche=self.pf.url_fiche(k.pcslid),
                         sources=["liste"], statut="en_ligne")
        return c

    def _fusionner_fiche(self, c: Consultation, f: FicheAchatpublic) -> None:
        c.intitule = f.intitule or c.intitule
        c.objet = f.description or c.objet
        c.reference = f.reference or c.reference
        c.organisme = f.organisme or c.organisme
        c.categorie = c.categorie or f.nature
        c.procedure_libelle = f.procedure or c.procedure_libelle
        c.procedure = c.procedure or f.procedure
        c.date_limite = f.date_limite or c.date_limite
        c.date_publication = f.date_publication or c.date_publication
        c.date_limite_questions = f.date_limite_questions
        if f.lieu_execution:
            c.lieu_execution_libelle = f.lieu_execution
            c.lieux_execution = codes_depuis_libelle(f.lieu_execution) or c.lieux_execution
        if f.nb_lots is not None:
            c.nb_lots = f.nb_lots
        if f.lots:
            c.lots = f.lots
            c.nb_lots = len(f.lots)
        c.cpv = list(dict.fromkeys(c.cpv + f.cpv))
        c.dce = [{"id": d["id"], "nom": d["nom"], "taille": d["taille"], "date": d["date"]} for d in f.dce]
        c.avis = [{k: v for k, v in a.items()} for a in f.avis]
        c.url_avis = (self.pf.base_url + f.url_avis_original) if f.url_avis_original else None
        c.taille_rc = "RC disponible" if f.rc else c.taille_rc
        c.nb_questions = f.nb_questions
        c.date_derniere_reponse = f.date_derniere_reponse
        if f.cloturee:
            c.statut = "cloturee"
        for s in ("fiche", "lots"):
            if s not in c.sources:
                c.sources.append(s)

    # ---- sources unitaires ----------------------------------------------------------------------
    def completer_fiche(self, c: Consultation) -> FicheAchatpublic:
        f = parser_fiche(self.client.get(c.url_fiche or self.pf.url_fiche(str(c.id))))
        if not f.existe:
            c.statut = "inexistante"
            raise ValueError("fiche introuvable (PCSLID inconnu ou consultation retirée)")
        self._fusionner_fiche(c, f)
        return f

    def completer_avis(self, c: Consultation) -> dict:
        """Lit tous les avis XML de la consultation (liste ``c.avis``) : lots/CPV rapprochés depuis le plus ancien
        « Original », rectificatif détecté sur chacun. Renvoie un résumé pour les statistiques."""
        bilan = {"lus": 0, "lots_cpv": 0, "formats": [], "rectificatif": False}
        for a in c.avis:
            if a.get("format") != "XML" or not a.get("url"):
                continue
            avis = parser_avis(self.client.get(self.pf.base_url + a["url"]))
            bilan["lus"] += 1
            bilan["formats"].append(avis.format)
            a["format_contenu"] = avis.format
            if avis.rectificatif:
                a["rectificatif"] = True
                a["resume"] = (avis.texte_rectificatif or "")[:300]
                bilan["rectificatif"] = True
                if avis.date_limite and avis.date_limite > (c.date_limite or ""):
                    a["nouvelle_date_limite"] = avis.date_limite
            if avis.lots and c.lots:
                bilan["lots_cpv"] += rapprocher_lots(c.lots, avis.lots)
            elif avis.lots and not c.lots:
                c.lots = avis.lots
                c.nb_lots = len(avis.lots)
            if avis.cpv:
                c.cpv = list(dict.fromkeys(c.cpv + avis.cpv))
            c.organisme_siren = c.organisme_siren or (avis.siret[:9] if avis.siret else None)
            c.organisme_code_postal = c.organisme_code_postal or avis.code_postal
            c.organisme_nom = c.organisme_nom or avis.acheteur
        if bilan["lus"] and "avis" not in c.sources:
            c.sources.append("avis")
        return bilan

    # ---- orchestration ------------------------------------------------------------------------
    def collecter(self, profil: ProfilMetier | None = None, options: OptionsAchatpublic | None = None,
                  cles_a_verifier: Optional[list[str]] = None) -> ResultatCollecte:
        opt = options or OptionsAchatpublic()
        criteres = opt.criteres or criteres_depuis_profil(profil)
        debut = time.monotonic()
        maintenant = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        res = ResultatCollecte(plateforme=self.pf.code, collecte_le=maintenant, consultations=[])
        index: dict[str, Consultation] = {}

        # 1. liste
        try:
            if opt.mots_cles_serveur and profil is not None:
                cartes, infos = [], {}
                vus: set[str] = set()
                for mot in mots_serveur(profil):
                    crit = CriteresAchatpublic(**{**criteres.__dict__, "mot_cle": mot})
                    cs, inf = self.lire_liste(crit, opt.max_pages)
                    res.stats[f"liste_mot_{mot}"] = len(cs)
                    infos = infos or inf
                    for k in cs:
                        if k.pcslid not in vus:
                            vus.add(k.pcslid)
                            cartes.append(k)
            else:
                cartes, infos = self.lire_liste(criteres, opt.max_pages)
        except Exception as exc:
            log.exception("liste indisponible")
            res.erreurs.append(f"liste: {exc}")
            cartes, infos = [], {}
        else:
            res.stats["liste_lignes"] = len(cartes)
            res.stats["liste_annoncee"] = infos.get("nb_resultats")
            if infos.get("maintenance"):
                res.stats["maintenance"] = infos["maintenance"]
        for k in cartes:
            index[self.pf.cle(k.pcslid)] = self.depuis_carte(k)
        res.consultations = list(index.values())
        res.stats["examinees"] = len(res.consultations)
        res.stats["marches_uniques"] = sum(1 for c in res.consultations if c.nb_lots == 0)
        res.stats["alloties"] = sum(1 for c in res.consultations if (c.nb_lots or 0) > 0)

        # 2. candidates + fiches
        if profil is not None:
            candidates = [c for c in res.consultations if profil.candidat(c)]
        else:
            candidates = list(res.consultations)
        res.stats["candidates_geo"] = len(candidates)
        res.stats["candidates_zone_possible"] = sum(1 for c in candidates if profil is not None and profil.zone(c.lieux_execution) == "possible")
        cibles_fiche = {"candidates": candidates, "toutes": res.consultations, "retenues": [], "aucune": []}[opt.completer_fiche]
        fiches: dict[str, FicheAchatpublic] = {}
        for c in cibles_fiche:
            try:
                fiches[c.cle] = self.completer_fiche(c)
            except Exception as exc:
                res.erreurs.append(f"fiche {c.cle}: {exc}")
        res.stats["fiches"] = len(fiches)
        res.stats["fiches_cloturees"] = sum(1 for c in cibles_fiche if c.statut == "cloturee")
        res.stats["lots_inspectes"] = sum(len(c.lots) for c in cibles_fiche)

        # 3. avis (CPV par lot) des candidates alloties
        def _avis(cibles: list[Consultation]) -> None:
            n, lots_cpv, rectifs, formats = 0, 0, 0, {}
            for c in cibles:
                if "avis" in c.sources or not c.avis:
                    continue
                try:
                    b = self.completer_avis(c)
                except Exception as exc:
                    res.erreurs.append(f"avis {c.cle}: {exc}")
                    continue
                n += b["lus"]
                lots_cpv += b["lots_cpv"]
                rectifs += 1 if b["rectificatif"] else 0
                for fmt in b["formats"]:
                    formats[fmt] = formats.get(fmt, 0) + 1
            res.stats["avis_lus"] = res.stats.get("avis_lus", 0) + n
            res.stats["lots_avec_cpv_avis"] = res.stats.get("lots_avec_cpv_avis", 0) + lots_cpv
            res.stats["consultations_rectificatif"] = res.stats.get("consultations_rectificatif", 0) + rectifs
            cumul = res.stats.setdefault("avis_formats", {})
            for k, v in formats.items():
                cumul[k] = cumul.get(k, 0) + v

        if opt.lire_avis == "alloties":
            _avis([c for c in cibles_fiche if (c.nb_lots or 0) > 0])

        # 4. filtre métier
        if profil is not None:
            for c in res.consultations:
                profil.appliquer(c)
            if opt.completer_fiche == "retenues":
                for c in res.retenues:
                    try:
                        fiches[c.cle] = self.completer_fiche(c)
                    except Exception as exc:
                        res.erreurs.append(f"fiche {c.cle}: {exc}")
                    profil.appliquer(c)
                res.stats["fiches"] = len(fiches)
            if opt.lire_avis == "retenues":
                _avis([c for c in res.retenues if (c.nb_lots or 0) > 0])
                for c in res.retenues:
                    profil.appliquer(c)
            elif opt.lire_avis == "alloties":
                for c in cibles_fiche:          # CPV de lots désormais connus → réévaluer
                    if "avis" in c.sources:
                        profil.appliquer(c)

        # 5. clés actives connues absentes de la liste
        if opt.verifier_absentes and cles_a_verifier:
            absentes = [cle for cle in cles_a_verifier if cle not in index and cle.startswith(self.pf.code + ":")]
            n_ouvertes = 0
            for cle in absentes:
                pcslid = self.pf.pcslid_depuis_cle(cle)
                c = Consultation(plateforme=self.pf.code, id=pcslid, org="", cle=cle, url_fiche=self.pf.url_fiche(pcslid), sources=[], statut="hors_liste")
                try:
                    self.completer_fiche(c)
                except Exception as exc:
                    if c.statut != "inexistante":       # erreur réseau/parsing : on ne conclut rien (statut hors_liste)
                        res.erreurs.append(f"verification {cle}: {exc}")
                else:
                    if c.statut != "cloturee":
                        c.statut = "en_ligne"        # toujours ouverte : sortie du périmètre (nature/lieu modifiés ?)
                        n_ouvertes += 1
                    if profil is not None:
                        profil.appliquer(c)
                index[cle] = c
                res.consultations.append(c)
            res.stats["verifications_absentes"] = len(absentes)
            res.stats["verifications_absentes_en_ligne"] = n_ouvertes

        # 6. conservation, empreintes, statistiques
        if opt.conserver == "retenues" and profil is not None:
            garder = {c.cle for c in res.retenues} | set(cles_a_verifier or [])
            res.consultations = [c for c in res.consultations if c.cle in garder]
        for c in res.consultations:
            c.collecte_le = maintenant
            c.calculer_empreintes()
        if profil is not None:
            res.stats["retenues"] = len(res.retenues)
            res.stats.update(CollecteurMpe._stats_profil(res))
            res.stats["retenues_sols_seulement"] = sum(1 for c in res.retenues if c.profil.get("sols_seulement"))
            res.stats["retenues_lots_seulement"] = sum(1 for c in res.retenues if retenue_par_lots_seulement(c))
        res.stats["requetes_http"] = self.client.nb_requetes
        res.stats["octets_recus"] = self.client.octets_recus
        res.stats["consultations"] = len(res.consultations)
        res.stats["duree_s"] = round(time.monotonic() - debut, 1)
        return res
