# Persistance locale et détection des changements (v0.1, 18/09/2026)

Couche indépendante de la plateforme : elle ne connaît que la clé stable `<plateforme>:<id>:<org>` et le dictionnaire normalisé `Consultation.to_dict()` produit par les connecteurs. Base **SQLite** de développement `donnees/ao.sqlite` (dossier `donnees/` et `*.sqlite` ignorés par Git). Lecture seule côté plateformes : cette couche n'émet aucune requête réseau.

## 1. Fichiers

```
src/ao_collecte/suivi/
├── __init__.py
├── base.py        schéma SQLite (6 tables), ouverture/création de la base
├── diff.py        comparaison de deux instantanés → changements champ par champ ; « meilleur état connu »
└── suivi.py       Suivi.enregistrer_scan() : statuts NOUVEAU / IDENTIQUE / MODIFIE / REAPPARU / CLOTURE / DISPARU,
                   versions, changements, observations ; lecture (historique, lister, scans)
scripts/collecter_ain.py   enregistre chaque collecte dans la base (--db, --sans-db) et affiche le bilan
scripts/historique.py      état de la base (scans, consultations retenues par état) ou historique d'une clé
tests/test_suivi.py        11 scénarios simulés (fixtures locales, base en mémoire)
```

## 2. Schéma SQLite

```sql
plateformes   (code PK, nom, base_url)
scans         (id PK, plateforme FK, collecte_le, enregistre_le, rss_genere_le, profil, liste_complete,
               stats_json, erreurs_json, nb_nouveau, nb_identique, nb_modifie, nb_cloture, nb_disparu, nb_reapparu)
consultations (cle PK, plateforme FK, id_plateforme, org, reference, intitule, organisme, date_limite, url_fiche,
               etat ('active'|'cloturee'|'disparue'), etat_depuis, premiere_detection_le, derniere_observation_le,
               version_courante, sources_json, profil_code, profil_correspond, profil_detail_json,
               donnees_json)                       -- dernier instantané complet (« meilleur état connu »)
versions      (id PK, cle FK, version, scan_id FK, observe_le, empreinte, empreinte_fiche, sources_json,
               donnees_json, UNIQUE(cle, version)) -- un instantané complet par changement (v1 = détection)
changements   (id PK, cle FK, scan_id FK, version_avant, version_apres, champ, avant_json, apres_json,
               detail_json, detecte_le)            -- détail champ par champ (lots/CPV : ajoutés / retirés)
observations  (id PK, cle FK, scan_id FK, statut, version, present, actif, detail, observe_le)
                                                   -- statut attribué à chaque scan : trace de vie de l'AO
```

Évolutions génériques du 19/09/2026 (connecteur e-marchespublics, rétrocompatibles) : `Consultation.complement` (dictionnaire libre par plateforme, jamais comparé) ; `Consultation.champs_certains` (champs dont une valeur vide est une information certaine, comparés même vides — EMP : `avis` = lien Rectificatif de la carte) ; `avis` comparé sans exiger la source `fiche` (les listes vides restent ignorées).

Champs suivis pour la détection (`diff.CHAMPS_SUIVIS`) : `date_limite`, `date_publication`, `reference`, `intitule`, `objet`, `procedure`, `procedure_libelle`, `categorie`, `organisme`, `lieux_execution`, `nb_lots`, `lots` (intitulés, avec ajoutés/retirés), `cpv` (ajoutés/retirés), `lots_cpv` (CPV par lot « N:code », dérivé de `lots`, ajoutés/retirés — 18/09, Achatpublic), et — seulement si la fiche a été lue dans les **deux** scans — `taille_rc`, `taille_dce`, `taille_complement`, `nb_questions`, `date_derniere_reponse`, `dce` (archives : nom/taille/date) et `avis` (n°/date/type — un nouvel avis = rectificatif ou attribution). Clé sans `org` acceptée (Achatpublic : `achatpublic:<PCSLID>`, `org` vide). Une consultation dont la fiche publique est explicitement clôturée (`statut = cloturee`) est CLOTURE même sans date limite connue.

## 3. Règles de détection

| Statut | Condition |
|---|---|
| **NOUVEAU** | clé inconnue → version 1. Si la consultation n'est déjà plus active (vue seulement dans le RSS) : créée directement `cloturee` (date limite dépassée) ou `disparue`. |
| **IDENTIQUE** | présente dans la liste active, aucun champ suivi modifié. L'instantané courant est rafraîchi sans nouvelle version. |
| **MODIFIÉ** | au moins un champ suivi a changé → version N+1 + lignes `changements`. |
| **RÉAPPARU** | consultation `cloturee`/`disparue` de nouveau dans la liste active → version N+1 (+ changements éventuels), état `active`. |
| **CLÔTURÉ** | consultation `active` absente de la liste active **et** date limite dépassée à l'heure du scan → fiable. |
| **DISPARU** | absente de la liste active alors que la date limite n'est pas dépassée (ou inconnue) → retrait/annulation possible, à vérifier ; état `disparue`. |

Garde-fous :
- CLÔTURÉ/DISPARU ne sont évalués que si la liste des consultations actives a été lue **sans erreur** (`scans.liste_complete = 1`) — une panne réseau ne clôture rien.
- Un champ **absent** d'un des deux instantanés (source non consultée : fiche ou popup lots non récupérées ce jour-là) n'est jamais compté comme un changement. Corollaire : la *suppression* d'une information côté plateforme n'est pas détectable ; seules les valeurs présentes des deux côtés sont comparées.
- L'instantané stocké est le **meilleur état connu** : un champ non lu lors du dernier scan garde sa dernière valeur connue et les sources se cumulent. Les changements de fiche restent donc détectables même si la fiche n'est pas relue à chaque scan.
- Les consultations « RSS seulement » (présentes dans le flux du matin, absentes de la liste active) sont rafraîchies mais ne comptent pas comme actives ; leur absence de la liste déclenche CLÔTURÉ/DISPARU comme pour les autres.
- `profil_code` = profil métier ayant provoqué la correspondance ; il est conservé même si un scan ultérieur ne correspond plus (`profil_correspond` passe alors à 0).

## 4. Tests (`tests/test_suivi.py`, 11 tests — 30 tests au total dans le projet)

| Test | Scénario | Attendu |
|---|---|---|
| `test_premier_scan_tout_nouveau` | 1er scan (48 AAPC du RSS du 18/09) | 48 NOUVEAU ; 509911 créée `cloturee` ; hors-profil sans `profil_code` |
| `test_scan_identique` | 2e scan identique | 47 IDENTIQUE, 1 seule version, `derniere_observation_le` mise à jour |
| `test_modification_date_limite` | 509921 : 25/09 → 02/10 | MODIFIÉ, changement `date_limite` avant/après, v2, v1 toujours consultable |
| `test_modification_lot` | lot 10 renommé + lot ajouté | MODIFIÉ : `lots` {ajoutés, retirés}, `nb_lots` 14 → 15 |
| `test_nouvelle_consultation` | consultation 999999 ajoutée | NOUVEAU, active, profil correspondant |
| `test_disparition_puis_cloture` | 509925 absente le 19/09 (limite 30/09) ; 509921 absente le 01/10 (limite 25/09) | DISPARU (`disparue`) ; CLÔTURÉ (`cloturee`), observations NOUVEAU→IDENTIQUE→CLOTURE |
| `test_disparition_vue_dans_le_rss_seulement` | cas réel 509911 : active le matin, RSS seulement l'après-midi | CLÔTURÉ, `present=1`, `actif=0` |
| `test_liste_incomplete_ne_cloture_pas` | scan avec erreur de liste | aucune clôture/disparition, `liste_complete=False` |
| `test_reapparition` | 509925 disparue puis de retour avec date reportée | RÉAPPARU avec changement `date_limite`, état `active`, v2 |
| `test_fiche_tailles_et_questions` | fiche lue / non lue / relue avec DCE et questions modifiés | pas de faux changement sans fiche ; `taille_dce` et `nb_questions` détectés |
| `test_comparer_ignore_les_champs_absents` | diff unitaire | champs vides ignorés ; CPV ajoutés détaillés |

Exécution : `PYTHONPATH=src python -m unittest discover -s tests -t .` → 30 tests OK (1 test réseau ignoré sans `AO_TEST_RESEAU=1`).

## 5. Exemple d'historique d'un AO (scénario simulé, fixtures locales)

`python scripts/historique.py ain:509921:ad_374` après 5 scans simulés (NOUVEAU → report de date → lot modifié → absente → de retour) :

```
ain:509921:ad_374 — Marché de construction du centre technique du SERA à AMBERIEU EN BUGEY
  état : active (depuis 2026-10-03T08:00:00+02:00) | date limite : 2026-10-20T12:00:00+02:00
  première détection : 2026-09-18T18:00:00+02:00 | dernière observation : 2026-10-03T08:00:00+02:00
  version courante : 4 | profil : carrelage-faiences-sols-chapes (correspond=1)

Versions :  v1 scan #1 (18/09)  v2 scan #2 (19/09)  v3 scan #3 (20/09)  v4 scan #5 (03/10)

Changements :
  v1→v2 [date_limite] "2026-09-25T12:00:00+02:00" → "2026-10-02T12:00:00+02:00"
  v2→v3 [nb_lots] 14 → 15
  v2→v3 [lots] … | {'ajoutes': ['CHAPES - CARRELAGE - FAIENCE - SOLS COULES', 'SIGNALETIQUE'], 'retires': ['CHAPES - CARRELAGE - FAIENCE']}
  v3→v4 [date_limite] "2026-10-02T12:00:00+02:00" → "2026-10-20T12:00:00+02:00"
  v3→v4 [nb_lots] 15 → 14  /  [lots] {'ajoutes': ['CHAPES - CARRELAGE - FAIENCE'], 'retires': [...]}

Observations :
  scan #1 2026-09-18 : NOUVEAU
  scan #2 2026-09-19 : MODIFIE — date_limite : '2026-09-25T12:00:00+02:00' → '2026-10-02T12:00:00+02:00'
  scan #3 2026-09-20 : MODIFIE — nb_lots : 14 → 15; lots ajoutés : … ; lots retirés : CHAPES - CARRELAGE - FAIENCE
  scan #4 2026-10-01 : DISPARU — absente de la liste active avant la date limite 2026-10-02 — retrait/annulation à vérifier
  scan #5 2026-10-03 : REAPPARU — date_limite : … → '2026-10-20T12:00:00+02:00'; …
```
(Au scan #4, la consultation est DISPARU et non CLÔTURÉ : sa date limite venait d'être reportée au 02/10 ; la règle est correcte.)

## 6. Deux scans réels successifs (Ain, 18/09/2026)

| Scan | Heure | Bilan |
|---|---|---|
| #1 | 18:17:17 | **52 NOUVEAU** (47 actives ; 5 créées `cloturee` : 509897, 509904, 509911, 509914, 509933 — date limite 18/09 12:00 dépassée, vues dans le RSS du matin seulement) |
| #2 | 18:17:49 | **47 IDENTIQUE**, 0 modifié, 0 clôturé, 0 disparu — aucun faux positif |

État de la base : 5 consultations retenues actives (509921, 509925, 509948, 509959, 509929), 1 retenue clôturée (509911). Aucune donnée distante modifiée ; les scénarios de changement ont été joués uniquement sur fixtures locales.

## 7. Accueil de PLACE et des autres plateformes

- La base est **multi-plateformes par construction** : `plateformes.code` + clé `<plateforme>:<id>:<org>` ; aucune colonne spécifique à l'Ain. `Suivi.enregistrer_scan()` prend n'importe quel `ResultatCollecte` (plateforme, consultations normalisées, stats, erreurs).
- Un connecteur PLACE (même moteur MPE) produira les mêmes `Consultation` → **zéro changement** dans `suivi/`. La notion de « liste active » sera alors le résultat de la recherche filtrée (ou de la recherche sauvegardée) au lieu de `AllCons` ; `liste_complete` reflétera la lecture complète de toutes les pages de résultats.
- Plateformes non MPE (Achatpublic, e-marchespublics, Marchés Sécurisés, Centrale, EU Supply, AWS) : il suffit que leur connecteur remplisse le même modèle (`Consultation`, clé stable, `statut` en_ligne/rss_seulement, `sources`) ; les champs non fournis restent `None` et sont simplement ignorés par la détection. Des indicateurs propres (ex. `dce-vN.zip` sur Achatpublic, « a modifié le DCE » sur EU Supply) pourront être ajoutés comme champs suivis supplémentaires dans `CHAMPS_SUIVIS`.
- Le **dédoublonnage inter-plateformes** (même marché publié sur PLACE et sur l'Ain, ou relayé par la Centrale) n'est pas dans cette couche : chaque plateforme garde sa clé ; un rapprochement (référence acheteur + date limite + acheteur) pourra être ajouté au-dessus sans modifier le schéma.

## 8. Limitations

1. Base SQLite de développement, un seul écrivain ; pas de migration de schéma automatisée (le schéma est créé s'il n'existe pas).
2. La suppression d'une information (ex. complément retiré) n'est pas détectée (règle « champ absent = non comparé »).
3. « DISPARU » signale une absence avant échéance sans en connaître la cause (annulation, retrait, déclaration sans suite, indisponibilité partielle de la liste) → à vérifier manuellement ; un retour est géré (RÉAPPARU).
4. Les rectificatifs ne sont connus qu'à travers leurs effets (date, lots, tailles, questions) : MPE n'expose pas de marqueur explicite en public.
5. Pas de planification ni de notification : un scan = une exécution manuelle de `scripts/collecter_ain.py`.
