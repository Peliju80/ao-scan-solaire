# Connecteur AWS Solutions — brique de collecte (v0.1, 19/09/2026) — **VALIDÉ par le propriétaire le 19/09/2026**

Décisions finales du 19/09/2026 : profil métier global **inchangé** ; **45432100 reste uniquement en présélection serveur AWS** (2 consultations
le portaient, toutes deux déjà découvertes par les mots, 0 découverte exclusive) — la mesure `stats.mesure_45432100` est conservée pour
suivre son utilité aux prochains scans ; captures originales de l'audit conservées localement, la documentation ne référence que les
copies masquées (`DOCUMENTATION/audit/AWS/captures/*_masque.png`).

Périmètre : collecte d'**AWS Solutions** (`awsolutions.fr`, groupe Achat Solutions) via l'**API JSON de recherche authentifiée**
(`POST /apiSelenee/apiSearch/searchConsultations`, jeton Bearer Keycloak) et les **pages d'avis publiques** (`www.marches-publics.info`,
`loire.marches-publics.info`, `ledauphine.marchespublics-eurolegales.com`). **Lecture seule absolue** : le compte AWS ne sert qu'à
obtenir le jeton ; aucune donnée du compte n'est lue ni modifiée (profil, entreprise, abonnements, notifications, consultations
enregistrées, alertes, favoris, correspondance) ; recherches **temporaires** uniquement ; jamais RC, DCE, question, dépôt, candidature,
canal de discussion. Architecture et décisions validées par le propriétaire le 19/09/2026 (`DOCUMENTATION/audit/AWS/aws-audit-technique.md`).
Critères métier = **profil interne** `profils/metiers/carrelage-faiences-sols-chapes.json` (v2, **inchangé**).

Le scan n'utilise que du code classique : HTTP (`requests`) + parsing (bibliothèque standard) + règles locales + fuzzy local
(Damerau-Levenshtein) + SQLite. **Aucun LLM, aucune API d'IA.** Aucun CAPTCHA rencontré (connexion, recherche, avis) ; le CAPTCHA
du retrait de DCE est hors périmètre et jamais sollicité.

## 1. Fichiers

```
src/ao_collecte/
├── aws/                          NOUVEAU paquet, indépendant de mpe/, achatpublic/ et emp/ (application React + API REST)
│   ├── plateforme.py             PlateformeAws : base_url, realm selenee / client selenee-web, politesse 1,5 s, 50 par page, région 84, Travaux,
│   │                             5 codes CPV serveur, clé aws:<referenceAWS>, IDM
│   ├── auth.py                   AuthKeycloak : grant password → jeton Bearer EN MÉMOIRE (refresh avant expiration, reconnexion si refresh expiré),
│   │                             identifiants lus dans l'environnement / .env au moment de la connexion, masquer(), ErreurAuthentification
│   ├── client.py                 ClientAws : liste blanche (POST token, POST searchConsultations, GET pages d'avis /Annonces/*.htm et
│   │                             /avis/index.cfm?fuseaction=pub.affPublication), liste noire (79 routes d'écriture + retrait/DCE/RC/question/dépôt…),
│   │                             CAPTCHA → CaptchaRencontre, 1 rejeu sur 401 après renouvellement du jeton
│   ├── recherche.py              CriteresAws, mots_serveur(profil), criteres_mots() / criteres_cpv() / criteres_reference(), corps() (refuse mots + must_CPV
│   │                             ensemble), RechercheAws (pagination par totalPages, union dédoublonnée avec provenance, lecture unitaire)
│   ├── parse_liste.py            élément JSON → ElementAws (identifiant, uuid, référence, titre, acheteur, dates UTC→Paris, rectifie, annule, lots,
│   │                             URL de l'avis ; RC/DCE/Corres/Demat conservées comme métadonnées), signature_liste(), normaliser_libelle()
│   ├── parse_avis.py             page d'avis HTML → AvisAws : objet, référence, type, procédure, lieu principal (NUTS), durée, description, CPV
│   │                             principal, lots (numéro, intitulé, description, lieu, CPV, estimation), remise des offres, envoi, rectificatifs
│   │                             « Au lieu de / Lire » (div#RectifGenere), liste des versions (<select name="rect">), url_versions()
│   ├── dates.py, lieux.py        « 2026-09-29T14:00:00 » (UTC) → « 2026-09-29T16:00:00+02:00 » ; « 29/09/26 à 16h00 » ; NUTS FRKxx / libellé / code postal
│   └── collecte.py               CollecteurAws + OptionsAws → ResultatCollecte (même structure que les 4 autres connecteurs)
├── connecteurs/aws.py            PLATEFORME_AWS, collecter_aws(), options_aws(), etat_precedent_depuis_suivi(), cles_actives_depuis_suivi()
profils/plateformes/aws.json      documentation de la configuration (nouveau)
scripts/collecter.py              `collecter.py aws [--sans-avis]` ; bilan AWS (recherches, union, avis, niveaux, mesure 45432100, requêtes) (modifié : branche ajoutée)
tests/test_aws.py                 47 tests hors ligne (nouveau) ; tests/test_reel_aws.py (réseau, AO_TEST_RESEAU=1 : jeton + 1 page, aucun avis)
tests/fixtures/aws/               réponses réelles des 2 recherches AURA × Travaux du 19/09 (63 + 34, traces de compte retirées), 5 avis masqués, jeton SYNTHÉTIQUE
.env.example                      commentaire AWS mis à jour (noms de variables inchangés)
```

Aucune table SQLite spécifique : `suivi/` reste générique (clé `aws:<referenceAWS>`, `org` vide). `mpe/`, `achatpublic/`, `emp/`,
`profil_metier.py`, `suivi/` : **aucune modification**. Ain, PLACE, Achatpublic, e-marchespublics : comportement inchangé (les 142
tests existants sont inchangés et verts ; total 190 tests, 6 réseau ignorés sans `AO_TEST_RESEAU=1`).

## 2. Authentification

- `POST https://awsolutions.fr/auth/realms/selenee/protocol/openid-connect/token` — `grant_type=password`, `client_id=selenee-web`,
  identifiants `AWS_SOLUTIONS_LOGIN` / `AWS_SOLUTIONS_PASSWORD` lus **au moment de la connexion** dans l'environnement, complété par le
  fichier `.env` de la racine (ignoré par Git) sans écraser l'environnement. Jamais dans le code, les journaux, les tests, les fixtures.
- Jeton d'accès ~300 s, `refresh_token` ~1 800 s, **en mémoire seulement** (aucun fichier, aucun cookie) ; `AuthKeycloak.jeton()` réutilise
  le jeton tant qu'il est valide (marge 30 s), sinon `refresh_token`, sinon reconnexion par mot de passe ; un 401 en cours de scan
  force un renouvellement et un seul rejeu. À la fin du scan, `oublier()` efface les jetons.
- `ErreurAuthentification` explicite (identifiants absents, refus Keycloak avec code/erreur masqués, réponse inattendue) : le scan
  s'arrête proprement (`stats.authentification = "KO"`, erreur préfixée `liste` → le suivi ne clôture rien).

## 3. Fonctionnement exact d'un scan

```
1. jeton Keycloak                                                     1 requête
2. recherche A — mots métier : objet + detailsLots + refAcheteur + referenceAWS = ["carrelage", "faience", "sols", "chape"]
   (dérivés du profil interne : forme normalisée, singulier pour les mots longs, « sols » conservé — jamais « sol »), domaine Travaux,
   localisation_pays FR + localisation_region 84 (lieux d'exécution = 12 départements), minDateExp = maxDatePub = maintenant
   → toutes les pages (50 par page, totalPages lu)                    2 pages (63 résultats le 19/09)
3. recherche B — must_CPV [45430000, 45431000, 45262321, 44112200, 45432100] (codes exacts, OU serveur, CPV principal + lots), mêmes
   critères communs, sortBy datePub                                   1 page (34 résultats)
   → mots et must_CPV ne sont JAMAIS dans la même requête (ET côté serveur) — garde-fou dans corps() + test dédié
4. union dédoublonnée par referenceAWS (uuid conservé) avec provenance mots / cpv / les_deux   65 candidats (32 doublons)
5. Consultation par candidat depuis la liste + signature de liste (dateExp, objet, refAcheteur, lots, rectifie, annule) ;
   si le suivi connaît la consultation avec la même signature et un avis déjà lu → détail repris SANS réouverture
6. vérification unitaire des actives connues absentes des recherches : criteres = {referenceAWS: [ref]} sans dates
   → clôturée (date) / annulée (annule) / toujours en ligne ; inconnue du serveur → DISPARU (suivi)       1 requête par absente
7. avis publics (GET sans jeton) pour les candidats NOUVEAUX, à signature de liste MODIFIÉE ou jamais lus :
   /Annonces/<ref>.htm ou /avis/index.cfm?fuseaction=pub.affPublication… ; si la page n'est qu'un RECTIFICATIF (sans lots) :
   liste des versions (<select name="rect">, ou /avis/index.cfm?…&refPub=<ref> sur l'hôte www) → avis rectifié consolidé (+1 ou +2 GET)
8. ProfilMetier v2 inchangé (recherche_serveur=True), niveau, provenance, mesure 45432100
9. empreintes → suivi SQLite générique (NOUVEAU / IDENTIQUE / MODIFIE / REAPPARU / CLOTURE / DISPARU)
```

Champs pris dans la **liste** : `referenceAWS` (id), `uuid`, `refAcheteur` (référence), `objet` (titre), `acheteurNom`, `datePub`,
`dateExp` (UTC → Europe/Paris ; capture AWS-2 : 14:00 UTC = « 29/09/2026 à 16h00 »), `rectifie`, `annule`, `lots[] numero/libelle`,
`urlAnnonce`, `urlRC` / `urlDCE` / `urlCorres` / `urlDemat` (métadonnées `complement.urls`, **jamais appelées**), `diffusion`. Le bloc
`fournisseurs` (trace des retraits de l'entreprise du compte) n'est pas lu.

Champs pris dans l'**avis** : description (→ `objet`), référence, acheteur, type de marché (→ `categorie`), mode (→ `procedure_libelle`),
lieu d'exécution principal (NUTS `FRK26 - Rhône`, libellé ou adresse → `lieux_execution`), CPV principal (→ `cpv`), lots complets
(numéro, intitulé, description, lieu, CPV, estimation), « Remise des offres » (`complement.date_limite_avis` ; la **liste** reste la
référence pour `date_limite`, plus fraîche après rectificatif), « Envoi le … à la publication », rectificatifs (`complement.rectificatifs`
= date + rubriques « au_lieu_de / lire »), critères d'attribution (`complement.champs_avis`).

## 4. Niveaux de qualification, provenance, mesure 45432100

- `profil.niveau` : `confirme` (mot ou CPV du profil trouvé localement), `non_confirme` (avis lu, rien de local — **conservé**, jamais
  rejeté automatiquement : critère `recherche_serveur`), `candidat_incomplet` (avis non lu : erreur, CAPTCHA, page vide).
- `profil.match_source` : `recherche_mot` | `recherche_cpv` | `les_deux` (provenance serveur), puis `titre`, `objet`, `lot`,
  `cpv_consultation`, `cpv_lot`, `fuzzy` ; `profil.decouverte` ; `profil.mots_serveur`.
- **45432100** (« Travaux de pose de revêtements de sols ») = code de **présélection serveur seulement** ; `profil.cpv_45432100`
  (présent dans les CPV lus), `profil.uniquement_cpv_45432100` (découvert par la recherche CPV seule, sans autre code serveur),
  `stats.mesure_45432100` = {résultats contenant, déjà par mots, uniquement CPV, pertinents (mots carrelage / faïence / chape dans les
  lots), bruit probable}. Le profil métier global n'est **pas** modifié (le préfixe `4543*` du profil couvre déjà 45432100 localement).

## 5. Rectificatifs, annulations, modifications

- **Rectificatif** : `rectifie` (liste) → `avis = [{numero: "RECT-<date>", type: "Rectificatif", date, rectificatif: true}]` ; les blocs
  « AVIS RECTIFICATIF DU … » lus dans l'avis ajoutent leurs dates ; `champs_certains = ["avis"]` (une liste vide est une information).
  Nouveau rectificatif → `MODIFIE` (« avis ajouté(s) ») ; sa signature de liste change → l'avis est relu (détail « Au lieu de / Lire »).
- **Annulation** : `annule` (liste ou vérification unitaire) → `avis` reçoit `{type: "Annulation", date}`, `statut = "cloturee"` →
  `MODIFIE` (avis ajouté) puis `CLOTURE` par le suivi générique (jamais une disparition silencieuse).
- **Modifications sans réouverture** : date limite, titre, référence, libellés / nombre de lots (liste) ; **avec réouverture** (signature
  modifiée) : CPV, lieux, descriptions, procédure. Une donnée non relue n'est jamais interprétée comme supprimée (meilleur état connu
  repris ; ré-analyse hors ligne des lieux quand le parseur s'améliore).
- **Empreinte** (`champs_empreinte()`) : date limite, intitulé, objet, procédure, catégorie, nb_lots, lots, CPV, lieux, `lots_cpv`.
- **Normalisation** : tirets typographiques (« – », « — ») → « - » dans titres et libellés de lots (la liste et l'avis diffèrent
  parfois sur ce seul point) ; espaces normalisés.

## 6. Scans réels du 19/09/2026 (lecture seule)

| Scan | Requêtes | Durée | Résultat |
|---|---|---|---|
| #13 bootstrap | **71** (1 jeton + 3 recherches + 67 avis) | **114 s** | 65 NOUVEAU ; mots 63 (2 pages) + CPV 34 (1 page) = 97 bruts → union 65 (32 doublons ; découverte mots 31 / CPV 2 / les deux 32) ; 65 avis lus (+2 versions consolidées) ; 622 lots dont 508 avec CPV ; 63 confirmés, 2 non confirmés, 0 incomplet ; 64 retenues (10 sols seulement, 1 fuzzy) ; 6 rectifiées ; 0 annulée |
| #14 | 13 | 19,7 s | 63 IDENTIQUE, 2 MODIFIE (3 avis « rectificatif seul » relus via la liste des versions — correctif) |
| #15 | 18 | 28,1 s | 59 IDENTIQUE, 6 MODIFIE (transition unique : normalisation des tirets, rectificatifs repris) |
| **#16** | **4** (1 jeton + 3 recherches) | **5,2 s** | **65 IDENTIQUE, 0 avis ouvert** — régime courant |

Cas de contrôle **DMOSP_IS_Villefranche_LP** (`aws:MPI-1859852`) : trouvé par les **deux** recherches (mots via le lot 11, CPV via
45432100 / 45430000) alors que le titre ne contient aucun mot métier ; 13 lots, lot 11 « Chapes - Carrelages - faïences » CPV 45432100,
lieu 69, remise 29/09/2026 16h00, rectificatif du 16/09/2026 (« Visite obligatoire : Oui » → « Non ») ; `confirme`, zone `certaine`,
mots carrelage / faïences / chapes, sources `les_deux`, `lot`, `cpv_lot`.

Mesure **45432100** : 2 consultations sur 65 portent ce code (DMOSP lot 11 « Chapes - Carrelages - faïences » ; MPI-1846826 lot
« Revêtements de sol »), **toutes deux déjà trouvées par les mots** ; **0 découverte uniquement grâce à 45432100** ; les 2 découvertes
« CPV seulement » (MPI-1867686 revêtement résine, MPI-1877124 revêtements intérieurs 45430000) ne doivent rien à 45432100.

Zones : 58 certaines, 6 inconnues (lieu principal absent de l'avis ou sans code postal — conservées, signalées), 1 hors zone
(MPI-1868861, Lozère : trouvée par la région 84 côté serveur mais exécutée en 48 → rejetée localement, comme sur les autres plateformes).
Hôtes des avis : www.marches-publics.info 56, ledauphine 5, loire 4. Aucune erreur, aucun CAPTCHA, aucun refresh nécessaire
(scan < 5 min).

## 7. Limitations connues

- Modifications de **DCE**, réponses aux questions, correspondance : derrière le retrait identifié (CAPTCHA) → non détectables ; phase ultérieure.
- Lieu d'exécution absent de la liste : qualification géographique après lecture de l'avis ; 6 avis sans lieu exploitable (zone `inconnue`).
- CPV serveur exacts seulement (pas de préfixe) : la préselection CPV ne couvre que les 5 codes ; le filtre local (préfixes) complète.
- Descriptions de lots non indexées par le serveur : un mot métier présent uniquement dans une description ne remonte pas (filtre local
  seulement sur les candidats).
- « sols » : 8 consultations retenues uniquement par « sols » (dépollution des sols, sols souples, résine, photovoltaïque au sol…) —
  bruit connu, marqué `SOLS SEULEMENT`, décision globale en attente.
- Consultation toujours en ligne mais sortie des recherches (lots modifiés…) : suivie par vérification unitaire (1 requête par scan)
  jusqu'à sa clôture.
- Captures d'audit `DOCUMENTATION/audit/AWS/AWS-1/6/7/8.png` : originaux avec données du compte (conservés sur demande) ; versions
  masquées dans `DOCUMENTATION/audit/AWS/captures/*_masque.png` — seules ces dernières sont référencées par la documentation.
