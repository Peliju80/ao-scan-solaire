"""Application Web « Agent appels d'offres » (V1, 19/09/2026).

Couche applicative au-dessus du moteur de collecte ``ao_collecte`` (5 connecteurs validés, profil métier, suivi SQLite),
qui reste **inchangé** :

- ``config``        : paramètres ``AO_APP_*`` (environnement / ``.env``) ;
- ``persistance``   : ouverture de la base (WAL) + migrations additives versionnées (campagnes, examens, evenements, utilisateurs) ;
- ``services``      : orchestrateur de campagnes (5 plateformes séquentielles, arrêt propre), normalisation des statistiques et
                      des statuts d'affichage, catalogue des AO, diagnostic (rapports nettoyés), authentification, profils ;
- ``ia``            : emplacement réservé à l'agent de diagnostic (aucun fournisseur, aucun appel — 0 token pendant un scan) ;
- ``web``           : FastAPI + Jinja2 + JavaScript minimal ;
- ``cli``           : commandes locales (migration, création d'utilisateur, campagne, serveur).
"""
__version__ = "0.1"
