# AO-SCAN — édition photovoltaïque

Application locale qui surveille les appels d'offres de marchés publics sur 5 plateformes et ne garde que ceux qui
concernent le **photovoltaïque / les panneaux solaires** en Auvergne-Rhône-Alpes.

Plateformes couvertes : Marchés publics de l'Ain, PLACE (marches-publics.gouv.fr), Achatpublic, e-marchespublics,
AWS Solutions. Un clic sur **[LANCER LA RECHERCHE]** interroge les 5 plateformes à la suite, puis affiche les AO
retenus, les nouveaux, les modifiés et les clôturés. Vous pouvez aussi les marquer (N/A, À répondre, Déposé, Téléchargé),
les annoter et les exporter vers Excel.

Il s'agit d'une copie de départ, indépendante de l'instance d'origine : vous pouvez la modifier librement.

---

## 1. Installation (Windows)

### Ce qu'il faut avant de commencer

- **Python 3.11 ou plus récent** (3.11 à 3.13) : https://www.python.org/downloads/ — pendant l'installation, cocher
  **« Add python.exe to PATH »**.
- **Git** : https://git-scm.com/download/win
- (conseillé) **VS Code** avec l'extension **Claude Code**, pour faire évoluer le projet.

### Étape 1 — Récupérer le projet

Dans une console PowerShell, placez-vous dans le dossier où vous voulez ranger le projet, puis :

```powershell
git clone https://github.com/Peliju80/ao-scan-solaire.git
cd ao-scan-solaire
```

> Pour en faire **votre** projet (votre propre dépôt GitHub) : créez un dépôt vide sur votre compte GitHub, puis
> `git remote set-url origin https://github.com/<votre-compte>/<votre-depot>.git` et `git push -u origin main`.

### Étape 2 — Créer l'environnement Python et installer les dépendances

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt -r requirements-web.txt
```

> Si PowerShell refuse `Activate.ps1` (« l'exécution de scripts est désactivée »), lancez une fois
> `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, puis recommencez.

### Étape 3 — Créer le fichier `.env` (secrets locaux)

```powershell
copy .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(48))"
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Ouvrez `.env` dans un éditeur et collez :
- la première valeur affichée après `AO_APP_SECRET=` ;
- la seconde après `AO_CREDENTIALS_KEY=`.

Le fichier `.env` reste sur votre PC : il est exclu de Git. Ne le partagez pas, et ne le mettez pas sur un cloud.

### Étape 4 — Créer votre entreprise et votre compte

```powershell
$env:PYTHONPATH = "src"
python scripts/appli.py entreprise creer "Nom de votre entreprise"
python scripts/appli.py utilisateur creer votre@email.fr --entreprise 1 --role admin_site
```

Le mot de passe est demandé dans la console (8 caractères minimum, il ne s'affiche pas pendant la frappe).

### Étape 5 — Lancer l'application

```powershell
python scripts/appli.py serveur
```

Ouvrez ensuite http://127.0.0.1:8000/ dans le navigateur, puis connectez-vous avec l'e-mail et le mot de passe de l'étape 4.
Pour arrêter le serveur, faites **Ctrl+C** dans la console.

Le serveur surveille le code de `src/` et redémarre tout seul à chaque modification : un simple rafraîchissement de la
page suffit pendant que vous développez.

**Raccourci Bureau (facultatif).** Créez un raccourci Windows dont la cible est :

```
powershell -NoProfile -ExecutionPolicy Bypass -File "C:\chemin\vers\ao-scan-solaire\scripts\lancer_application_locale.ps1"
```

et prenez l'icône `assets\windows\ao-scan.ico`. Le raccourci démarre le serveur dans sa propre fenêtre et ouvre le navigateur.

### Étape 6 — Comptes des plateformes (facultatif)

Dans l'application : **Mon compte → Mes plateformes**.
- **AWS Solutions** : sans compte, cette plateforme est ignorée. Avec un compte, la recherche se fait par l'API
  du site.
- **e-marchespublics** : sans compte, la recherche publique suffit. Avec un compte, l'application lit aussi les
  « Alertes reçues ». ⚠️ **Limite connue** : depuis fin novembre 2026, e-marchespublics impose une connexion par SSO
  (Dematis) que le connecteur ne gère pas encore. La connexion échoue et l'application repasse en mode public.
  C'est un bon premier chantier.

Les identifiants sont chiffrés dans la base locale avec `AO_CREDENTIALS_KEY`, et ils ne sont jamais réaffichés.
Le bouton **« Tester la connexion »** vérifie seulement l'authentification.

Ain, PLACE et Achatpublic fonctionnent sans compte.

---

## 2. Utilisation

- **[LANCER LA RECHERCHE]** : une campagne interroge les 5 plateformes l'une après l'autre (il faut compter plusieurs
  minutes). Une seule campagne tourne à la fois. Le bouton **« Arrêter après la plateforme en cours »** permet de l'interrompre proprement.
- **Onglets** : Actifs, Nouveaux, Modifiés, À répondre, Déposés, Téléchargés, N/A, Marchés uniques, Tous.
- **Fiche d'un AO** : lots, dates, lien vers la plateforme, raison pour laquelle l'AO est retenu, note et couleur,
  et un « nom du répertoire » à copier pour ranger le dossier.
- **Export Excel** : il reprend exactement la vue affichée.

Les données restent sur le PC : `donnees/ao.sqlite` (AO, campagnes, décisions) et `donnees/central.sqlite`
(entreprise, comptes, coffre). Pour en faire une sauvegarde : `python scripts/appli.py sauvegarder`.

### Le profil métier

Le fichier [`profils/metiers/photovoltaique-solaire.json`](profils/metiers/photovoltaique-solaire.json) décide de ce
qui est cherché et retenu :
- `mots_cles` (« solaire », « photovoltaïque ») : servent à la découverte, côté plateformes et en local (intitulé,
  objet, intitulés des lots) ;
- `mots_forts` (« photovoltaïque », « panneau(x) solaire(s) ») : un lot est **retenu** s'il en nomme un dans son
  intitulé ; « solaire » seul ne suffit jamais (protections solaires, chauffe-eau solaire…) ;
- `departements` : les 12 départements d'Auvergne-Rhône-Alpes ;
- `exclusions` : « accord-cadre » dans l'intitulé ou l'objet → jamais retenu ;
- `cpv`, `cpv_forts`, `aws_cpv_serveur`, `hors_scope` : vides dans cette version, à compléter.

Le champ `commentaire` du fichier explique chaque choix, et les limites connues (le solaire thermique, par exemple).
Après toute modification, relancer les tests.

---

## 3. Ligne de commande

```powershell
$env:PYTHONPATH = "src"
python scripts/appli.py --help                       # toutes les commandes
python scripts/appli.py campagne                     # campagne depuis la console (identifiants lus dans .env)
python scripts/collecter.py ain                      # une seule plateforme : ain | place | achatpublic | emp | aws
python scripts/historique.py                         # état de la base de suivi
python -m unittest discover -s tests -t .            # tests hors ligne (environ 550, 2 minutes)
```

Les tests n'ont pas besoin du réseau. Les tests « réels » (`tests/test_reel_*.py`) ne tournent qu'avec
`$env:AO_TEST_RESEAU = "1"`.

---

## 4. Organisation du code

```
src/ao_collecte/     moteur de collecte (sans interface)
  mpe/               moteur commun aux plateformes Atexo MPE (Ain, PLACE)
  achatpublic/ emp/ aws/   un paquet par plateforme (client HTTP à liste blanche, parseurs)
  connecteurs/       un connecteur par plateforme → modèle commun Consultation / Lot
  profil_metier.py   qualification métier (par lot)
  suivi/             base SQLite de suivi + détection des changements
src/ao_app/          application Web (FastAPI + Jinja2) : config, persistance, services, web/
profils/metiers/     profil métier (JSON)
scripts/             appli.py (serveur, CLI), collecter.py, lancement Windows
tests/               tests unittest + fixtures (pages réelles des plateformes, données publiques)
DOCUMENTATION/connecteurs/   fonctionnement détaillé de chaque connecteur
```

Les tests utilisent un second profil, plus complet (carrelage, dans `tests/fixtures/profils/`), qui couvre toutes
les règles du moteur. Ce profil n'est pas chargé par l'application.

Les règles de travail pour Claude Code sont dans [`CLAUDE.md`](CLAUDE.md).
