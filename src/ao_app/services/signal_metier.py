"""Signal métier d'un AO **pour l'affichage** (22/09/2026) — distinguer « terme métier réellement trouvé » et « résultat de
recherche plateforme non confirmé ».

Aucune règle de qualification ici : ce module ne fait que **lire** le détail de profil déjà enregistré par le moteur
(``consultations.profil_detail_json``) et le traduire en libellés. Il ne modifie jamais une décision, un niveau ni une donnée.

Distinction (générique, valable pour tout profil métier — rien n'est codé en dur) :

- **confirmé** : le moteur a réellement retrouvé un terme du profil (``mots_trouves`` / ``mots_forts_trouves``) ou un CPV
  (``cpv_trouves``) dans les données de l'AO (intitulé, objet, intitulés de lots, CPV) ;
- **à confirmer** : retenu par la règle par lot avec un intitulé générique (``niveau_metier = "a_confirmer"``) — inchangé ;
- **à vérifier — recherche plateforme** : retenu **uniquement** parce que la plateforme a renvoyé l'AO pour les mots de la
  recherche (``criteres = ["recherche_serveur"]``), sans qu'aucun terme ni CPV n'ait été retrouvé localement. Les mots envoyés à
  la plateforme ne sont **jamais** présentés comme des mots détectés.

Le surlignage (:func:`plages`) repose sur la même tokenisation que le moteur (``jetons`` / ``racine`` de
:mod:`ao_collecte.profil_metier`) : casse, accents et pluriel en « s » tolérés, mots entiers seulement, y compris pour les
termes composés (« panneaux solaires »). Il ne renvoie que des positions dans le texte d'origine : l'échappement HTML est fait
par l'appelant (:func:`ao_app.web.app.filtre_surligner`), jamais de HTML de plateforme rendu tel quel.
"""
from __future__ import annotations

from ao_collecte.profil_metier import jetons, racine

# codes → (libellé court du badge, classe CSS existante, explication)
A_VERIFIER = "a_verifier_serveur"
CONFIRME = "confirme"
A_CONFIRMER = "a_confirmer"
AUCUN = "aucun"

EXPLICATION_SERVEUR = ("La plateforme a retourné cet appel d'offres pour les mots recherchés, mais AO-SCAN n'a pas retrouvé de "
                       "signal métier dans les données disponibles.")
EXPLICATION_SERVEUR_LONGUE = ("La plateforme a retourné cet appel d'offres lors de la recherche métier. AO-SCAN le conserve par "
                              "prudence, mais ne peut pas confirmer sa pertinence avec les informations récupérées.")


def _terme_et_variante(mot: str) -> tuple[str, list[str]]:
    """``« faïences≈falences »`` → (terme du profil, formes à chercher dans le texte : le terme **et** le jeton réellement trouvé)."""
    if "≈" in mot:
        terme, _, trouve = mot.partition("≈")
        return terme.strip(), [terme.strip(), trouve.strip()]
    return mot, [mot]


def termes_confirmes(profil: dict) -> list[str]:
    """Termes du profil **réellement retrouvés** dans les données de l'AO, dans l'ordre : termes forts puis autres mots."""
    forts = list((profil or {}).get("mots_forts_trouves") or [])
    autres = [_terme_et_variante(m)[0] for m in (profil or {}).get("mots_trouves") or []]
    return list(dict.fromkeys(forts + autres))


def formes_a_surligner(profil: dict) -> list[str]:
    """Formes à chercher dans un texte pour le surlignage (terme du profil + jeton réellement trouvé si correspondance tolérante)."""
    out: list[str] = list((profil or {}).get("mots_forts_trouves") or [])
    for m in (profil or {}).get("mots_trouves") or []:
        out.extend(_terme_et_variante(m)[1])
    return list(dict.fromkeys(f for f in out if f))


def signal(profil: dict, retenu: bool, donnees: dict | None = None) -> dict:
    """Lecture seule du détail de profil → description d'affichage.

    ``code`` : ``confirme`` | ``a_confirmer`` | ``a_verifier_serveur`` | ``aucun`` ; ``termes`` = termes réellement trouvés ;
    ``cpv`` = codes CPV réellement trouvés ; ``lots_disponibles`` = le détail des lots a-t-il été lu ?"""
    profil = profil or {}
    donnees = donnees or {}
    termes = termes_confirmes(profil)
    cpv = list(dict.fromkeys(str(x.get("code")) for x in (profil.get("cpv_trouves") or []) if isinstance(x, dict) and x.get("code")))
    criteres = list(profil.get("criteres") or [])
    lots_disponibles = bool(donnees.get("lots")) or bool(profil.get("detail_lots_connu"))
    res = {"code": AUCUN, "libelle": "", "titre": "", "termes": termes, "formes": formes_a_surligner(profil), "cpv": cpv,
           "criteres": criteres, "lots_disponibles": lots_disponibles, "explication": "", "explication_longue": "",
           "serveur_seul": False}
    if not retenu:
        return res
    if termes or cpv:
        res["code"] = CONFIRME
        quoi = termes[0] if termes else f"CPV {cpv[0]}"
        res["libelle"] = f"{quoi[:1].upper()}{quoi[1:]} confirmé"
        res["titre"] = ("Terme métier du profil réellement présent dans les données de l'AO : " + ", ".join(termes + cpv))
        res["explication"] = "Terme métier retrouvé par AO-SCAN dans les données de l'appel d'offres."
        res["explication_longue"] = res["explication"]
        return res
    if profil.get("niveau_metier") == A_CONFIRMER or A_CONFIRMER in criteres:
        res["code"] = A_CONFIRMER
        res["libelle"] = "À confirmer"
        res["titre"] = "Intitulé générique : le détail du dossier dira si l'AO correspond au métier."
        res["explication"] = "Intitulé générique : la pertinence ne peut pas être établie sans le dossier de consultation."
        res["explication_longue"] = res["explication"]
        return res
    if "recherche_serveur" in criteres:
        res.update(code=A_VERIFIER, serveur_seul=True, libelle="À vérifier — recherche plateforme",
                   titre=EXPLICATION_SERVEUR, explication=EXPLICATION_SERVEUR, explication_longue=EXPLICATION_SERVEUR_LONGUE)
    return res


# ---- surlignage : positions des termes réellement présents, calculées comme le moteur ---------------------------------
def plages(texte: str | None, formes: list[str]) -> list[tuple[int, int]]:
    """Positions ``(début, fin)`` des occurrences de ``formes`` dans ``texte``, mots entiers, casse/accents/pluriel en « s »
    tolérés, termes composés pris en compte. Plages fusionnées, triées ; liste vide si rien n'est trouvé."""
    if not texte or not formes:
        return []
    mots: list[tuple[int, int, str]] = []          # (début, fin, racine normalisée)
    i, n = 0, len(texte)
    while i < n:
        j = i
        while j < n and jetons(texte[j]):          # caractère « mot » selon la tokenisation du moteur
            j += 1
        if j > i:
            jets = jetons(texte[i:j])
            if jets:
                mots.append((i, j, racine(jets[0])))
            i = j
        else:
            i += 1
    if not mots:
        return []
    motifs = []
    for f in formes:
        m = [racine(x) for x in jetons(f)]
        if m and m not in motifs:
            motifs.append(m)
    trouvees: list[tuple[int, int]] = []
    for motif in motifs:
        k = len(motif)
        for idx in range(len(mots) - k + 1):
            if [mots[idx + p][2] for p in range(k)] == motif:
                trouvees.append((mots[idx][0], mots[idx + k - 1][1]))
    if not trouvees:
        return []
    trouvees.sort()
    fusion = [trouvees[0]]
    for deb, fin in trouvees[1:]:
        if deb <= fusion[-1][1]:
            fusion[-1] = (fusion[-1][0], max(fusion[-1][1], fin))
        else:
            fusion.append((deb, fin))
    return fusion


def decouper(texte: str | None, formes: list[str]) -> list[tuple[str, bool]]:
    """``texte`` → morceaux ``(fragment, surligné ?)`` — l'appelant échappe chaque fragment séparément (aucun HTML brut)."""
    texte = texte or ""
    p = plages(texte, formes)
    if not p:
        return [(texte, False)] if texte else []
    out: list[tuple[str, bool]] = []
    pos = 0
    for deb, fin in p:
        if deb > pos:
            out.append((texte[pos:deb], False))
        out.append((texte[deb:fin], True))
        pos = fin
    if pos < len(texte):
        out.append((texte[pos:], False))
    return out
