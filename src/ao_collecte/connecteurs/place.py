"""Connecteur PLACE — Plateforme des achats de l'État (www.marches-publics.gouv.fr) — accès publics uniquement.

Paramètres validés par l'audit (DOCUMENTATION/audit/place/place-audit-technique.md, 18/09/2026) :
- instance Atexo MPE, routes Symfony préfixées ``/app.php`` (fiche), pages PRADO identiques à l'Ain ;
- flux RSS public ``rssTr.xml`` (Travaux, ~530 items, généré chaque jour vers 06:33) — le profil pilote est
  « Travaux » ; pour un profil toutes catégories, utiliser ``rssOnline.xml`` (~2 250 items) ;
- ~2 000 consultations en cours : l'énumération ``AllCons`` (105 pages) est proscrite → mode **recherche
  filtrée** : recherche publique temporaire ``lancerRecherche`` (mots-clés du profil, catégorie, annonce de
  consultation, départements du profil, dates vides) + RSS + popups lots ciblées + vérification unitaire
  ``AllCons&id=`` + fiches des retenues (≈ 25-80 requêtes par scan selon le nombre de candidates).

Aucune authentification : la recherche sauvegardée du compte (754423) n'est pas utilisée ; les critères sont
ceux du profil métier interne.
"""
from __future__ import annotations

from pathlib import Path

from ..mpe.client import ClientMpe
from ..mpe.collecte import CollecteurMpe, OptionsCollecte, ResultatCollecte
from ..mpe.modele import PlateformeMpe
from ..mpe.recherche import CriteresRecherche
from ..profil_metier import ProfilMetier

RACINE_PROJET = Path(__file__).resolve().parents[3]

PLATEFORME_PLACE = PlateformeMpe(
    code="place",
    nom="PLACE — Plateforme des achats de l'État",
    base_url="https://www.marches-publics.gouv.fr",
    prefixe_fiche="/app.php",
    flux_rss="rssTr.xml",
    taille_page_max=20,
    delai_requetes_s=1.0,
)

PROFIL_PILOTE = RACINE_PROJET / "profils" / "metiers" / "photovoltaique-solaire.json"


def charger_profil_pilote() -> ProfilMetier:
    return ProfilMetier.charger(PROFIL_PILOTE)


def criteres_depuis_profil(profil: ProfilMetier) -> CriteresRecherche:
    """Critères envoyés à la recherche publique temporaire : mots-clés (OU, floue, lots inclus côté serveur),
    catégorie, annonces de consultation, départements du profil. Les CPV du profil ne sont pas envoyés au
    serveur (non testé pendant l'audit) : ils sont appliqués localement sur les lots et la consultation."""
    return CriteresRecherche(mots_cles=list(profil.mots_cles), categorie=profil.categorie,
                             type_annonce="consultation", departements=list(profil.departements))


def options_place(profil: ProfilMetier | None, **kw) -> OptionsCollecte:
    if profil is None:
        raise ValueError("PLACE : un profil métier est requis (pas d'énumération complète des ~2 000 consultations)")
    return OptionsCollecte(mode_liste="recherche", criteres_recherche=criteres_depuis_profil(profil), **kw)


def collecter_place(profil: ProfilMetier | None = None, options: OptionsCollecte | None = None,
                    client: ClientMpe | None = None, cles_a_verifier: list[str] | None = None) -> ResultatCollecte:
    """Collecte publique PLACE en mode recherche filtrée. ``profil=None`` → profil pilote."""
    profil = profil or charger_profil_pilote()
    if options is None:
        options = options_place(profil)
    elif options.mode_liste == "recherche" and options.criteres_recherche is None:
        options.criteres_recherche = criteres_depuis_profil(profil)
    return CollecteurMpe(PLATEFORME_PLACE, client).collecter(profil, options, cles_a_verifier)
