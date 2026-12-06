"""ao_collecte — briques de collecte d'appels d'offres (Phase 2).

Sous-paquets :
- ``mpe``          : moteur commun pour les plateformes Atexo MPE (Marchés publics de l'Ain, PLACE…).
- ``achatpublic``  : paquet dédié à Achatpublic (Struts 2 : recherche publique, fiche, avis) — même modèle de sortie.
- ``connecteurs``  : configurations et points d'entrée par plateforme (Ain, PLACE, Achatpublic).
- ``suivi``        : persistance SQLite générique et détection des changements (toutes plateformes).
- ``profil_metier``: filtre métier interne (mots-clés OU CPV, catégorie, zone ; profil pilote carrelage / faïences / sols / chapes).

Règles : accès publics uniquement (aucun identifiant), lecture seule (GET + postbacks de pagination),
aucun retrait de DCE, aucune écriture dans un compte.
"""

__version__ = "0.1.0"
