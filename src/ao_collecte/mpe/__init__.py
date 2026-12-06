"""Moteur commun Atexo MPE (Marchés Publics Électroniques).

Observé pendant l'audit (DOCUMENTATION/audit/ain/) : Marchés publics de l'Ain et PLACE partagent
le même produit (formulaire PRADO de recherche avancée, liste ``&AllCons``, fiche
``/entreprise/consultation/<id>?orgAcronyme=<org>``, popup lots ``PopUpDetailLots``, flux RSS).
Les différences (préfixe de fiche ``/app.php``, volume, flux RSS) sont portées par
:class:`ao_collecte.mpe.modele.PlateformeMpe`.
"""
