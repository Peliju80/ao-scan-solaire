"""Filtre métier interne — mots-clés **et/ou** codes CPV, catégorie, zone géographique.

Les critères sont ceux de l'application (``profils/metiers/*.json``), indépendants des recherches
sauvegardées présentes sur les plateformes (Ain 952, PLACE 754423), qui ne servent que de référence.

Mots-clés — reproduit le comportement observé du moteur MPE (audits Ain et PLACE du 18/09/2026) :
- logique **OU** entre les mots (``logique = "ET"`` possible) ;
- recherche « floue » approximée : sans accents ni casse, singulier/pluriel (« s » final facultatif), mot
  entier (``carrelage`` trouve « Carrelage-Faïences », ``faiences`` trouve « FAÏENCE », ``sol`` ne trouve pas
  « isolation ») ;
- champs : ``intitule``, ``objet``, ``lots`` (= intitulés de lots) et ``lots.description`` (descriptions de
  lots, connues après lecture de la popup « Descriptif des lots »).

CPV — préfixes en **arborescence** comme le moteur MPE (``45430000`` → ``4543*``), comparés aux CPV des lots
(principal et secondaires) et/ou de la consultation selon ``cpv_cible``.

Combinaison mots-clés / CPV : ``"OU"`` (découverte large : l'un des deux suffit) ou ``"ET"``.
Une consultation retenue par la recherche serveur d'une plateforme (``recherche_serveur=True``) est
conservée même sans correspondance locale ; le critère est alors tracé (``criteres = ["recherche_serveur"]``).

Zone — codes de lieux d'exécution de la consultation comparés aux ``departements`` du profil :
``certaine`` (au moins un département de la zone), ``possible`` (« FR » = France entière, sans département
précis : conservée et signalée, jamais rejetée en silence), ``inconnue`` (aucun lieu renseigné : conservée et
signalée), ``hors_zone`` (uniquement des lieux hors zone : rejetée), ``non_filtree`` (profil sans zone).

Exclusions (21/09/2026) — ``exclusions`` du profil (ex. « accord-cadre ») : termes comparés, **jetons consécutifs**
après normalisation (casse, accents, tirets/espaces, « s » final facultatif), à l'``intitule`` et à l'``objet`` de la
consultation. Un terme trouvé → ``correspond = False`` quoi qu'il arrive (même retenue par la recherche serveur),
``raisons_rejet`` = « exclusion : accord-cadre », ``exclusions`` = termes trouvés. Règle déterministe, appliquée ici
pour toutes les plateformes avant tout enregistrement ; le suivi ne déclasse jamais un AO déjà retenu en base pour ce
seul motif (:mod:`ao_collecte.suivi.suivi`).

Qualification métier par lot (profil v3, 21/09/2026) — activée par la présence de ``mots_forts`` dans le profil ;
sans ce champ, le comportement v1/v2 ci-dessus reste inchangé. Trois familles de termes :
- **forts** (``mots_forts`` : carrelage, faïences, chapes, sols durs…) et **CPV forts** (``cpv_forts``) : un lot qui en
  contient est « répondable » ;
- **conditionnels** (les ``mots_cles`` qui ne sont pas forts, ex. « sols », donc aussi « sols souples », « revêtement de
  sol ») et **CPV génériques** (les ``cpv`` qui ne sont pas forts, ex. 45430000 → 4543*) : un lot qui n'a que cela est
  « conditionnel » — il ne suffit jamais seul, mais reste listé si un autre lot est répondable ;
- **hors scope bloquants** (``hors_scope`` : plâtrerie, peinture, papier peint, cloisons, plafonds…) : trouvés dans
  l'intitulé d'un lot (ou dans sa description quand le signal métier ne vient que de la description), ils rendent ce
  lot « non répondable » même s'il contient un terme fort — le lot est indivisible.
Décision : chaque lot est évalué **séparément** (jamais de mélange des termes de plusieurs lots) ; l'AO est retenu s'il
existe **au moins un lot répondable**. Lots connus mais aucun signal dans aucun lot, lots incomplets (``nb_lots`` >
lots lus) ou lots inconnus → **fallback consultation** : termes forts / CPV forts dans l'intitulé, l'objet et les CPV
de la consultation ; les termes bloquants ne s'y appliquent qu'à un marché unique explicite (``nb_lots == 0``, la
consultation est alors le lot). Un rejet métier établi sur une analyse complète (lots complets ou marché unique) prime
sur ``recherche_serveur`` ; une analyse incomplète (lots non lus) conserve un candidat serveur comme avant. Le résultat
porte ``regle = "lots-v3"``, ``qualification`` (« lots » | « consultation » | « aucune »), ``lots_evalues`` (statut par
lot), ``decision`` (phrase explicative) et ``rejet_metier`` (raison codée : ``lot_non_repondable`` |
``signal_conditionnel_seul``). Le suivi ne déclasse jamais un AO déjà retenu en base pour ce seul motif.

Aucun délai, aucune date : la date limite est collectée et normalisée, le délai minimum éventuel sera un
paramètre ponctuel donné au moment d'une recherche.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .mpe.html_utils import normaliser_pour_recherche
from .mpe.modele import Consultation

CHAMPS_LOTS = ("lots", "lots.intitule", "lots.description")


# ---- correspondance de mots : exacte ou tolérante aux petites fautes ------------------------------------
_SEPARATEURS = re.compile(r"[^a-z0-9]+")


def jetons(texte: str) -> list[str]:
    """Jetons normalisés d'un texte : minuscules, sans accents, ponctuation/tirets = séparateurs."""
    texte = (texte or "").replace("œ", "oe").replace("Œ", "OE").replace("æ", "ae").replace("Æ", "AE")
    return [t for t in _SEPARATEURS.split(normaliser_pour_recherche(texte)) if t]


def racine(jeton: str) -> str:
    """Singulier/pluriel : un « s » final facultatif (« sols » → « sol », « faiences » → « faience »)."""
    return jeton[:-1] if len(jeton) > 2 and jeton.endswith("s") else jeton


def distance_dl(a: str, b: str, maxi: int = 1) -> int:
    """Distance de Damerau-Levenshtein (alignement optimal : insertion, suppression, substitution,
    transposition de deux lettres adjacentes). Renvoie ``maxi + 1`` dès que le seuil est dépassé."""
    if abs(len(a) - len(b)) > maxi:
        return maxi + 1
    prev2, prev = None, list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cout = 0 if ca == cb else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cout)
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        if min(cur) > maxi:
            return maxi + 1
        prev2, prev = prev, cur
    return prev[len(b)]


def correspondance(racine_mot: str, jeton: str, tolerance: bool) -> str | None:
    """« exact », « fuzzy » ou None. Seuil dépendant de la longueur du mot du profil (racine) :
    ≥ 7 lettres → 1 faute ; 5-6 lettres → 1 faute et même première lettre ; ≤ 4 lettres → exact seulement
    (« sol » ne doit pas trouver « vol », « col », « sel »)."""
    r = racine(jeton)
    if r == racine_mot:
        return "exact"
    if not tolerance:
        return None
    n = len(racine_mot)
    if n <= 4 or abs(len(r) - n) > 1:
        return None
    if n <= 6 and r[0] != racine_mot[0]:
        return None
    return "fuzzy" if distance_dl(r, racine_mot) <= 1 else None


def prefixe_cpv(code: str) -> str:
    """Préfixe « arborescence » d'un code CPV : ``45430000`` → ``4543``, ``45262321`` → ``45262321``."""
    code = re.sub(r"\D", "", code)[:8]
    return code.rstrip("0") or code


@dataclass
class ProfilMetier:
    code: str
    libelle: str
    mots_cles: list[str]
    categorie: str | None = "Travaux"
    departements: list[str] = field(default_factory=list)
    logique: str = "OU"
    champs: tuple[str, ...] = ("intitule", "objet", "lots")
    cpv: list[str] = field(default_factory=list)              # codes CPV du profil (préfixes arborescence)
    cpv_cible: tuple[str, ...] = ("lots", "consultation")     # où comparer les CPV
    combinaison: str = "OU"                                   # entre mots-clés et CPV : "OU" | "ET"
    zone_nationale: str = "possible"                          # code "FR" : "possible" (conservée, signalée) | "hors_zone"
    tolerance_fautes: bool = False                            # correspondance tolérante (Damerau-Levenshtein, seuil par longueur)
    exclusions: list[str] = field(default_factory=list)       # termes d'exclusion métier (intitulé / objet) : jamais retenu
    mots_forts: list[str] = field(default_factory=list)       # v3 : termes forts (un lot qui en contient est répondable) — vide = règle v1/v2
    hors_scope: list[str] = field(default_factory=list)       # v3 : métiers hors scope bloquants dans le même lot
    cpv_forts: list[str] = field(default_factory=list)        # v3 : sous-ensemble de ``cpv`` réellement métier ; les autres sont génériques
    sols_hors_cible: list[str] = field(default_factory=list)  # v3 : qualificatifs d'un sol clairement hors cible (souple, mince, PVC, résine…)
    motifs_a_confirmer: list[str] = field(default_factory=list)   # v3 : intitulés génériques (« revêtement de sol ») → retenu « à confirmer »
    forts_a_nuancer: list[str] = field(default_factory=list)  # v3 : termes forts ambigus avec un qualificatif hors cible (« sols durs » + coulés)
    aws_cpv_serveur: list[str] | None = None                  # 22/09/2026 : codes ``must_CPV`` de la recherche B AWS Solutions — None (champ absent) =
                                                              # liste historique de la plateforme (``PlateformeAws.cpv_serveur``), [] = pas de recherche
                                                              # CPV serveur, liste = exactement ces codes. Critères serveur AWS seulement : aucun rôle
                                                              # dans la qualification (mots-clés, CPV métier, lots, exclusions inchangés)
    version: int = 1

    @classmethod
    def charger(cls, chemin: str | Path) -> "ProfilMetier":
        d = json.loads(Path(chemin).read_text(encoding="utf-8"))
        return cls(code=d["code"], libelle=d.get("libelle", d["code"]), mots_cles=list(d["mots_cles"]),
                   categorie=d.get("categorie"), departements=list(d.get("departements", [])),
                   logique=d.get("logique", "OU"), champs=tuple(d.get("champs", ("intitule", "objet", "lots"))),
                   cpv=list(d.get("cpv", [])), cpv_cible=tuple(d.get("cpv_cible", ("lots", "consultation"))),
                   combinaison=d.get("combinaison", "OU"), zone_nationale=d.get("zone_nationale", "possible"),
                   tolerance_fautes=bool(d.get("tolerance_fautes", False)), exclusions=list(d.get("exclusions", [])),
                   mots_forts=list(d.get("mots_forts", [])), hors_scope=list(d.get("hors_scope", [])),
                   cpv_forts=list(d.get("cpv_forts", [])), sols_hors_cible=list(d.get("sols_hors_cible", [])),
                   motifs_a_confirmer=list(d.get("motifs_a_confirmer", [])), forts_a_nuancer=list(d.get("forts_a_nuancer", [])),
                   aws_cpv_serveur=list(d["aws_cpv_serveur"]) if d.get("aws_cpv_serveur") is not None else None,
                   version=int(d.get("version", 1)))

    # ---- propriétés utiles aux connecteurs ---------------------------------------------------------
    @property
    def cherche_dans_lots(self) -> bool:
        return any(ch in CHAMPS_LOTS for ch in self.champs)

    @property
    def cherche_descriptions_lots(self) -> bool:
        return "lots.description" in self.champs

    @property
    def utilise_cpv_lots(self) -> bool:
        return bool(self.cpv) and "lots" in self.cpv_cible

    @property
    def necessite_detail_lots(self) -> bool:
        """Vrai si le filtre a besoin de la popup lots (descriptions ou CPV par lot) pour être complet."""
        return self.cherche_descriptions_lots or self.utilise_cpv_lots

    # ---- éléments du filtre -------------------------------------------------------------------------
    def _racines(self) -> list[tuple[str, str]]:
        """(mot du profil, racine normalisée) — ex. (« faïences », « faience »)."""
        return [(mot, racine(normaliser_pour_recherche(mot))) for mot in self.mots_cles]

    def chercher_mots(self, texte: str) -> dict[str, tuple[str, str]]:
        """Mots du profil présents dans ``texte`` → {mot: (« exact »|« fuzzy », jeton trouvé)}. Une correspondance
        exacte l'emporte toujours sur une correspondance tolérante."""
        trouves: dict[str, tuple[str, str]] = {}
        jets = jetons(texte)
        for mot, rac in self._racines():
            for j in jets:
                res = correspondance(rac, j, self.tolerance_fautes)
                if res == "exact":
                    trouves[mot] = ("exact", j)
                    break
                if res == "fuzzy" and mot not in trouves:
                    trouves[mot] = ("fuzzy", j)
        return trouves

    def _prefixes(self) -> list[tuple[str, str]]:
        return [(code, prefixe_cpv(code)) for code in self.cpv]

    def chercher_exclusions(self, *textes: str | None) -> list[str]:
        """Termes d'exclusion du profil présents dans l'un des textes : un terme = suite de jetons normalisés (racines) qui doit
        apparaître **consécutivement** — « accord-cadre » trouve « ACCORDS-CADRES », « Accord cadre », « accords-cadre »,
        jamais « accord » seul ni « cadre » seul. Exact (aucune tolérance aux fautes)."""
        trouves: list[str] = []
        for terme in self.exclusions:
            motif = [racine(j) for j in jetons(terme)]
            if not motif:
                continue
            for texte in textes:
                jets = [racine(j) for j in jetons(texte or "")]
                if any(jets[i:i + len(motif)] == motif for i in range(len(jets) - len(motif) + 1)):
                    trouves.append(terme)
                    break
        return trouves

    # ---- règle v3 : termes forts / conditionnels / hors scope ----------------------------------------
    @property
    def regle_lots(self) -> bool:
        """Vrai si le profil active la qualification métier par lot (v3 : ``mots_forts`` renseigné)."""
        return bool(self.mots_forts)

    def _motifs(self, termes: list[str]) -> list[tuple[str, list[str]]]:
        """(terme du profil, suite de racines normalisées) — « papier peint » → ["papier", "peint"]."""
        out = []
        for terme in termes:
            motif = [racine(j) for j in jetons(terme)]
            if motif:
                out.append((terme, motif))
        return out

    def chercher_termes(self, termes: list[str], texte: str | None, tolerance: bool = False) -> list[str]:
        """Termes (mono ou multi-mots) présents dans ``texte``, dans l'ordre du profil. Multi-mots : jetons **consécutifs**,
        exacts. Mono-mot : exact, ou tolérant (mêmes seuils que ``correspondance``) si ``tolerance``."""
        jets = jetons(texte or "")
        rac = [racine(j) for j in jets]
        trouves: list[str] = []
        for terme, motif in self._motifs(termes):
            if len(motif) == 1:
                ok = any(correspondance(motif[0], j, tolerance) for j in jets)
            else:
                ok = any(rac[i:i + len(motif)] == motif for i in range(len(rac) - len(motif) + 1))
            if ok:
                trouves.append(terme)
        return trouves

    def mots_conditionnels(self) -> list[str]:
        """Mots-clés de découverte qui ne sont pas forts (ex. « sols ») : signal conditionnel, jamais suffisant seul."""
        forts = {racine(normaliser_pour_recherche(m)) for m in self.mots_forts}
        return [m for m in self.mots_cles if racine(normaliser_pour_recherche(m)) not in forts]

    def _prefixes_forts(self) -> list[tuple[str, str]]:
        return [(code, prefixe_cpv(code)) for code in self.cpv_forts]

    def _cpv_classes(self, codes: list[str]) -> tuple[list[str], list[str]]:
        """(CPV forts, CPV génériques) parmi ``codes`` : fort = préfixe de ``cpv_forts`` ; générique = préfixe de ``cpv`` seulement."""
        forts = [c for c in codes if any(c.startswith(px) for _, px in self._prefixes_forts())]
        generiques = [c for c in codes if c not in forts and any(c.startswith(px) for _, px in self._prefixes())]
        return forts, generiques

    def _sol_generique(self, intitule: str) -> bool:
        """Intitulé de lot « revêtement(s) de(s) sol(s) » / « sols et murs » (``motifs_a_confirmer``) ou réduit au seul mot « sol(s) » :
        le type de revêtement n'est pas précisé — le lot peut être du carrelage (retenu « à confirmer »)."""
        if not self.motifs_a_confirmer:
            return False
        rac = [racine(j) for j in jetons(intitule)]
        if rac == ["sol"]:
            return True
        return bool(self.chercher_termes(self.motifs_a_confirmer, intitule))

    def _statut_lot(self, forts: list[str], cpv_forts: list[str], cond: list[str], cpv_gen: list[str], bloquants: list[str],
                    hors_cible: list[str], generique: bool) -> str:
        """Statut d'un lot (ou d'un marché unique) évalué seul — voir ``evaluer_lot``."""
        nuances = {racine(normaliser_pour_recherche(t)) for t in self.forts_a_nuancer}
        coeur = [t for t in forts if racine(normaliser_pour_recherche(t)) not in nuances]
        nuance = [t for t in forts if racine(normaliser_pour_recherche(t)) in nuances]
        if (forts or cpv_forts or cond or cpv_gen) and bloquants:
            return "non_repondable"                 # notre prestation et un métier hors scope dans le MÊME lot : indivisible
        if coeur or cpv_forts:
            return "repondable"                     # carrelage / faïence / chape (ou CPV fort) nommé : confirmé
        if nuance:
            return "a_confirmer" if hors_cible else "repondable"   # « sols durs » seul : confirmé ; « sols durs et coulés » : ambigu
        if generique and not hors_cible:
            return "a_confirmer"                    # « Revêtements de sols » sans qualificatif : le DCE dira si c'est du carrelage
        if cond or cpv_gen:
            return "conditionnel"                   # sol hors cible (souple, PVC…), « sols » quelconque, CPV générique : jamais suffisant seul
        return "sans_signal"

    def evaluer_lot(self, lot) -> dict:
        """Statut métier d'un lot, évalué **seul** (les autres lots n'ont aucune influence) :
        « repondable » = terme fort (carrelage / faïence / chape, ou « sols durs » sans qualificatif hors cible) ou CPV fort, sans bloquant ;
        « a_confirmer » = intitulé générique « revêtement(s) de sol(s) » sans qualificatif, ou « sols durs » + qualificatif ambigu (coulés…) ;
        « conditionnel » = sol clairement hors cible (souple, mince, PVC, résine, sportif, jeux…), « sols » quelconque ou CPV générique
        seulement ; « non_repondable » = signal métier + métier hors scope (plâtrerie, peinture, papier peint, cloisons, plafonds) dans le
        même lot ; « sans_signal ». Bloquants et qualificatifs hors cible : intitulé, plus description seulement quand le signal fort ne vient
        pas de l'intitulé (une description peut citer des prestations accessoires) ; motif générique : intitulé seulement."""
        intitule = lot.intitule or ""
        desc = lot.description if (self.cherche_descriptions_lots and lot.description) else None
        forts_int = self.chercher_termes(self.mots_forts, intitule, self.tolerance_fautes)
        forts_desc = self.chercher_termes(self.mots_forts, desc, self.tolerance_fautes) if desc else []
        cond = self.chercher_termes(self.mots_conditionnels(), intitule, self.tolerance_fautes)
        if desc:
            cond += [t for t in self.chercher_termes(self.mots_conditionnels(), desc, self.tolerance_fautes) if t not in cond]
        cpv_forts, cpv_gen = self._cpv_classes(list(lot.cpv)) if "lots" in self.cpv_cible else ([], [])
        bloquants = self.chercher_termes(self.hors_scope, intitule)
        hors_cible = self.chercher_termes(self.sols_hors_cible, intitule)
        if desc and not forts_int and not cpv_forts:
            bloquants += [t for t in self.chercher_termes(self.hors_scope, desc) if t not in bloquants]
            hors_cible += [t for t in self.chercher_termes(self.sols_hors_cible, desc) if t not in hors_cible]
        forts = forts_int + [t for t in forts_desc if t not in forts_int]
        generique = self._sol_generique(intitule)
        statut = self._statut_lot(forts, cpv_forts, cond, cpv_gen, bloquants, hors_cible, generique)
        return {"numero": lot.numero, "intitule": lot.intitule, "statut": statut, "forts": forts, "conditionnels": cond,
                "bloquants": bloquants, "cpv_forts": cpv_forts, "cpv_generiques": cpv_gen, "hors_cible": hors_cible, "generique": generique}

    @staticmethod
    def _lib_lot(ev: dict) -> str:
        return f"lot {ev['numero']} — {ev['intitule']}" if ev.get("numero") is not None else f"lot « {ev['intitule']} »"

    @staticmethod
    def _pourquoi_a_confirmer(ev: dict) -> str:
        return "technique ambiguë : " + " + ".join(ev["forts"] + ev["hors_cible"]) if ev["forts"] else "type de revêtement non précisé"

    @staticmethod
    def _melange(ev: dict) -> str:
        """« carrelage mélangé à plâtrerie + peinture dans le même lot »."""
        notre = ", ".join(ev["forts"] + ev["cpv_forts"] + ev["conditionnels"] + ev["cpv_generiques"]) or "signal métier"
        return f"{notre} mélangé à {' + '.join(ev['bloquants'])} dans le même lot"

    def qualifier_metier(self, c: Consultation) -> dict:
        """Règle v3 (voir docstring du module). ``retenu`` ⇔ au moins un lot indépendant répondable (niveau confirmé) ou à confirmer
        (niveau À confirmer) ; les métiers hors scope d'un lot n'influencent jamais un autre lot. Renvoie ``qualification``
        (lots | consultation | aucune), ``retenu``, ``niveau_metier`` (confirme | a_confirmer | None), ``criteres`` locaux
        (mots_cles / cpv / a_confirmer), ``analyse_complete``, ``rejet_metier`` (None | lot_non_repondable | sol_hors_cible_seul |
        cpv_generique_seul | signal_conditionnel_seul), ``lots_evalues``, ``lots_repondables``, ``lots_a_confirmer``, ``lots_conditionnels``,
        ``lots_non_repondables``, ``decision``, ``raisons``, ``mots_forts_trouves``, ``hors_scope_trouves``, ``conditionnels_trouves``."""
        evals = [self.evaluer_lot(l) for l in c.lots]
        rep = sorted((e for e in evals if e["statut"] == "repondable"), key=lambda e: not e["forts"])   # lot nommant le métier d'abord (avant CPV seul)
        aconf = [e for e in evals if e["statut"] == "a_confirmer"]
        cond = [e for e in evals if e["statut"] == "conditionnel"]
        nonrep = sorted((e for e in evals if e["statut"] == "non_repondable"), key=lambda e: not (e["forts"] or e["cpv_forts"]))   # forts d'abord
        lots_incomplets = bool(c.lots) and c.nb_lots is not None and len(c.lots) < c.nb_lots
        marche_unique = c.nb_lots == 0
        res = {"qualification": "aucune", "retenu": False, "niveau_metier": None, "criteres": [], "analyse_complete": False, "rejet_metier": None,
               "lots_evalues": evals, "lots_repondables": [e["intitule"] for e in rep], "lots_a_confirmer": [e["intitule"] for e in aconf],
               "lots_conditionnels": [e["intitule"] for e in cond], "lots_non_repondables": [e["intitule"] for e in nonrep],
               "lots_incomplets": lots_incomplets, "decision": "", "raisons": [],
               "mots_forts_trouves": [], "hors_scope_trouves": [], "conditionnels_trouves": []}

        def _uniq(seq):
            return list(dict.fromkeys(seq))

        def _traces(lots_: list[dict]) -> None:
            res["mots_forts_trouves"] = _uniq(t for e in lots_ for t in e["forts"])
            res["conditionnels_trouves"] = _uniq(t for e in lots_ for t in e["conditionnels"])
            res["hors_scope_trouves"] = _uniq(t for e in nonrep for t in e["bloquants"])

        if rep:
            # au moins un lot indépendant répondable : l'AO est retenu, confirmé — les autres lots n'ont aucun effet
            res.update(qualification="lots", retenu=True, niveau_metier="confirme", analyse_complete=not lots_incomplets)
            if any(e["forts"] for e in rep):
                res["criteres"].append("mots_cles")
            if any(e["cpv_forts"] for e in rep):
                res["criteres"].append("cpv")
            _traces(rep + aconf + cond)
            premier = rep[0]
            quoi = ", ".join(premier["forts"] or premier["cpv_forts"])
            res["decision"] = f"Retenu : {self._lib_lot(premier)} ({quoi})" + (f" ; {len(rep) - 1} autre(s) lot(s) répondable(s)" if len(rep) > 1 else "")
            return res
        if aconf:
            # aucun lot confirmé, mais un lot dont le type de revêtement n'est pas précisé : retenu, à confirmer (DCE)
            res.update(qualification="lots", retenu=True, niveau_metier="a_confirmer", analyse_complete=not lots_incomplets, criteres=["a_confirmer"])
            _traces(aconf + cond)
            premier = aconf[0]
            res["decision"] = f"À confirmer : {self._lib_lot(premier)} ({self._pourquoi_a_confirmer(premier)})"
            return res

        signal_lots = bool(cond or nonrep)

        def _conclusion_lots() -> None:
            """Lots informatifs mais aucun répondable ni à confirmer : rejet métier établi sur les lots (raisons + décision)."""
            res.update(qualification="lots", analyse_complete=not lots_incomplets)
            _traces(cond + nonrep)
            suffixe = " (lots incomplets)" if lots_incomplets else ""
            for e in nonrep:
                res["raisons"].append(f"lot non répondable : {self._lib_lot(e)} — {self._melange(e)}")
            avec_fort = [e for e in nonrep if e["forts"] or e["cpv_forts"]]
            if avec_fort:
                res["rejet_metier"] = "lot_non_repondable"
                e = avec_fort[0]
                res["decision"] = f"Non retenu : lot non répondable — {self._lib_lot(e)} ({self._melange(e)}){suffixe}"
                return
            hors_cible = [e for e in cond if e["hors_cible"]]
            if cond and all(e["hors_cible"] for e in cond) and not any(e["conditionnels"] for e in nonrep):
                res["rejet_metier"] = "sol_hors_cible_seul"
                quals = _uniq(t for e in hors_cible for t in e["hors_cible"])
                res["raisons"].append(f"seul signal métier = sol hors cible ({', '.join(quals)})")
                res["decision"] = f"Non retenu{suffixe} : seul signal métier = sol hors cible ({', '.join(quals)}) — " + " ; ".join(self._lib_lot(e) for e in cond)
            elif not any(e["conditionnels"] for e in cond + nonrep):
                res["rejet_metier"] = "cpv_generique_seul"
                codes = _uniq(t for e in cond + nonrep for t in e["cpv_generiques"])
                res["raisons"].append(f"seul signal métier = CPV générique {', '.join(codes)}")
                res["decision"] = f"Non retenu{suffixe} : seul signal métier = CPV générique {', '.join(codes)} — " + " ; ".join(self._lib_lot(e) for e in cond + nonrep)
            else:
                res["rejet_metier"] = "signal_conditionnel_seul"
                seul = ", ".join(_uniq(t for e in cond + nonrep for t in e["conditionnels"] + e["cpv_generiques"]))
                res["raisons"].append(f"seul signal métier = {seul}")
                lots = [self._lib_lot(e) for e in cond] + [f"{self._lib_lot(e)}, non répondable" for e in nonrep]
                res["decision"] = f"Non retenu{suffixe} : seul signal métier = {seul} ({' ; '.join(lots)})"

        if c.lots and signal_lots and not lots_incomplets:
            _conclusion_lots()
            return res

        # fallback consultation : lots inconnus, incomplets, ou sans aucun signal — l'intitulé principal + l'objet + les CPV de la consultation.
        # Bloquants et qualificatifs hors cible : INTITULÉ seulement, et seulement pour un marché unique explicite (nb_lots == 0, la consultation
        # est le lot) — jamais dans l'objet (un descriptif peut citer des prestations accessoires : plomberie d'une salle d'eau carrelée).
        intitule = c.intitule or ""
        textes = [intitule, c.objet or ""]
        forts = _uniq(t for tx in textes for t in self.chercher_termes(self.mots_forts, tx, self.tolerance_fautes))
        condi = _uniq(t for tx in textes for t in self.chercher_termes(self.mots_conditionnels(), tx, self.tolerance_fautes))
        cpv_forts, cpv_gen = self._cpv_classes(list(c.cpv)) if "consultation" in self.cpv_cible else ([], [])
        bloquants = self.chercher_termes(self.hors_scope, intitule) if marche_unique else []
        hors_cible = self.chercher_termes(self.sols_hors_cible, intitule) if marche_unique else []
        generique = self._sol_generique(intitule)
        motif = "marché unique" if marche_unique else ("lots non lus" if not c.lots else ("lots incomplets" if lots_incomplets else "aucun signal dans les lots"))
        statut = self._statut_lot(forts, cpv_forts, condi, cpv_gen, bloquants, hors_cible, generique)
        ev = {"numero": None, "intitule": intitule, "forts": forts, "conditionnels": condi, "bloquants": bloquants, "cpv_forts": cpv_forts,
              "cpv_generiques": cpv_gen, "hors_cible": hors_cible}
        if statut in ("repondable", "a_confirmer"):
            res.update(qualification="consultation", retenu=True, analyse_complete=marche_unique, mots_forts_trouves=forts,
                       conditionnels_trouves=condi, hors_scope_trouves=bloquants)
            if statut == "repondable":
                res["niveau_metier"] = "confirme"
                if forts:
                    res["criteres"].append("mots_cles")
                if cpv_forts:
                    res["criteres"].append("cpv")
                res["decision"] = f"Retenu (consultation, {motif}) : {', '.join(forts + cpv_forts)} dans l'intitulé / l'objet / les CPV"
            else:
                res.update(niveau_metier="a_confirmer", criteres=["a_confirmer"])
                res["decision"] = f"À confirmer (consultation, {motif}) : {intitule or '—'} ({self._pourquoi_a_confirmer(ev)})"
            return res
        if signal_lots:
            # lots incomplets, informatifs, aucun répondable, et rien de fort côté consultation → conclusion des lots (analyse incomplète)
            _conclusion_lots()
            return res
        res.update(qualification="consultation", analyse_complete=marche_unique, mots_forts_trouves=forts,
                   conditionnels_trouves=condi, hors_scope_trouves=bloquants)
        if statut == "non_repondable":
            res["rejet_metier"] = "lot_non_repondable"
            res["raisons"].append(f"marché unique non répondable — {self._melange(ev)}")
            res["decision"] = f"Non retenu : marché unique non répondable ({self._melange(ev)})"
        elif statut == "conditionnel":
            if hors_cible:
                res["rejet_metier"] = "sol_hors_cible_seul"
                res["raisons"].append(f"seul signal métier = sol hors cible ({', '.join(hors_cible)})")
                res["decision"] = f"Non retenu ({motif}) : seul signal métier = sol hors cible ({', '.join(hors_cible)})"
            elif not condi:
                res["rejet_metier"] = "cpv_generique_seul"
                res["raisons"].append(f"seul signal métier = CPV générique {', '.join(cpv_gen)}")
                res["decision"] = f"Non retenu ({motif}) : seul signal métier = CPV générique {', '.join(cpv_gen)}"
            else:
                res["rejet_metier"] = "signal_conditionnel_seul"
                seul = ", ".join(condi + cpv_gen)
                res["raisons"].append(f"seul signal métier = {seul}")
                res["decision"] = f"Non retenu ({motif}) : seul signal métier = {seul}"
        else:
            res["decision"] = f"Aucun signal métier ({motif})"
        return res

    def zone(self, lieux: list[str]) -> str:
        if not self.departements:
            return "non_filtree"
        if not lieux:
            return "inconnue"
        if any(d in self.departements for d in lieux):
            return "certaine"
        if "FR" in lieux and self.zone_nationale == "possible":
            return "possible"
        return "hors_zone"

    def candidat(self, c: Consultation) -> bool:
        """Catégorie et zone compatibles (avant tout examen des mots-clés/CPV) — sert à décider si la popup
        lots vaut une requête."""
        ok_cat = (self.categorie is None) or (c.categorie or "").lower() == self.categorie.lower()
        return ok_cat and self.zone(c.lieux_execution) != "hors_zone"

    # ---- application ------------------------------------------------------------------------------
    def appliquer(self, c: Consultation, recherche_serveur: bool = False) -> dict:
        """Renseigne ``c.profil`` et renvoie le détail : correspondance, critères déclencheurs, mots trouvés,
        CPV trouvés (avec leur source), lots concernés, qualification de la zone, raisons de rejet."""
        racines = self._racines()
        prefixes = self._prefixes()
        lots_mots: list[str] = []
        cpv_trouves: list[dict] = []
        lots_cpv: list[str] = []
        raisons: list[str] = []

        # 1. mots-clés — par mot du profil : (« exact »|« fuzzy », jeton) ; l'exact l'emporte sur le fuzzy
        trouves: dict[str, tuple[str, str]] = {}

        def _fusion(res: dict[str, tuple[str, str]]) -> None:
            for mot, (mode, j) in res.items():
                if mot not in trouves or (trouves[mot][0] == "fuzzy" and mode == "exact"):
                    trouves[mot] = (mode, j)

        champs_source: dict[str, list[str]] = {}      # mot du profil → champs où il a été trouvé (« intitule », « objet », « lot 10 »)

        def _source(res: dict, zone: str) -> None:
            for mot in res:
                champs_source.setdefault(mot, [])
                if zone not in champs_source[mot]:
                    champs_source[mot].append(zone)

        for z, texte in (("intitule", c.intitule), ("objet", c.objet)):
            if z in self.champs and texte:
                res_z = self.chercher_mots(texte)
                _fusion(res_z)
                _source(res_z, z)
        if self.cherche_dans_lots:
            for lot in c.lots:
                textes = []
                if "lots" in self.champs or "lots.intitule" in self.champs:
                    textes.append(lot.intitule or "")
                if self.cherche_descriptions_lots and lot.description:
                    textes.append(lot.description)
                res_lot: dict[str, tuple[str, str]] = {}
                for t in textes:
                    for mot, v in self.chercher_mots(t).items():
                        if mot not in res_lot or (res_lot[mot][0] == "fuzzy" and v[0] == "exact"):
                            res_lot[mot] = v
                if res_lot:
                    _fusion(res_lot)
                    _source(res_lot, f"lot {lot.numero}" if lot.numero is not None else "lot")
                    if lot.intitule not in lots_mots:
                        lots_mots.append(lot.intitule)
        # trace : « faïences » (exact) ou « faïences≈falences » (correspondance tolérante)
        mots_trouves = [mot if mode == "exact" else f"{mot}≈{j}" for mot, (mode, j) in trouves.items()]
        mots_fuzzy = [mot for mot, (mode, _) in trouves.items() if mode == "fuzzy"]
        ok_mots = bool(trouves) if self.logique == "OU" else (bool(racines) and len(trouves) == len(racines))

        # 2. CPV (arborescence) — lots puis consultation
        if prefixes:
            if "lots" in self.cpv_cible:
                for lot in c.lots:
                    for code in lot.cpv:
                        crit = [pc for pc, px in prefixes if code.startswith(px)]
                        if crit:
                            cpv_trouves.append({"code": code, "criteres": crit, "source": f"lot {lot.numero}" if lot.numero else "lot"})
                            if lot.intitule not in lots_cpv:
                                lots_cpv.append(lot.intitule)
            if "consultation" in self.cpv_cible:
                for code in c.cpv:
                    crit = [pc for pc, px in prefixes if code.startswith(px)]
                    if crit:
                        cpv_trouves.append({"code": code, "criteres": crit, "source": "consultation"})
        ok_cpv = bool(cpv_trouves)

        # 3. catégorie et zone
        ok_cat = (self.categorie is None) or (c.categorie or "").lower() == self.categorie.lower()
        if not ok_cat:
            raisons.append(f"catégorie {c.categorie!r} ≠ {self.categorie!r}")
        zone = self.zone(c.lieux_execution)
        if zone == "hors_zone":
            raisons.append(f"lieux {c.lieux_execution} hors zone")

        # 4. combinaison
        criteres: list[str] = []
        metier: dict | None = None
        lots_correspondants = list(dict.fromkeys(lots_mots + lots_cpv))
        sols_seulement = bool(trouves) and not ok_cpv and all(racine(normaliser_pour_recherche(m)) == "sol" for m in trouves)
        if self.regle_lots:
            # règle v3 : qualification par lot (ou fallback consultation) — voir docstring du module
            metier = self.qualifier_metier(c)
            criteres = list(metier["criteres"])
            ok_criteres = metier["retenu"]
            if recherche_serveur:
                criteres.append("recherche_serveur")
                if not ok_criteres and not (metier["rejet_metier"] and metier["analyse_complete"]):
                    ok_criteres = True            # candidat serveur conservé tant que l'analyse locale n'a pas conclu
            if not ok_criteres:
                raisons.extend(metier["raisons"] or ["aucun mot-clé" + (" ni CPV" if prefixes else "")])
            lots_correspondants = (list(metier["lots_repondables"]) + list(metier["lots_a_confirmer"]) + list(metier["lots_conditionnels"])
                                   if metier["retenu"] else [])
            sols_seulement = (bool(metier["conditionnels_trouves"]) or any(e["cpv_generiques"] for e in metier["lots_evalues"])) \
                and not metier["mots_forts_trouves"] and "cpv" not in metier["criteres"]
        else:
            if ok_mots:
                criteres.append("mots_cles")
            if ok_cpv:
                criteres.append("cpv")
            if recherche_serveur:
                criteres.append("recherche_serveur")
            if self.combinaison == "ET" and prefixes and racines:
                ok_criteres = ok_mots and ok_cpv
            else:
                ok_criteres = ok_mots or ok_cpv
            ok_criteres = ok_criteres or recherche_serveur
            if not ok_criteres:
                raisons.append("aucun mot-clé" + (" ni CPV" if prefixes else ""))

        # 5. exclusions métier (intitulé / objet) : prime sur tout, y compris la recherche serveur
        exclusions = self.chercher_exclusions(c.intitule, c.objet)
        if exclusions:
            raisons.append("exclusion : " + ", ".join(exclusions))

        resultat = {
            "profil": self.code,
            "correspond": ok_criteres and ok_cat and zone != "hors_zone" and not exclusions,
            "criteres": criteres,
            "exclusions": exclusions,                 # termes d'exclusion trouvés (intitulé / objet) → jamais retenu
            "mots_trouves": mots_trouves,
            "mots_fuzzy": mots_fuzzy,                 # mots du profil trouvés uniquement par correspondance tolérante
            "champs_source": champs_source,           # mot → champs où il a été trouvé (intitule / objet / lot N)
            "sols_seulement": sols_seulement,         # signal conditionnel (« sols » / CPV générique) sans aucun signal fort
            "cpv_trouves": cpv_trouves,
            "lots_correspondants": lots_correspondants,
            "zone": zone,
            "lieux_inconnus": zone == "inconnue",
            "detail_lots_connu": "lots" in c.sources,   # popup lue : descriptions + CPV par lot évalués
            "raisons_rejet": raisons,
        }
        if metier is not None:
            resultat.update({
                "regle": "lots-v3",                                   # règle ayant produit ce résultat (comparaison ancien / nouveau)
                "qualification": metier["qualification"],             # lots | consultation | aucune
                "analyse_complete": metier["analyse_complete"],
                "rejet_metier": metier["rejet_metier"],               # lot_non_repondable | signal_conditionnel_seul | None
                "lots_evalues": metier["lots_evalues"],
                "niveau_metier": metier["niveau_metier"],             # confirme | a_confirmer | None (rejeté ou serveur seul)
                "lots_repondables": metier["lots_repondables"],
                "lots_a_confirmer": metier["lots_a_confirmer"],
                "lots_conditionnels": metier["lots_conditionnels"],
                "lots_non_repondables": metier["lots_non_repondables"],
                "mots_forts_trouves": metier["mots_forts_trouves"],
                "conditionnels_trouves": metier["conditionnels_trouves"],
                "hors_scope_trouves": metier["hors_scope_trouves"],
                "decision": metier["decision"],
            })
            autres = [r for r in raisons if r not in metier["raisons"]]      # catégorie, zone, exclusion : hors règle métier
            if resultat["correspond"] and not metier["retenu"]:
                resultat["decision"] = ("Conservé par la recherche serveur seule (analyse locale incomplète) — " if metier["rejet_metier"]
                                        else "Conservé par la recherche serveur seule — ") + (metier["decision"] or "aucun signal local")
            elif not resultat["correspond"] and autres:
                resultat["decision"] = "Non retenu : " + " ; ".join(autres) + " — " + metier["decision"]
        c.profil = resultat
        return resultat
