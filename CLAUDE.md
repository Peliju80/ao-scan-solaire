# CLAUDE.md — AO-SCAN, édition photovoltaïque

Application locale (Python, FastAPI + Jinja2, SQLite) qui surveille les appels d'offres de marchés publics sur 5
plateformes et retient ceux qui concernent le **photovoltaïque / les panneaux solaires**. Installation et utilisation :
`README.md`. Les règles ci-dessous sont **permanentes**.

## 1. Identifiants et secrets

Les identifiants des plateformes et les secrets de l'application ne doivent **jamais** être :
- écrits dans un fichier versionné (code, documentation, `CLAUDE.md`, JSON de configuration, commentaire) ;
- commités dans Git ;
- affichés dans les journaux (les diagnostics passent par `ao_app/services/redaction.nettoyer()`) ;
- recopiés dans une réponse ou un résumé ;
- visibles sur une capture d'écran non masquée (masquer aussi les e-mails, les jetons, les cookies, le `state` des URL).

Emplacements autorisés : le fichier **`.env`** à la racine, ignoré par Git (modèle sans valeurs : `.env.example`), et le
**coffre** chiffré de l'application (« Mon compte → Mes plateformes », clé `AO_CREDENTIALS_KEY` du `.env`).
`.gitignore` ne contient **aucun motif générique** (`*credentials*`, `*password*`…) : un tel motif ignorerait sans
prévenir un module source (contrôlé par `tests/test_app_contexte_connexion.py`). Avant un commit : `git status` ne doit
lister aucun fichier contenant un secret, ni de base `donnees/`.

## 2. Comptes des plateformes : lecture seule

Une fois connecté à une plateforme, l'application (et Claude, pendant un audit) **ne fait que lire** :
- autorisé : naviguer, faire une recherche **non enregistrée**, lire les résultats, ouvrir une consultation,
  consulter les avis, inspecter les requêtes réseau ;
- interdit sans accord explicite du propriétaire du projet : modifier le profil, l'entreprise, les alertes, les
  recherches sauvegardées ou les notifications ; répondre à un AO, déposer, envoyer un message ou une question ;
  **retirer un DCE** (sur plusieurs plateformes, un retrait enregistre une identification) ; toute action irréversible.
- **En cas de doute sur l'effet d'un bouton : ne pas cliquer, demander.**

Les clients HTTP portent des **listes blanches** d'URL : `ClientMpe` / `prado.py` (Ain, PLACE), `achatpublic/client.py`,
`ClientEmpPrive` (e-marchespublics), `ClientAws`. Ne jamais les contourner. Pour en élargir une (par exemple pour le SSO
d'e-marchespublics), commencer par un audit en lecture seule, le documenter, puis faire valider.

## 3. Profil métier

- Le profil de l'application : `profils/metiers/photovoltaique-solaire.json` (mots-clés, mots forts, départements,
  exclusions ; son champ `commentaire` explique chaque choix et les limites connues).
- **Ne pas inventer de critère.** Un critère non vérifié sur des résultats réels est marqué **`À CONFIRMER`** (dans le
  code, la configuration et la documentation).
- La qualification se fait **par lot** : un AO est retenu s'il a au moins un lot répondable. Chaque lot est évalué seul,
  sans contamination entre lots. « solaire » seul n'est jamais suffisant.
- Aucun délai minimum n'est codé en dur. Aucun LLM ni API d'IA n'est appelé pendant un scan : `ao_app/ia/` est réservé
  et n'est jamais importé par la collecte.
- `tests/fixtures/profils/` contient un profil de **test** plus riche (carrelage) qui exerce toutes les règles du moteur.
  Il n'est pas chargé par l'application : ne pas le déplacer dans `profils/metiers/`.

## 4. Règles de code

- `ao_app/` (application Web) ne modifie pas `ao_collecte/` (moteur) : elle injecte les clients HTTP et utilise les
  options existantes des connecteurs.
- Une campagne exécute les 5 connecteurs l'un après l'autre. Une seule campagne tourne à la fois, et l'arrêt propre
  se fait entre deux plateformes.
- e-marchespublics : au plus **20 pages d'avis par scan** (quota du site, reCAPTCHA au-delà), jamais de contournement ni
  de rotation de session. Les avis relayés « Abonné » (`26-…`) sont exclus et le « Dossier » n'est jamais ouvert.
- AWS Solutions : le jeton Keycloak reste **en mémoire seulement**. Deux recherches séparées (mots, puis CPV), jamais
  combinées, car le serveur les combine en ET.
- PLACE : recherche filtrée, jamais l'énumération des quelque 2 000 consultations.
- Persistance : migrations **additives** versionnées (`ao_app/persistance/`).
- Tests : `python -m unittest discover -s tests -t .` avec `PYTHONPATH=src`. Ils tournent hors ligne, sur des fixtures
  qui sont des pages réelles des plateformes. Tout changement de comportement s'accompagne d'un test. Les dates des jeux
  d'essai sont **relatives** à la date d'exécution (des dates figées font échouer les tests avec le temps).

## 5. Serveur local

`python scripts/appli.py serveur` (ou le raccourci `scripts/lancer_application_locale.ps1`) : http://127.0.0.1:8000.
Le code de `src/` est rechargé automatiquement. Sous Windows, le propriétaire lance le serveur **lui-même**, dans une
console : Claude ne le lance pas en arrière-plan, car sans console le redémarrage automatique n'aboutit pas.

## 6. Structure

```
src/ao_collecte/   moteur : mpe/ (Atexo : Ain, PLACE), achatpublic/, emp/, aws/, connecteurs/, profil_metier.py, suivi/
src/ao_app/        application : config.py, persistance/ (ao.sqlite + central.sqlite), services/ (orchestrateur, catalogue,
                   coffre, entreprises, profils, export_excel, nom_repertoire, rapprochement…), web/ (routes, templates, static)
profils/metiers/   photovoltaique-solaire.json
scripts/           appli.py (serveur + CLI), collecter.py, historique.py, lancer_application_locale.ps1, generer_icones.py
tests/             unittest + fixtures (tests réseau seulement si AO_TEST_RESEAU=1)
DOCUMENTATION/connecteurs/   fonctionnement détaillé de chaque connecteur (rédigé avec le profil de test carrelage)
passenger_wsgi.py  point d'entrée pour un hébergement Passenger (mode AO_APP_LANCEUR=cron + tâche planifiée « appli.py lanceur »)
```

## 7. Points ouverts

- **Connexion e-marchespublics** : depuis fin novembre 2026, le site impose le SSO Dematis. L'ancien formulaire
  `login`/`pwd` a disparu, et la liste blanche refuse le domaine Dematis : l'application passe donc en mode public
  (moins d'AO trouvés sur cette plateforme). À traiter : audit en lecture seule de la connexion SSO, puis adaptation
  de `ao_collecte/emp/prive.py`.
- Profil solaire v1 : les CPV ne sont pas encore utilisés (candidats : 09331200, 09332000, 45261215, **À CONFIRMER**),
  et le cas « solaire thermique » est encore retenu à tort quand « panneaux solaires thermiques » apparaît.
