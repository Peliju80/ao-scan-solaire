"""Moteur de collecte MPE : RSS (base) + liste (actualisation) + lots/fiche (à la demande).

Étapes (toutes en lecture seule, accès publics) :
1. Flux RSS (``rssOnline.xml`` ou ``rssTr.xml``) → consultations ``AAPC`` avec titre, objet, dates, acheteur,
   CPV, **intitulés de lots** (1 requête).
2. Liste, selon ``OptionsCollecte.mode_liste`` :
   - ``"all_cons"`` (Ain, ~50 consultations) : énumération complète ``&AllCons`` paginée ;
   - ``"recherche"`` (PLACE, ~2 000 consultations) : recherche publique **temporaire** ``lancerRecherche`` avec
     les critères du profil (mots-clés, catégorie, type d'annonce, départements — dates vides), paginée.
   Les consultations lues dans la liste sont marquées ``en_ligne`` ; celles du RSS seul ``rss_seulement``.
   En mode recherche, une 2e recherche temporaire par mots-clés **sans filtre de département** (GET ``keyWord=``)
   ramène les consultations « France entière » / lieux inconnus que le filtre départemental du serveur exclut.
3. Popup lots (a) pour les consultations alloties sans lots connus (publiées après le RSS) ; (b) pour **toutes les
   candidates** du profil (catégorie/zone compatibles), même sans balise ``Lot`` dans le RSS : lots lus et
   normalisés, ou ``nb_lots = 0`` explicite → ``detail_lots_connu`` fiable. Seules les consultations dont la
   liste a établi « marché unique » (``nb_lots == 0``) ne sont pas interrogées.
4. Filtre métier (facultatif). En mode recherche, une consultation renvoyée par le serveur est conservée même
   sans correspondance locale (critère ``recherche_serveur`` tracé).
5. En mode recherche : vérification unitaire ``AllCons&id=`` (1 GET) des retenues absentes des résultats
   serveur (retenues par CPV, « France entière », lieux inconnus…) et des clés actives connues du suivi
   → statut ``en_ligne`` + date limite fraîche si la consultation est toujours en ligne.
6. Fiche pour les consultations retenues (tailles RC/DCE, complément, nb questions, CPV, entité d'achat) —
   jamais de retrait.
7. Empreintes. En mode recherche, seules les retenues (et les clés vérifiées) sont conservées dans le résultat
   (``conserver = "retenues"``) ; le nombre de consultations examinées est dans ``stats["examinees"]``.
"""
from __future__ import annotations

import logging
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from .client import ClientMpe
from .modele import Consultation, Lot, PlateformeMpe
from .parse_fiche import parser_fiche
from .parse_liste import LigneListe, PageListe, parser_liste
from .parse_lots import parser_lots
from .parse_rss import ItemRss, parser_rss
from .recherche import CIBLE_LANCER_RECHERCHE, CriteresRecherche

log = logging.getLogger(__name__)

TYPES_AVIS_CONSULTATION = {"AAPC", "AC", None}
_RS = "ctl0$CONTENU_PAGE$resultSearch$"


@dataclass
class OptionsCollecte:
    utiliser_rss: bool = True
    utiliser_liste: bool = True
    mode_liste: str = "all_cons"               # "all_cons" | "recherche"
    criteres_recherche: Optional[CriteresRecherche] = None   # requis en mode "recherche"
    max_pages_liste: Optional[int] = None      # None = toutes
    completer_lots: bool = True                # popup lots si allotie et lots inconnus
    completer_lots_candidats: bool = True      # popup lots de TOUTES les candidates du profil (catégorie + zone), même sans
                                               # balise Lot dans le RSS → nb_lots fiabilisé (0 si marché unique), detail_lots_connu
    recherche_nationale: bool = True           # mode recherche : 2e recherche temporaire par mots-clés SANS filtre de département
                                               # (GET keyWord=…) pour les consultations « FR » / lieux inconnus, qualifiées localement
    enrichir_lots_retenues: bool = True        # popup lots (description + CPV par lot) pour les consultations retenues
    verifier_unitaire: bool = True             # mode recherche : GET AllCons&id= pour les retenues hors résultats serveur
    completer_fiche: str = "retenues"          # "aucune" | "retenues" | "toutes"
    conserver: Optional[str] = None            # "toutes" | "retenues" ; défaut : toutes (all_cons) / retenues (recherche)


@dataclass
class ResultatCollecte:
    plateforme: str
    collecte_le: str
    consultations: list[Consultation]
    rss_genere_le: Optional[str] = None
    stats: dict = field(default_factory=dict)
    erreurs: list[str] = field(default_factory=list)

    @property
    def retenues(self) -> list[Consultation]:
        return [c for c in self.consultations if c.profil.get("correspond")]


# ---- conversions ---------------------------------------------------------------------------
def _depuis_rss(pf: PlateformeMpe, it: ItemRss) -> Consultation:
    c = Consultation(plateforme=pf.code, id=it.id, org=it.org, reference=it.reference, intitule=it.titre,
                     objet=it.objet, type_avis=it.type_avis, procedure=it.procedure, categorie=it.categorie,
                     organisme_nom=it.organisme_nom, organisme_siren=it.organisme_siren,
                     organisme_code_postal=it.organisme_code_postal, entite_achat=it.entite_achat,
                     date_publication=it.date_publication, date_limite=it.date_limite,
                     lieux_execution=list(it.lieux_execution), cpv=list(it.cpv),
                     lots=[Lot(numero=i + 1, intitule=l) for i, l in enumerate(it.lots)],
                     nb_lots=len(it.lots) if it.lots else None, sources=["rss"], statut="rss_seulement")
    _urls(pf, c)
    return c


def _fusionner_ligne(pf: PlateformeMpe, c: Consultation | None, l: LigneListe) -> Consultation:
    if c is None:
        c = Consultation(plateforme=pf.code, id=l.id, org=l.org)
        _urls(pf, c)
    c.reference = c.reference or l.reference
    c.intitule = c.intitule or l.intitule
    c.objet = c.objet or l.objet
    c.procedure = c.procedure or l.procedure
    c.procedure_libelle = c.procedure_libelle or l.procedure_libelle
    c.categorie = c.categorie or l.categorie
    c.organisme = c.organisme or l.organisme
    c.date_publication = c.date_publication or l.publie_le
    c.date_limite = l.date_limite or c.date_limite      # la liste est plus fraîche que le RSS
    c.lieux_execution = c.lieux_execution or l.lieux_execution
    c.nb_lots = l.nb_lots if l.nb_lots else (c.nb_lots if c.nb_lots is not None else 0)
    c.pictos = sorted(set(c.pictos) | set(l.pictos))
    if "liste" not in c.sources:
        c.sources.append("liste")
    c.statut = "en_ligne"
    return c


def _urls(pf: PlateformeMpe, c: Consultation) -> None:
    c.url_fiche, c.url_lots, c.url_rc = pf.url_fiche(c.id, c.org), pf.url_lots(c.id, c.org), pf.url_rc(c.id, c.org)


# ---- collecteur ----------------------------------------------------------------------------
class CollecteurMpe:
    def __init__(self, plateforme: PlateformeMpe, client: ClientMpe | None = None):
        self.pf = plateforme
        self.client = client or ClientMpe(plateforme)

    # -- sources --
    def lire_rss(self) -> tuple[Optional[str], list[Consultation]]:
        url = self.pf.url_rss()
        if not url:
            return None, []
        flux = parser_rss(self.client.get_octets(url))
        cons = [_depuis_rss(self.pf, it) for it in flux.items if it.type_avis in TYPES_AVIS_CONSULTATION]
        log.info("RSS %s : %d items, %d consultations en cours (généré le %s)", url, len(flux.items), len(cons), flux.genere_le)
        return flux.genere_le, cons

    def _paginer(self, url: str, page_html: str, page: PageListe, max_pages: Optional[int]) -> tuple[PageListe, list[LigneListe]]:
        """Passe la liste en taille de page maximale puis lit toutes les pages (postbacks de pagination)."""
        if page.taille_page != self.pf.taille_page_max and (page.nb_resultats or 0) > (page.taille_page or 0):
            page_html = self.client.postback(url, page_html, _RS + "listePageSizeTop",
                                             {_RS + "listePageSizeTop": str(self.pf.taille_page_max), _RS + "numPageTop": "1"})
            page = parser_liste(page_html)
        lignes = list(page.lignes)
        nb_pages = page.nb_pages or 1
        if max_pages:
            nb_pages = min(nb_pages, max_pages)
        for n in range(2, nb_pages + 1):
            page_html = self.client.postback(url, page_html, _RS + "DefaultButtonTop", {_RS + "numPageTop": str(n)})
            p = parser_liste(page_html)
            if p.page_courante not in (None, n):
                log.warning("pagination : page %s obtenue au lieu de %s", p.page_courante, n)
            lignes += p.lignes
        return page, lignes

    def lire_liste(self, max_pages: Optional[int] = None) -> list[LigneListe]:
        """Énumération complète ``&AllCons`` (mode Ain)."""
        url = self.pf.url_liste_all_cons()
        page_html = self.client.get(url)
        page = parser_liste(page_html)
        if page.taille_page != self.pf.taille_page_max:
            page_html = self.client.postback(url, page_html, _RS + "listePageSizeTop",
                                             {_RS + "listePageSizeTop": str(self.pf.taille_page_max), _RS + "numPageTop": "1"})
            page = parser_liste(page_html)
        page, lignes = self._paginer(url, page_html, page, max_pages)
        log.info("liste AllCons : %s résultats annoncés, %d lignes lues", page.nb_resultats, len(lignes))
        return lignes

    def lire_liste_recherche(self, criteres: CriteresRecherche, max_pages: Optional[int] = None) -> list[LigneListe]:
        """Recherche publique temporaire (GET du formulaire + postback ``lancerRecherche``), puis pagination.
        Aucune sauvegarde : ``prado.charge_postback`` refuse tout champ de sauvegarde renseigné."""
        url = self.pf.url_recherche_avancee()
        formulaire = self.client.get(url)
        page_html = self.client.postback(url, formulaire, CIBLE_LANCER_RECHERCHE, criteres.valeurs_formulaire())
        page = parser_liste(page_html)
        if page.nb_resultats is None and not page.lignes:
            log.info("recherche temporaire « %s » : aucun résultat", criteres.texte_mots_cles)
            return []
        page, lignes = self._paginer(url, page_html, page, max_pages)
        log.info("recherche temporaire « %s » : %s résultats annoncés, %d lignes lues", criteres.texte_mots_cles, page.nb_resultats, len(lignes))
        return lignes

    def lire_liste_recherche_nationale(self, criteres: CriteresRecherche, max_pages: Optional[int] = None) -> list[LigneListe]:
        """Recherche publique par mots-clés **sans filtre de département ni de catégorie** (GET
        ``searchAnnCons&keyWord=…``, rejouable par URL — audit PLACE §2.2 : 98 lignes / 5 pages de 20), puis pagination.
        Sert à ne pas manquer les consultations « France entière » (exclues par le filtre départemental du
        serveur) ; la catégorie et la zone sont qualifiées localement."""
        mots = criteres.texte_mots_cles
        if not mots:
            return []
        url = self.pf.url_recherche_avancee() + "&keyWord=" + urllib.parse.quote(mots)
        page_html = self.client.get(url)
        page = parser_liste(page_html)
        if page.nb_resultats is None and not page.lignes:
            log.info("recherche nationale « %s » : aucun résultat", mots)
            return []
        page, lignes = self._paginer(url, page_html, page, max_pages)
        log.info("recherche nationale « %s » : %s résultats annoncés, %d lignes lues", mots, page.nb_resultats, len(lignes))
        return lignes

    def lire_ligne_unitaire(self, id_: int, org: str) -> Optional[LigneListe]:
        """``AllCons&id=<id>&orgAcronyme=<org>`` : la ligne de liste si la consultation est en ligne, sinon None."""
        page = parser_liste(self.client.get(self.pf.url_liste_unitaire(id_, org)))
        for l in page.lignes:
            if l.id == id_:
                return l
        return None

    def completer_lots(self, c: Consultation) -> bool:
        """Lit la popup « Descriptif des lots ». Renvoie True si des lots ont été lus. Sans lot : ``nb_lots = 0``
        explicite (marché unique). Popup vide alors que des lots étaient annoncés → incohérence signalée, la
        source « lots » n'est pas marquée (``detail_lots_connu`` reste faux)."""
        lots = parser_lots(self.client.get(c.url_lots))
        if lots:
            c.lots = lots
            c.nb_lots = len(lots)
            if not c.cpv:
                c.cpv = list(dict.fromkeys(code for l in lots for code in l.cpv))
        elif c.lots or (c.nb_lots or 0) > 0:
            raise ValueError(f"popup lots vide alors que {c.nb_lots or len(c.lots)} lot(s) annoncé(s)")
        else:
            c.nb_lots = 0
        if "lots" not in c.sources:
            c.sources.append("lots")
        return bool(lots)

    def completer_fiche(self, c: Consultation) -> None:
        f = parser_fiche(self.client.get(c.url_fiche))
        c.date_limite = f.date_limite or c.date_limite
        c.reference = f.reference or c.reference
        c.intitule = f.intitule or c.intitule
        c.objet = f.objet or c.objet
        c.organisme = c.organisme or f.organisme
        c.entite_achat = c.entite_achat or f.entite_achat or f.service or f.entite_publique
        c.procedure_libelle = f.procedure_libelle or c.procedure_libelle
        c.categorie = c.categorie or f.categorie
        if f.nb_lots is not None and not c.lots:
            c.nb_lots = f.nb_lots
        c.lieux_execution = c.lieux_execution or f.lieux_execution
        c.cpv = list(dict.fromkeys(c.cpv + f.cpv))
        c.taille_rc, c.taille_dce, c.taille_complement, c.nb_questions = f.taille_rc, f.taille_dce, f.taille_complement, f.nb_questions
        if "fiche" not in c.sources:
            c.sources.append("fiche")

    # -- orchestration --
    def collecter(self, profil=None, options: OptionsCollecte | None = None,
                  cles_a_verifier: Optional[list[str]] = None) -> ResultatCollecte:
        """``cles_a_verifier`` (mode recherche) : clés ``<plateforme>:<id>:<org>`` connues actives par le suivi ;
        celles qui ne sont pas dans les résultats serveur sont vérifiées unitairement avant que le suivi ne
        puisse les déclarer clôturées/disparues."""
        opt = options or OptionsCollecte()
        mode_recherche = opt.mode_liste == "recherche"
        if mode_recherche and opt.utiliser_liste and opt.criteres_recherche is None:
            raise ValueError("mode_liste='recherche' : criteres_recherche requis")
        conserver = opt.conserver or ("retenues" if mode_recherche else "toutes")
        debut = time.monotonic()
        maintenant = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        res = ResultatCollecte(plateforme=self.pf.code, collecte_le=maintenant, consultations=[])
        index: dict[str, Consultation] = {}

        if opt.utiliser_rss and self.pf.flux_rss:
            try:
                res.rss_genere_le, cons_rss = self.lire_rss()
                for c in cons_rss:
                    index[c.cle] = c
                res.stats["rss_consultations"] = len(cons_rss)
            except Exception as exc:  # le RSS est facultatif : la liste reste la source de vérité
                log.exception("RSS indisponible")
                res.erreurs.append(f"rss: {exc}")

        cles_serveur: set[str] = set()
        if opt.utiliser_liste:
            try:
                lignes = (self.lire_liste_recherche(opt.criteres_recherche, opt.max_pages_liste) if mode_recherche
                          else self.lire_liste(opt.max_pages_liste))
            except Exception as exc:
                log.exception("liste indisponible")
                res.erreurs.append(f"liste: {exc}")
                lignes = []
            else:
                res.stats["liste_lignes"] = len(lignes)
            for l in lignes:
                cle = f"{self.pf.code}:{l.id}:{l.org}"
                index[cle] = _fusionner_ligne(self.pf, index.get(cle), l)
                cles_serveur.add(cle)
            if mode_recherche and opt.recherche_nationale:
                try:
                    lignes_nat = self.lire_liste_recherche_nationale(opt.criteres_recherche, opt.max_pages_liste)
                except Exception as exc:
                    log.exception("recherche nationale indisponible")
                    res.erreurs.append(f"liste-nationale: {exc}")
                    lignes_nat = []
                else:
                    res.stats["liste_lignes_nationale"] = len(lignes_nat)
                for l in lignes_nat:
                    cle = f"{self.pf.code}:{l.id}:{l.org}"
                    index[cle] = _fusionner_ligne(self.pf, index.get(cle), l)
                    cles_serveur.add(cle)

        res.consultations = list(index.values())
        res.stats["examinees"] = len(res.consultations)
        res.stats["rss_seulement"] = sum(1 for c in res.consultations if c.statut == "rss_seulement")

        popups_tentees: set[str] = set()

        def _lots(c: Consultation, compteur: str) -> None:
            if c.cle in popups_tentees:      # une seule tentative par consultation et par scan
                return
            popups_tentees.add(c.cle)
            try:
                avec = self.completer_lots(c)
                res.stats[compteur] = res.stats.get(compteur, 0) + 1
                res.stats["popups_avec_lots" if avec else "popups_sans_lot"] = res.stats.get("popups_avec_lots" if avec else "popups_sans_lot", 0) + 1
            except Exception as exc:
                res.erreurs.append(f"lots {c.cle}: {exc}")

        res.stats.setdefault("popups_avec_lots", 0)
        res.stats.setdefault("popups_sans_lot", 0)
        if opt.completer_lots:
            res.stats["popups_lots"] = 0
            for c in res.consultations:
                if not c.lots and (c.nb_lots or 0) > 0:
                    _lots(c, "popups_lots")

        if profil is not None and opt.completer_lots_candidats and getattr(profil, "cherche_dans_lots", False):
            # Option A : toutes les candidates (catégorie + zone compatibles) sont interrogées, sauf celles dont la
            # liste a établi « marché unique » (nb_lots == 0 fiable) ; nb_lots inconnu (RSS sans balise Lot) → popup.
            candidates = [c for c in res.consultations if profil.candidat(c)]
            res.stats["candidates_geo"] = len(candidates)
            res.stats["popups_lots_candidats"] = 0
            for c in candidates:
                if "lots" not in c.sources and (c.nb_lots is None or c.nb_lots > 0):
                    _lots(c, "popups_lots_candidats")
            res.stats["candidates_detail_lots_connu"] = sum(1 for c in candidates if "lots" in c.sources or c.nb_lots == 0)

        if profil is not None:
            for c in res.consultations:
                profil.appliquer(c, recherche_serveur=mode_recherche and c.cle in cles_serveur)
            res.stats["retenues"] = len(res.retenues)

        if profil is not None and opt.enrichir_lots_retenues:
            for c in res.retenues:
                if "lots" not in c.sources and (c.nb_lots or 0) > 0:
                    _lots(c, "popups_lots")
                    profil.appliquer(c, recherche_serveur=mode_recherche and c.cle in cles_serveur)

        if mode_recherche and opt.utiliser_liste and opt.verifier_unitaire:
            self._verifier_unitaire(res, index, profil, cles_serveur, cles_a_verifier or [])

        if conserver == "retenues" and profil is not None:
            garder = {c.cle for c in res.retenues} | set(cles_a_verifier or [])
            res.consultations = [c for c in res.consultations if c.cle in garder]

        if opt.completer_fiche != "aucune":
            cibles = res.consultations if opt.completer_fiche == "toutes" else res.retenues
            n = 0
            for c in cibles:
                try:
                    self.completer_fiche(c); n += 1
                except Exception as exc:
                    res.erreurs.append(f"fiche {c.cle}: {exc}")
            res.stats["fiches"] = n

        for c in res.consultations:
            c.collecte_le = maintenant
            c.calculer_empreintes()
        if profil is not None:
            res.stats.update(self._stats_profil(res))
        res.stats["requetes_http"] = self.client.nb_requetes
        res.stats["consultations"] = len(res.consultations)
        res.stats["duree_s"] = round(time.monotonic() - debut, 1)
        return res

    def _verifier_unitaire(self, res: ResultatCollecte, index: dict[str, Consultation], profil,
                           cles_serveur: set[str], cles_a_verifier: list[str]) -> None:
        """Retenues hors résultats serveur + clés actives connues : 1 GET ``AllCons&id=`` chacune."""
        a_verifier: list[str] = []
        for c in res.consultations:
            if c.profil.get("correspond") and c.cle not in cles_serveur:
                a_verifier.append(c.cle)
        for cle in cles_a_verifier:
            if cle not in cles_serveur and cle not in a_verifier:
                a_verifier.append(cle)
        n_ok = 0
        for cle in a_verifier:
            try:
                _, id_, org = cle.split(":", 2)
                ligne = self.lire_ligne_unitaire(int(id_), org)
            except Exception as exc:
                res.erreurs.append(f"liste-unitaire {cle}: {exc}")
                continue
            if ligne is None:
                log.info("vérification unitaire %s : plus en ligne", cle)
                continue
            n_ok += 1
            c = _fusionner_ligne(self.pf, index.get(cle), ligne)
            if cle not in index:
                index[cle] = c
                res.consultations.append(c)
                if profil is not None:
                    profil.appliquer(c)
        res.stats["verifications_unitaires"] = len(a_verifier)
        res.stats["verifications_unitaires_en_ligne"] = n_ok

    @staticmethod
    def _stats_profil(res: ResultatCollecte) -> dict:
        ret = res.retenues
        crit = lambda c, k: k in c.profil.get("criteres", [])
        return {
            "retenues_mots_cles": sum(1 for c in ret if crit(c, "mots_cles")),
            "retenues_cpv": sum(1 for c in ret if crit(c, "cpv")),
            "retenues_mots_cles_et_cpv": sum(1 for c in ret if crit(c, "mots_cles") and crit(c, "cpv")),
            "retenues_mots_cles_seulement": sum(1 for c in ret if crit(c, "mots_cles") and not crit(c, "cpv")),
            "retenues_cpv_seulement": sum(1 for c in ret if crit(c, "cpv") and not crit(c, "mots_cles")),
            "retenues_a_confirmer": sum(1 for c in ret if crit(c, "a_confirmer")),
            "retenues_serveur_seulement": sum(1 for c in ret if crit(c, "recherche_serveur") and not crit(c, "mots_cles") and not crit(c, "cpv")
                                              and not crit(c, "a_confirmer")),
            "retenues_zone_certaine": sum(1 for c in ret if c.profil.get("zone") == "certaine"),
            "retenues_zone_possible": sum(1 for c in ret if c.profil.get("zone") == "possible"),
            "retenues_zone_inconnue": sum(1 for c in ret if c.profil.get("zone") == "inconnue"),
            "retenues_en_ligne": sum(1 for c in ret if c.statut == "en_ligne"),
            "retenues_fuzzy_implique": sum(1 for c in ret if c.profil.get("mots_fuzzy")),
            "retenues_fuzzy_seulement": sum(1 for c in ret if c.profil.get("mots_fuzzy") and not crit(c, "cpv")
                                            and all("≈" in m for m in c.profil.get("mots_trouves", []))),
        }
