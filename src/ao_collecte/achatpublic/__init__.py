"""Achatpublic — « La salle des marchés » (www.achatpublic.com/sdm/ent2/) : paquet indépendant du moteur MPE.

Application Java/Struts 2 (audit du 18/09/2026, ``DOCUMENTATION/audit/achatpublic/``) : recherche publique
``POST rechercheCsl.action`` (ISO-8859-15, pagination absolue), fiche ``ficheCsl.action?PCSLID=``, avis de
publicité ``pub/affichageAvis.action`` (CPV par lot pour les avis au format national).

Règles : accès publics uniquement (aucun identifiant, aucun cookie de compte), lecture seule (GET + POST de
recherche temporaire), aucun retrait ni téléchargement de DCE/RC, aucune sauvegarde de recherche, aucun
favori, aucune question. Politesse : 2 s entre deux requêtes par défaut.

Le connecteur produit le modèle commun :class:`ao_collecte.mpe.modele.Consultation` (clé
``achatpublic:<PCSLID>``) et se branche sur :mod:`ao_collecte.profil_metier` et :mod:`ao_collecte.suivi`.
"""
from .plateforme import PLATEFORME_ACHATPUBLIC, PlateformeAchatpublic  # noqa: F401
