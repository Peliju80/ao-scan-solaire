"""Nom de répertoire proposé pour un AO : « (JJ-MM) Acheteur - Projet court - Ville » (fiche AO, 21/09/2026).

Règles **déterministes**, calculées à l'affichage à partir des données déjà présentes dans l'AO (date limite, acheteur,
intitulé/objet, lieux) : aucun appel réseau, aucun LLM (0 token), aucune persistance, aucune écriture en base. L'application
ne crée jamais le dossier : elle propose un nom que l'utilisateur copie pour créer lui-même le répertoire sur son PC.

Étapes :
1. date limite → ``(JJ-MM)`` (jour-mois, sans l'année) ; pas de date exploitable → pas de préfixe, jamais de fausse date ;
2. acheteur → coupé à « agissant… » / « représenté… » / « - … », abréviations (DPT, CC, agglo.), article retiré après un
   préfixe de collectivité (« Ville de X » → « Ville X ») ; le reste du nom n'est jamais déformé ;
3. projet → intitulé (sinon objet) découpé en segments (« - », « : »), segments de localisation (code postal, adresse) et
   segments sans mot d'action retirés lorsqu'un segment d'action existe, préfixes « Travaux de… » retirés, abréviations du
   cahier des charges (mots entiers, casse et accents tolérés, jamais à l'intérieur d'un mot ou d'un nom composé),
   mots de liaison minuscules retirés (de, du, des, le, la, les, un, une, d', l') — les majuscules d'un nom propre
   (« Le Grand Megnaud ») sont conservées ;
4. ville → libellé de lieu, sinon lieu du 1er lot, sinon préfixe « VILLE (code postal) » de l'intitulé (code postal + ville ;
   Lyon/Paris/Marseille → arrondissement « Lyon 3 ») ; omise si l'acheteur est une ville/mairie/commune qui la contient déjà,
   si l'acheteur *est* la ville, ou si le projet la cite déjà ;
5. caractères interdits sous Windows retirés (``< > : " / \\ | ? *``), espaces/tirets multiples réduits, ni espace ni point
   final ; accents conservés ; longueur maximale :data:`LONGUEUR_MAX` (coupe au dernier mot entier, projet d'abord).
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from typing import Optional

from .normalisation import DEPARTEMENTS

ACHETEUR_MAX = 45         # caractères : au-delà, l'acheteur est coupé au mot entier avant de raccourcir le projet
LONGUEUR_MAX = 120        # caractères — un nom de dossier Windows peut aller à 255, mais le chemin complet est limité à 260 ;
                          # 120 laisse la place au chemin parent et aux fichiers du DCE (coupe au mot entier, jamais au milieu)

# (motif sur le texte plié = sans accents ni majuscules ; libellé ; abréviation) — cahier des charges « nommage répertoire »
ABREVIATIONS: tuple[tuple[str, str, str], ...] = (
    (r"departements?", "Département", "DPT"),
    (r"communaute de communes?", "Communauté de commune(s)", "CC"),
    (r"agglomerations?", "Agglomération", "agglo."),
    (r"rehabilitations?", "Réhabilitation", "Réhab"),
    (r"restructurations?", "Restructuration", "Restruct"),
    (r"requalifications?", "Requalification", "requalif"),
    (r"extensions?", "Extension", "ext."),
    (r"renovations?", "Rénovation", "rénov"),
    (r"reamenagements?", "Réaménagement", "Réamngt"),
    (r"programmes?", "Programme", "prog"),
    (r"immobilier(?:s|e|es)?", "Immobilier / immobilière", "immo"),
    (r"logements?", "Logement(s)", "lgt"),
    (r"batiments?", "Bâtiment(s) / batiment(s)", "bât."),
    (r"groupes? scolaires?", "Groupe scolaire", "GS"),
    (r"nouveau|nouvel|nouvelle|nouveaux|nouvelles", "Nouveau / nouvelle / nouveaux / nouvelles", "nouv."),
    (r"restaurants?", "Restaurant", "resto"),
    (r"commerces?", "Commerce", "cce"),
    (r"commercial(?:e|es|aux)?", "Commercial / commerciale", "ccial"),
    (r"residences?", "Résidence", "rés."),
)
_ABREVIATIONS_FIXES = {"DPT", "CC", "GS"}                       # sigles : jamais recassés
_RE_ABREVIATIONS = re.compile(r"(?<![\w-])(?:" + "|".join(f"(?P<a{i}>{m})" for i, (m, _, _) in enumerate(ABREVIATIONS)) + r")(?![\w-])")

# mots de liaison retirés dans le projet (minuscules seulement ; jamais le premier mot)
LIAISONS = frozenset({"de", "du", "des", "le", "la", "les", "un", "une", "l'", "d'", "d'un", "d'une"})
# mots qui ne peuvent pas terminer un nom (après une coupe ou un retrait)
_PENDANTS = LIAISONS | frozenset({"a", "à", "en", "et", "avec", "pour", "sur", "dans", "par", "ou", "au", "aux"})

# radicaux (texte plié) désignant une opération de travaux : un segment qui en contient un est un segment « d'action »
_ACTIONS = ("rehabilit", "restructur", "requalif", "extension", "renov", "reamenag", "amenag", "construct", "travaux", "creation",
            "agrandissement", "demolition", "refection", "remplacement", "mise en", "mise aux", "reprise", "fourniture", "installation",
            "transformation", "modernisation", "reparation", "entretien", "restauration", "amelioration", "surelevation", "realisation",
            "acquisition", "operation", "rehab", "restruct", "reamngt")
_RE_ACTION = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(a) for a in _ACTIONS) + ")")
_RE_PREFIXES_PROJET = re.compile(
    r"^(?:la presente consultation (?:concerne|porte sur|a pour objet)|le present marche (?:concerne|porte sur|a pour objet)"
    r"|(?:le )?marche de travaux (?:de|d'|du|des|pour)|travaux (?:de|d'|du|des|pour)|appel d'offres? pour|consultation pour"
    r"|appel public a (?:la )?concurrence pour (?:l'attribution (?:de |du |des |d'un |d'une |d')?)?)"
    r"\s*(?:la |le |les |l')?")
_RE_SEGMENTS = re.compile(r"\s+(?:[-–—]+|[:|])\s+")
_RE_SEGMENT_LOTS = re.compile(r"^lots?(?!\w)")                    # « LOTS 3-5-7 » : conservé, il distingue deux AO d'une même opération
_RE_REMPLISSAGE = re.compile(r"(?<!\w)dans le cadre (?:de la |de l'|des |du |de |d')")
_VOIES = ("rue", "avenue", "av", "av.", "boulevard", "bd", "place", "chemin", "route", "impasse", "allee", "allée", "quai", "lieu-dit",
          "lieudit", "zac", "za", "zi", "passage", "square", "cours", "promenade", "rond-point", "hameau")
_RE_ADRESSE = re.compile(r"^(?:\d+[\s,]*(?:bis|ter)?\s*(?:-\s*\d+\s*)?(?:" + "|".join(re.escape(v) for v in _VOIES) + r")|(?:"
                         + "|".join(re.escape(v) for v in _VOIES) + r"))(?!\w)")
_RE_CODE_POSTAL = re.compile(r"(?<!\d)(\d{5})(?!\d)")
# mots (pliés) qui ne font jamais partie d'un nom de ville : la ville s'arrête juste avant
_NON_VILLE = ("ehpad", "centre", "hopital", "hopitaux", "copropriete", "residence", "batiment", "bat", "bat.", "quartier", "digue", "site",
              "immeuble", "lot", "cedex", "tel", "tel.", "france", "metropolitaine", "region", "departement", "college", "lycee", "ecole",
              "gendarmerie", "espace", "salle", "mairie", "commune", "ville", "chateau", "parc", "zone", "secteur", "http", "https", "www")
_RE_FRK = re.compile(r"(?<![A-Za-z])FR[A-Z]\d")
_RE_PARENTHESE_ADRESSE = re.compile(r"\s*\([^()]*(?<!\d)\d{5}(?!\d)[^()]*\)")   # « (01150 - CHAZEY SUR AIN) » : adresse de l'acheteur
# libellés qui ne sont jamais une ville : départements (Achatpublic renseigne « Puy-de-Dôme » comme lieu), régions, pays
_NON_VILLE_LIBELLES = frozenset({"france", "france metropolitaine", "auvergne rhone alpes", "region auvergne rhone alpes", "corse"})
_PETITS_MOTS_VILLE = frozenset({"de", "du", "des", "la", "le", "les", "sur", "sous", "en", "et", "au", "aux", "lès", "les", "d'", "l'"})
_PREFIXES_COLLECTIVITE = r"(?:ville|mairie|commune|dpt|departement|cc|communaute de communes|agglo\.|agglomeration|communaute d'agglo\." \
                         r"|communaute d'agglomeration|conseil departemental|conseil regional|region|syndicat(?: intercommunal| mixte)?)"
_RE_ARTICLE_COLLECTIVITE = re.compile(r"^(" + _PREFIXES_COLLECTIVITE + r"s?)\s+(?:de la |de l'|des |du |de |d')")
_RE_VILLE_PREFIXE = re.compile(r"^(ville|mairie|commune)s?(?: nouvelle)?(?!\w)")
_INTERDITS_WINDOWS = re.compile(r'[<>:"|?*\x00-\x1f«»]')


# ---- outils texte -----------------------------------------------------------------------------------------------------
def _normaliser(texte: str) -> str:
    """Apostrophes typographiques → ``'``, espaces réduits."""
    return re.sub(r"\s+", " ", (texte or "").replace("’", "'").replace("‘", "'").replace(" ", " ")).strip()


def plier(texte: str) -> str:
    """Texte sans accents ni majuscules, **de même longueur** que l'original (les positions restent comparables)."""
    out = []
    for ch in texte:
        d = unicodedata.normalize("NFD", ch)
        base = d[0] if d and d[0].isascii() else ch
        bas = base.lower()
        out.append(bas if len(bas) == 1 else base)
    return "".join(out)


def _cle(texte: Optional[str]) -> str:
    """Clé de comparaison : pliée, tirets/apostrophes → espaces, espaces réduits."""
    return re.sub(r"\s+", " ", re.sub(r"[-'’.]", " ", plier(_normaliser(texte or "")))).strip()


def _adapter_casse(original: str, abreviation: str) -> str:
    if abreviation in _ABREVIATIONS_FIXES:
        return abreviation
    lettres = [c for c in original if c.isalpha()]
    if len(lettres) > 1 and all(c.isupper() for c in lettres):
        return abreviation.upper()                                # RÉHABILITATION → RÉHAB (titre tout en capitales)
    if original[:1].isupper():
        return abreviation[0].upper() + abreviation[1:]           # Rénovation → Rénov
    return abreviation                                            # forme du cahier des charges (réhabilitation → Réhab)


def abreger(texte: str) -> str:
    """Applique les abréviations du cahier des charges sur des mots entiers (casse et accents tolérés) ; un mot composé par un
    tiret (« Bar-Restaurant-Epicerie », « Saint-Restaurant ») ou une sous-chaîne (« Nouveauville ») n'est jamais touché."""
    texte = _normaliser(texte)
    plie = plier(texte)
    out, pos = [], 0
    for m in _RE_ABREVIATIONS.finditer(plie):
        idx = int(next(k for k, v in m.groupdict().items() if v is not None)[1:])
        out.append(texte[pos:m.start()])
        out.append(_adapter_casse(texte[m.start():m.end()], ABREVIATIONS[idx][2]))
        pos = m.end()
    out.append(texte[pos:])
    return "".join(out)


def _retirer_pendants(mots: list[str], nombres: bool = False) -> list[str]:
    """Retire les mots pendants en fin de liste (liaison, ponctuation seule ; ``nombres`` : aussi un nombre isolé après une coupe)."""
    while mots and (mots[-1].lower() in _PENDANTS or re.fullmatch(r"[\s.,;:'-]*", mots[-1])
                    or (nombres and (re.fullmatch(r"[\d\s.,;:'-]*", mots[-1]) or plier(mots[-1]) in ("lot", "lots", "n°")))):
        mots.pop()
    return mots


def _epurer_liaisons(texte: str) -> str:
    """Retire les mots de liaison superflus (minuscules seulement : « Le Grand Megnaud » reste intact ; titre tout en
    capitales : toutes les liaisons) sauf en tête de projet ; « d'activités » → « activités », « l'EHPAD » → « EHPAD »."""
    tout_majuscule = texte.isupper()
    out: list[str] = []
    for i, mot in enumerate(texte.split(" ")):
        base = mot.lower() if tout_majuscule else mot
        if i > 0 and base.strip(",;.") in LIAISONS:
            continue
        if i > 0 and re.match(r"^[dl]'\w", base):
            mot = mot[2:]
        out.append(mot)
    return " ".join(_retirer_pendants(out))


def _retirer_par_positions(texte: str, motif: "re.Pattern[str]") -> str:
    """Retire de ``texte`` les correspondances de ``motif`` trouvées sur sa version pliée (mêmes positions)."""
    plie, out, pos = plier(texte), [], 0
    for m in motif.finditer(plie):
        out.append(texte[pos:m.start()])
        pos = m.end()
    out.append(texte[pos:])
    return "".join(out)


def _couper_au_mot(texte: str, longueur: int) -> str:
    """Préfixe de ``texte`` d'au plus ``longueur`` caractères, coupé au dernier mot entier (coupe brute seulement si le premier mot
    dépasse déjà la limite), sans mot pendant ni ponctuation finale."""
    if len(texte) <= longueur:
        return texte
    pos = texte.rfind(" ", 0, longueur + 1)
    if pos <= 0:
        return texte[:longueur].rstrip(" ,;:-'")
    court = texte[:pos]
    if court.count("(") > court.count(")"):                        # parenthèse ouverte par la coupe : on s'arrête avant
        court = court[:court.rfind("(")]
    return " ".join(_retirer_pendants(court.rstrip().split(" "), nombres=True)).rstrip(" ,;:-'")


def nettoyer_windows(nom: str, final: bool = False) -> str:
    """Nom utilisable comme dossier Windows : ``< > : " | ? *`` et caractères de contrôle → espace, ``/`` et ``\\`` → « - »,
    espaces et tirets multiples réduits, ni espace ni tiret en début/fin ; ``final`` : ni point final (Windows le retirerait —
    un composant intermédiaire garde son « bât. »). Les accents sont conservés."""
    s = _normaliser(nom).replace("/", " - ").replace("\\", " - ")
    s = _INTERDITS_WINDOWS.sub(" ", s)
    s = re.sub(r"\(\s*\)", " ", s)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"\s+-(?:\s*-)+\s*", " - ", s)                     # « - - » → « - »
    s = re.sub(r"\s+-\s+", " - ", s)
    s = re.sub(r"\s+([,;.])", r"\1", s)
    s = re.sub(r"(?:\s*-\s*)+$", "", s)                           # tiret final
    s = s.strip(" ,;-_")
    return s.rstrip(" .,;-_") if final else s


# ---- date ---------------------------------------------------------------------------------------------------------------
def prefixe_date(date_limite: Optional[str]) -> Optional[str]:
    """``(JJ-MM)`` depuis une date ISO (« 2026-09-21T12:00:00+02:00 ») ou « JJ/MM/AAAA » ; ``None`` si inexploitable."""
    if not date_limite:
        return None
    s = str(date_limite).strip()
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})", s)
    if m:
        try:
            d = datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    else:
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return None
    return f"({d.day:02d}-{d.month:02d})"


# ---- acheteur -----------------------------------------------------------------------------------------------------------
def nettoyer_acheteur(acheteur: Optional[str]) -> Optional[str]:
    """Acheteur court : coupé à « agissant… », « représenté… » et au premier « - » ; abréviations ; article retiré après un
    préfixe de collectivité (« Ville de Bourgoin-Jallieu » → « Ville Bourgoin-Jallieu »). Le nom propre n'est pas déformé."""
    a = _normaliser(acheteur or "")
    if not a or a in ("—", "-"):
        return None
    a = re.split(r"\s+(?:agissant|représenté|representé|représentée|representee)\b", a, maxsplit=1)[0]
    a = _RE_PARENTHESE_ADRESSE.sub(" ", a).strip() or a           # adresse postale de l'acheteur (plateformes MPE) : jamais dans le nom
    a = _RE_SEGMENTS.split(a, maxsplit=1)[0] or a
    a = abreger(a)
    m = _RE_ARTICLE_COLLECTIVITE.match(plier(a))
    if m:
        a = a[:m.end(1)] + " " + a[m.end():]
    a = nettoyer_windows(a)
    return a or None


# ---- projet -------------------------------------------------------------------------------------------------------------
def _segment_localisation(seg: str) -> bool:
    plie = plier(seg)
    return bool(_RE_CODE_POSTAL.search(seg) or _RE_ADRESSE.match(plie) or _RE_FRK.search(seg))


def raccourcir_projet(intitule: Optional[str], objet: Optional[str] = None) -> Optional[str]:
    """Nom court du projet depuis l'intitulé (sinon l'objet) : segments de localisation retirés, segments sans mot d'action
    retirés s'il existe un segment d'action, préfixe « Travaux de… » retiré, abréviations, liaisons superflues retirées."""
    texte = _normaliser(intitule or "")
    if not texte or texte == "(sans intitulé)":
        texte = _normaliser(objet or "")
    if not texte:
        return None
    segments = [s.strip() for s in _RE_SEGMENTS.split(texte) if s.strip() and not re.fullmatch(r"[\d\s.,]+", s)]
    segments = [s for s in segments if not _segment_localisation(s)] or segments[:1]
    actions = [s for s in segments if _RE_ACTION.search(plier(s)) or _RE_SEGMENT_LOTS.match(plier(s))]
    if any(_RE_ACTION.search(plier(s)) for s in actions):
        segments = actions
    if not segments:
        return None
    parties = []
    for seg in segments:
        m = _RE_PREFIXES_PROJET.match(plier(seg))
        if m and seg[m.end():].strip():
            seg = seg[m.end():].strip()
        seg = re.sub(r"\(\s*\d{2}\s?\d{3}\s*\)|\(\s*\d{2,5}\s*\)", " ", seg)   # « (73) », « (69003) », « (42 210) »
        seg = _INTERDITS_WINDOWS.sub(" ", seg)                        # guillemets… avant l'analyse des mots
        seg = _retirer_par_positions(seg, _RE_REMPLISSAGE)          # « dans le cadre de la … »
        seg = re.sub(r"\s+", " ", seg).strip()
        seg = _epurer_liaisons(abreger(seg))
        if seg:
            parties.append(seg[0].upper() + seg[1:] if seg[:1].islower() else seg)
    projet = nettoyer_windows(" - ".join(parties))
    return projet or None


# ---- ville --------------------------------------------------------------------------------------------------------------
def _casser_ville(ville: str) -> str:
    """« BOURGOIN-JALLIEU » → « Bourgoin-Jallieu », « villeneuve-de-berg » → « Villeneuve-de-Berg », « LA TOUR D'AUVERGNE » →
    « La Tour d'Auvergne » ; les chiffres (« Lyon 3 ») sont conservés."""
    def mot(m: str, premier: bool) -> str:
        if not m:
            return m
        if "'" in m and len(m.split("'", 1)[0]) <= 2:
            p, q = m.split("'", 1)
            return p.lower() + "'" + mot(q, True)
        bas = m.lower()
        if not premier and bas in _PETITS_MOTS_VILLE:
            return bas
        return bas[0].upper() + bas[1:]
    mots_espace = ville.split(" ")
    out = []
    for i, m in enumerate(mots_espace):
        out.append("-".join(mot(p, i == 0 and j == 0) if p.isalpha() or "'" in p else p for j, p in enumerate(m.split("-"))))
    return " ".join(out)


def _arrondissement(code_postal: str, ville: str) -> str:
    for prefixe, nom, maxi in (("69", "lyon", 9), ("75", "paris", 20), ("13", "marseille", 16)):
        if code_postal.startswith(prefixe) and plier(ville).strip() == nom and code_postal[2] == "0" and 1 <= int(code_postal[3:]) <= maxi:
            return f"{ville} {int(code_postal[3:])}"
    return ville


def _couper_non_ville(texte: str) -> str:
    mots = texte.split(" ")
    for i, m in enumerate(mots):
        if plier(m).strip(".,;") in _NON_VILLE:
            return " ".join(mots[:i])
    return texte


_DEPARTEMENTS_CLES = (frozenset(_cle(n) for n in DEPARTEMENTS.values()) | _NON_VILLE_LIBELLES) - {"paris"}   # Paris = aussi une ville


def _est_departement(libelle: str) -> bool:
    """« Puy-de-Dôme », « Rhône », « France Métropolitaine » : un lieu d'exécution qui n'est pas une ville (jamais inventée)."""
    return _cle(libelle) in _DEPARTEMENTS_CLES


def _ville_apres_code_postal(texte: str) -> Optional[str]:
    m = re.search(r"(?<!\d)(\d{5})\s+([^\d,;()/]+)", texte)
    if not m:
        return None
    brut = re.split(r"\s+FR[A-Z]{1,2}(?!\w)|\s+[-–—:]\s+|\.", m.group(2), maxsplit=1)[0].strip(" -,")
    brut = _couper_non_ville(brut).strip(" -,'")
    if not brut or not re.search(r"[A-Za-zÀ-ÿ]", brut) or len(brut.split()) > 5:
        return None                                               # après un code postal, le libellé est une ville (« 75011 PARIS »)
    return _arrondissement(m.group(1), _casser_ville(brut))


def _ville_depuis_texte(texte: Optional[str]) -> Optional[str]:
    t = _normaliser(texte or "")
    if not t:
        return None
    v = _ville_apres_code_postal(t)
    if v:
        return v
    if re.search(r"\d", t) or _RE_FRK.search(t):
        return None                                               # « FRK24 - Isère », « 38 », adresse sans code postal…
    dernier = _RE_SEGMENTS.split(t)[-1].strip()
    if _RE_ADRESSE.match(plier(dernier)) or plier(dernier.split(" ")[0]).strip(".,") in _NON_VILLE:
        return None
    if _couper_non_ville(dernier) != dernier or len(dernier.split()) > 5 or _est_departement(dernier):
        return None
    return _casser_ville(dernier)


def _ville_depuis_intitule(intitule: Optional[str]) -> Optional[str]:
    """Préfixe « VILLE (code postal) » en tête d'un segment de l'intitulé (« TAULIGNAN (26770) Les Chênes Verts - … »)."""
    for seg in _RE_SEGMENTS.split(_normaliser(intitule or "")):
        m = re.match(r"^([^\d()]+?)\s*\((\d{5})\)", seg.strip())
        if not m:
            continue
        brut = m.group(1).strip(" -,")
        if not brut or len(brut.split()) > 5 or _couper_non_ville(brut) != brut or _RE_ACTION.search(plier(brut)) or _est_departement(brut):
            continue
        return _arrondissement(m.group(2), _casser_ville(brut))
    return None


def extraire_ville(donnees: Optional[dict], intitule: Optional[str] = None) -> Optional[str]:
    """Ville d'exécution : libellé de lieu, sinon lieu du premier lot renseigné, sinon préfixe de l'intitulé ; jamais inventée
    (un département seul, « France Métropolitaine » ou une adresse sans code postal ne donnent pas de ville)."""
    donnees = donnees or {}
    candidats = [donnees.get("lieu_execution_libelle")] + [(lot or {}).get("lieu") for lot in donnees.get("lots") or []]
    for c in candidats:
        v = _ville_depuis_texte(c)
        if v:
            return v
    return _ville_depuis_intitule(intitule)


def ville_redondante(acheteur: Optional[str], projet: Optional[str], ville: Optional[str]) -> bool:
    """La ville n'est pas répétée si l'acheteur est une ville/mairie/commune qui la contient déjà (« Ville de Bourgoin-Jallieu »),
    si l'acheteur *est* la ville (« Les Haies »), ou si le projet la cite déjà (« Restruct collège Bissy à Chambéry »)."""
    def cle(t):                                                    # liaisons ignorées : « Villeneuve Berg » = « Villeneuve-de-Berg »
        return " ".join(m for m in _cle(t).split(" ") if m and m not in LIAISONS)
    v = cle(ville)
    if not v:
        return True
    a = cle(acheteur)
    motif = r"(?<!\w)" + re.escape(v) + r"(?!\w)"
    if a == v:
        return True
    if _RE_VILLE_PREFIXE.match(a) and re.search(motif, a):
        return True
    return bool(re.search(motif, cle(projet)))


# ---- composition --------------------------------------------------------------------------------------------------------
def composer_nom_repertoire(date_limite: Optional[str], acheteur: Optional[str], projet: Optional[str], ville: Optional[str],
                            longueur_max: int = LONGUEUR_MAX) -> str:
    """Assemble « (JJ-MM) Acheteur - Projet - Ville » à partir de composants déjà nettoyés ; les composants absents sont omis
    (jamais « None », « N/A »…) ; coupe au mot entier si le nom dépasse ``longueur_max`` (projet d'abord, puis acheteur)."""
    prefixe = prefixe_date(date_limite)
    acheteur = nettoyer_windows(acheteur or "") or None
    projet = nettoyer_windows(projet or "") or None
    ville = nettoyer_windows(ville or "") or None

    def assembler(a, p, v):
        corps = " - ".join(x for x in (a, p, v) if x)
        return f"{prefixe} {corps}".strip() if prefixe else corps

    nom = assembler(acheteur, projet, ville)
    if len(nom) > longueur_max and acheteur and len(acheteur) > ACHETEUR_MAX:
        acheteur = _couper_au_mot(acheteur, ACHETEUR_MAX)             # un acheteur interminable ne doit pas manger le projet
        nom = assembler(acheteur, projet, ville)
    if len(nom) > longueur_max and projet:
        budget = longueur_max - (len(nom) - len(projet))
        projet = _couper_au_mot(projet, budget) if budget >= 8 else None
        nom = assembler(acheteur, projet, ville)
    if len(nom) > longueur_max and acheteur:
        budget = longueur_max - (len(nom) - len(acheteur))
        acheteur = _couper_au_mot(acheteur, budget) if budget >= 8 else None
        nom = assembler(acheteur, projet, ville)
    if len(nom) > longueur_max:
        nom = _couper_au_mot(nom, longueur_max)
    return nettoyer_windows(nom, final=True)


def generer_nom_repertoire(fiche: dict, ville: Optional[str] = None) -> str:
    """Nom de répertoire proposé pour une fiche AO enrichie (:func:`normalisation.enrichir_consultation`) : ``date_limite``,
    ``acheteur``, ``intitule``/``objet``, ``donnees`` (lieux). ``ville`` explicite = prioritaire (tests, saisie future)."""
    donnees = fiche.get("donnees") or {}
    intitule = fiche.get("intitule")
    acheteur = nettoyer_acheteur(fiche.get("acheteur"))
    projet = raccourcir_projet(intitule, fiche.get("objet") or donnees.get("objet"))
    ville = _normaliser(ville) if ville else extraire_ville(donnees, intitule)
    if ville and ville_redondante(acheteur, projet, ville):
        ville = None
    return composer_nom_repertoire(fiche.get("date_limite") or donnees.get("date_limite"), acheteur, projet, ville)
