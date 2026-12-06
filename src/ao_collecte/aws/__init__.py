"""Paquet AWS Solutions (awsolutions.fr, groupe Achat Solutions) — collecte via l'**API JSON authentifiée** de recherche
(`/apiSelenee/apiSearch/searchConsultations`) et les **pages d'avis publiques** (marches-publics.info et sites AWS).

Indépendant de :mod:`ao_collecte.mpe` (moteur Atexo), :mod:`ao_collecte.achatpublic` et :mod:`ao_collecte.emp` ; produit le
modèle commun ``Consultation``/``Lot``. Le compte AWS ne sert qu'à obtenir le jeton Keycloak de l'API de recherche ; aucune
donnée du compte n'est lue ni modifiée (voir :mod:`ao_collecte.aws.client` pour les listes blanche/noire).
"""
