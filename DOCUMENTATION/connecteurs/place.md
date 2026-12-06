# Connecteur PLACE — brique de collecte (v0.2, 18/09/2026) — **VALIDÉ par le propriétaire le 18/09/2026**

Périmètre : **collecte publique, lecture seule**, sans identifiant, sans retrait de DCE, sans recherche sauvegardée (recherche **temporaire** uniquement), sans interface. Basé sur `DOCUMENTATION/audit/place/place-audit-technique.md` (18/09/2026) et sur le moteur commun `src/ao_collecte/mpe/` déjà validé sur l'Ain. Critères métier = **profil interne** `profils/metiers/carrelage-faiences-sols-chapes.json` (v2), indépendant des recherches sauvegardées Ain 952 et PLACE 754423 (références seulement).

## 1. Fichiers créés / modifiés

```
src/ao_collecte/
├── profil_metier.py                 v2 : mots-clés OU CPV, descriptions de lots, zone certaine/possible/inconnue (modifié)
├── mpe/
│   ├── recherche.py                 CriteresRecherche → valeurs du formulaire « lancerRecherche » (nouveau)
│   ├── lieux_execution.json         référentiel département → id interne MPE (96 départements, relevé sur PLACE ; identique Ain) (nouveau)
│   ├── collecte.py                  mode « recherche » + popups des candidates + vérification unitaire + statistiques (modifié)
│   ├── modele.py                    url_liste_unitaire() (modifié)
│   ├── dates.py                     écart n° 1 : mois « Fév. » / « Avril » (modifié)
│   ├── parse_lots.py                écart n° 3 : CPV secondaires concaténés par « ; » (modifié)
│   ├── parse_fiche.py               écart n° 2 : « Entité d'Achat » ; écart n° 5 : « FRANCE » → FR (modifié)
│   ├── parse_liste.py               écart n° 5 : « FRANCE » → FR (modifié)
│   └── prado.py                     écart n° 4 : case cochée sans value → « on » ; garde-fou renforcé (modifié)
└── connecteurs/place.py             PLATEFORME_PLACE, collecter_place(), criteres_depuis_profil(), options_place() (nouveau)
profils/plateformes/place.json       documentation de la configuration (nouveau)
profils/metiers/carrelage-faiences-sols-chapes.json   profil pilote v2 (modifié)
scripts/collecter.py                 script générique `collecter.py ain|place` (nouveau) ; collecter_ain.py = raccourci (modifié)
tests/test_place.py                  28 tests hors ligne (nouveau) ; tests/test_reel_place.py (réseau, AO_TEST_RESEAU=1)
tests/fixtures/place/                8 échantillons de l'audit (PRADO_PAGESTATE masqué, aucune donnée personnelle)
```

Aucune table SQLite spécifique : `suivi/` est inchangé (clé `place:<id>:<org>`).

## 2. Corrections du moteur commun (écarts de l'audit PLACE)

| # | Problème | Correction (minimale) | Test | Effet Ain |
|---|---|---|---|---|
| 1 | `dates._MOIS` ignorait « Fév. » et « Avril » → 20 lignes sur 20 de `AllCons` PLACE sans date en février/avril | ajout `"fév": 2, "avril": 4` | `test_ecart1_*` : 20/20 lignes datées | corrige aussi l'Ain (dates de février/avril) |
| 2 | fiche PLACE : « Entité d'Achat : … » au lieu de « Service : … » → `entite_publique`/`service` vides | libellé accepté après « Entité publique » ; nouveau champ `Fiche.entite_achat`, repris dans `Consultation.entite_achat` | `test_ecart2_*` (PLACE + fixture Ain inchangée) | aucun |
| 3 | `parser_lots` ne lisait que le premier CPV d'un span « 45410000;45432111;45442100 » | lecture de tous les codes de chaque span | `test_ecart3_*` : 3024629 (8 codes), 3038274 (15), Ain 509921 lot 3 (4 au lieu de 2) | l'Ain lit désormais tous les CPV secondaires (fixture 509921) — indispensable au critère CPV |
| 4 | `prado.champs_formulaire` envoyait `""` pour une case cochée sans attribut `value` | valeur `on` (comportement navigateur) | `test_ecart4_*` | aucun observé (pas de telle case sur l'Ain) |
| 5 | « FRANCE » seul (liste, fiche) → `lieux_execution = []` ; RSS = `FR` | `["FR"]` quand aucun code n'est présent | `test_ecart5_*` | aucun |
| — | garde-fou : le corps d'un postback ne doit jamais porter `sauvegardeRecherche` / `sauvegardeAlerte` / `rechercheName` renseigné | contrôle final dans `prado.charge_postback` + `rechercheName` ajouté aux motifs interdits | `test_garde_fou_*` | renforcement |

Tous les tests Ain/SQLite existants passent sans modification (30 → 58 tests, 1 test réseau ignoré par défaut).

## 3. Fonctionnement exact du connecteur PLACE (mode « recherche filtrée »)

```
1. GET rssTr.xml (Travaux, 531 items → 513 AAPC)         1 requête   base quotidienne (06:33) : titre, objet, dates, acheteur, CPV, intitulés de lots
2. GET formulaire searchAnnCons + POST lancerRecherche    2 requêtes  recherche TEMPORAIRE : mots-clés « carrelage faiences sols chapes » (OU, floue,
   (+ 1 POST par page de 20 au-delà de 20 résultats)                  cherche aussi les descriptions de lots côté serveur), categorie=1 Travaux,
                                                                      annonceType=3, 12 départements AURA (ids MPE), fenêtres de dates VIDES
   → fusion par clé place:<id>:<org> ; statut en_ligne pour les lignes serveur ; date limite fraîche
3. popup lots  (a) alloties sans lots connus (publiées après le RSS)          1 GET / consultation
               (b) CANDIDATES du profil : Travaux + zone ≠ hors_zone + alloties   → descriptions + CPV par lot (50 le 18/09)
4. filtre métier local (profil v2) : mots-clés OU CPV ; catégorie ; zone. Les lignes serveur sont retenues d'office (critère « recherche_serveur » tracé)
5. vérification unitaire GET AllCons&id=<id>&orgAcronyme=<org>   1 GET / consultation   pour : retenues hors résultats serveur (CPV, « FR »,
   lieux inconnus…) + clés actives connues du suivi absentes du scan  → en_ligne + date limite fraîche, ou « plus en ligne »
6. fiche des retenues (tailles RC/DCE/complément, nb questions, CPV, entité d'achat)   1 GET / retenue — jamais de retrait
7. empreintes ; seules les retenues (+ clés vérifiées) sont conservées ; « examinees » = tout le périmètre RSS + serveur
```

- **Jamais `AllCons` complet** (2 083 consultations, 105 pages) : la seule URL `AllCons` utilisée est la forme unitaire `&id=…`. Test : `ClientSimulePlace` lève une erreur sur toute énumération.
- **Aucune écriture** : `ClientMpe` (liste blanche d'URLs), `prado` (bouton `lancerRecherche` seul autorisé, champs de sauvegarde vides), cases « sauvegarder / alerte » décochées (vérifié dans le corps du POST par les tests).
- Les CPV du profil **ne sont pas envoyés au serveur** (champ CPV du formulaire non testé) : ils sont appliqués localement sur les CPV des lots (popup) et de la consultation (RSS/fiche).
- `entite_achat` = acheteur réel (« MININT / SGAMI / SGAMI OUEST … ») ; `organisme` = ministère.

## 4. Profil métier v2 (`profils/metiers/carrelage-faiences-sols-chapes.json`)

| Clé | Valeur pilote | Sens |
|---|---|---|
| `mots_cles` | carrelage, faïences, sols, chapes | floue : singulier/pluriel, accents, casse ; mot entier |
| `champs` | intitule, objet, lots, lots.description | descriptions de lots après popup |
| `cpv` / `cpv_cible` | 45430000, 45431000, 45262321, 44112200 / lots + consultation | préfixes arborescence 4543*, 45431*, 45262321, 441122* |
| `combinaison` | OU | **mot-clé OU CPV** — aucun CPV obligatoire |
| `categorie` / `departements` | Travaux / 12 dép. AURA (avec 15 Cantal) | |
| `zone_nationale` | possible | « FR » conservé et signalé ; jamais rejeté en silence |

Résultat par consultation (`profil`) : `correspond`, `criteres` (`mots_cles`, `cpv`, `recherche_serveur`), `mots_trouves`, `cpv_trouves` (`code`, `criteres` du profil touchés, `source` = « lot N » / « consultation »), `lots_correspondants`, `zone` (`certaine` / `possible` / `inconnue` / `hors_zone`), `detail_lots_connu`, `raisons_rejet`. Stocké tel quel dans SQLite (`profil_detail_json`).

Aucun délai, aucune date dans le profil : `date_limite` est normalisée (ISO 8601 Europe/Paris) ; le délai minimum sera un paramètre ponctuel de l'interface.

## 5. Collecte réelle PLACE (18/09/2026, 19:35 puis 19:40 — deux scans)

| Indicateur | Valeur |
|---|---|
| Consultations examinées | **514** (513 AAPC Travaux du RSS + 1 publiée après le RSS, 3069284) |
| Résultats de la recherche temporaire serveur | 10 (identiques à l'audit) |
| Popups lots | 1 + **50** candidates (Travaux, zone certaine/possible/inconnue, alloties) |
| Vérifications unitaires | 16 → 14 en ligne, 2 « plus en ligne » (3017059, 3044909 : date limite 18/09 dépassée → créées **clôturées**) — confirme que `AllCons&id=` répond 0 pour une consultation clôturée ([HYP] → [OBS]) |
| **Retenues** | **26** (24 en ligne + 2 clôturées) |
| Retenues par mots-clés | 26 (dont 14 sans CPV) |
| Retenues par CPV | 12 (toutes aussi par mots-clés) → **0 retenue par CPV seul** |
| Mots-clés + CPV | 12 |
| Retenues « serveur seulement » (sans correspondance locale) | 0 |
| Zone | 11 certaine · **15 possible (« FR »)** · 0 inconnue |
| Fiches | 26 |
| Requêtes HTTP | **96** (1 RSS + 2 recherche + 51 popups + 16 unitaires + 26 fiches) |
| Durée | 132 s (1 s de politesse entre requêtes) |
| Erreurs | 0 |
| Suivi SQLite | scan 1 : 26 NOUVEAU (24 actives, 2 clôturées) ; scan 2 : 24 IDENTIQUE, 0 modifié, 0 disparu |

Sorties : `sorties/place/2026-09-18_19*_place.json` et `_retenues.json` (ignorées par Git).

### 5.1 Bruit potentiel « sol / sols » (11 retenues ne tiennent qu'à ce mot, sans CPV)
3050139 (lot « Aménagements intérieurs »), 3026369 (« Second œuvre … Revêtements »), 3063094 (**encapsulage des sols par résine**), 3065699 (« Peinture - revêtement de sol »), 3043324 (« revêtement de sol dur travertin / sol mince »), 3053369 (« revêtement de sol résine »), 3059629 (gros œuvre / corps d'état), 3028529 (gros œuvre / peinture), 3044909 (aménagement intérieur), 3055394 (**radar « sol »** d'aéroport, non alloti), 3062324 (**station d'avitaillement « hors-sol »**, non alloti). Les trois en gras sont des faux positifs évidents du mot « sol ».

### 5.2 CPV 44112200 (fournitures « Revêtements de sol »)
**1 seul cas** : 3024629, lot 4 « Menuiseries bois, parquet, serrurerie » (code 44112240 parquets) — consultation déjà retenue par mots-clés et par 45431000/45431100 (lots carrelage/faïences, sols souples). Le code n'a donc rien apporté ni rien bruité sur ce scan. Répartition des CPV touchés : 45430000 × 17, 45431000 × 6, 44112200 × 1, 45262321 × 0.

### 5.3 Cas « France entière » (15 retenues, zone = possible)
Toutes proviennent d'acheteurs nationaux (Intérieur/SGAMI, Armées, Finances, Enseignement supérieur, DGAC), code postal acheteur 75/92. Pour 9 d'entre elles, le titre ou l'objet indique un lieu **hors AURA** : Coquelles (62), Montauban (82), Perpignan (66), Montpellier (34), Soissons (02), Ault (80), Le Chesnay (78), Lorient (56, aussi codé `56`), Avranches (50, codé `50`), Sorbonne (75, codé `75`), avitaillement (31). Aucune n'a d'indice AURA. Conservées et signalées conformément à la consigne ; rien décidé.

## 6. Confirmation Ain après modifications
Collecte réelle Ain (19:43) : 52 consultations (47 en ligne + 5 `rss_seulement`), **6 retenues = les mêmes qu'avant** (509921, 509925, 509929, 509948, 509959 + 509911 clôturée), toutes désormais « mots_cles + cpv » ; 21 requêtes (18 avant : + 9 popups de candidates − 6 popups déjà comptées) ; base : 47 IDENTIQUE, 0 modifié. Tests réseau `test_reel_ain` + `test_reel_place` : OK (158 s).

## 7. Limitations et points à trancher
1. **Mot « sols »** : 11/26 retenues ne tiennent qu'à lui ; 3 faux positifs évidents (résine, radar sol, hors-sol). Décision à prendre après observation (exclusions, ou expressions comme « revêtement de sol »).
2. **« FR » France entière** : 15/26 retenues, la plupart localisables hors AURA par le titre/objet ou par un second code (`56`, `50`, `75`). Pistes possibles — **non implémentées** : indice de département dans le titre/objet « (62) », code postal dans le texte, second code de lieu explicite hors zone → « possible » à rétrograder.
3. **CPV 44112200** : 1 cas, sans effet. À réévaluer sur plusieurs scans.
4. **CPV côté serveur** : non envoyés (non testé) — le filtre local suffit et reproduit 754423 (6/6).
5. **RSS Travaux seul** : une consultation « Fournitures/Services » avec un lot Travaux carrelage ne serait vue que si la recherche serveur (Travaux) la remonte. Pour un profil toutes catégories : `flux_rss="rssOnline.xml"`.
6. **Lots non renseignés dans le RSS** (54 % des items Travaux sans balise `Lot`) : `nb_lots` inconnu → pas de popup → CPV/descriptions de lots non évalués pour ces consultations (seuls titre/objet/CPV consultation le sont). `detail_lots_connu = false` dans le résultat.
7. **Consultations « issues d'autres plateformes acheteurs »** : case cochée par défaut (envoyée `on`) ; aucune ligne « externe » rencontrée. Dédoublonnage inter-plateformes non développé.
8. **Fraîcheur** : RSS quotidien ; la recherche serveur et les vérifications unitaires donnent l'intra-journée pour les retenues seulement.

## 8. v0.2 (18/09/2026, soir) — lots systématiques, recherche nationale, tolérance aux fautes

Décisions du propriétaire après le diagnostic du cas 26LM08MP (retrouvée en v0.1, mais 55 candidates sans balise `Lot` n'étaient pas inspectées) :

| Évolution | Implémentation | Tests |
|---|---|---|
| **Option A — lots inspectés systématiquement** | `completer_lots_candidats` : popup pour **toutes** les candidates (Travaux + zone ≠ hors_zone), même sans balise `Lot` ; `nb_lots = 0` explicite si popup vide ; incohérence (lots annoncés, popup vide) signalée sans marquer la source ; une seule tentative par consultation et par scan ; seules les consultations dont la liste a établi « marché unique » sont épargnées. `stats` : `candidates_geo`, `popups_avec_lots`, `popups_sans_lot`, `candidates_detail_lots_connu` | `test_option_a_*` |
| **Option C — recherche nationale** | `lire_liste_recherche_nationale` : GET `searchAnnCons&keyWord=<mots>` (toutes catégories, toute la France, 98 lignes / 5 pages) puis qualification locale (catégorie, zone certaine / possible / inconnue / hors_zone). Les consultations « FR » à lot carrelage/faïence remontent désormais. `stats["liste_lignes_nationale"]` | `test_option_c_*` |
| **Tolérance aux petites fautes** | `profil_metier` : jetons normalisés (casse, accents, ponctuation/tirets, « s » final), Damerau-Levenshtein ≤ 1 pour ≥ 7 lettres, ≤ 1 + même initiale pour 5-6 lettres, exact pour ≤ 4 lettres (« sol » strict). Activée par `tolerance_fautes: true` dans le profil ; trace `faïences≈fainces` dans `mots_trouves`, `mots_fuzzy`, stats `retenues_fuzzy_implique` / `retenues_fuzzy_seulement`. **Rejeu hors ligne préalable** (5 617 textes, 4 566 jetons : RSS Travaux PLACE, RSS Ain, popups/fiches collectées, fixtures) : 1 seule correspondance supplémentaire (« Fainces », 3051114, lot « Revêtements de sols - Fainces »), 0 faux positif ; jetons bloqués pour « sols » : col, sil, son, sous | `TestToleranceFautes` |
| Non-régression 754423 | les 6 références (26LM08MP, 26GHTA0014, 22022T04TRA_MS4, INSERM-ARA-2026-05, 2026-SANI-PREF-03, T26_4005) + lot « Carrelages et faIences » | `test_les_6_references_de_754423_sont_retrouvees` |

Scan réel v0.2 (18/09, 20:05) : **533 examinées** (513 RSS + 10 recherche AURA + 98 recherche nationale, dédoublonnées), **109 candidates géographiques**, **120 popups** (105 candidates + 15) → 65 avec lots, 55 sans lot ; `detail_lots_connu` fiable pour **109/109** candidates ; **29 retenues** (27 en ligne + 2 clôturées) : mots-clés seuls 17, CPV seuls 0, mots-clés + CPV 12, fuzzy impliqué 0 (« Fainces » = 3051114, Ille-et-Vilaine, hors zone) ; zone certaine 11, **possible (FR) 18**, inconnue 0 ; **166 requêtes**, **239 s**, 0 erreur. 3 nouvelles retenues, toutes « FR » avec un lot carrelage/faïence hors RSS Travaux, ramenées par la recherche nationale : 3055119 (accord-cadre TCE, lot « Gros œuvre - Maçonnerie - Carrelage - Faïence… »), 3069654 (Bastia, lot « Carrelage revêtements »), 3070354 (Dugny, lot « Plomberie Carrelage Faïence »). Suivi : 3 NOUVEAU, 24 IDENTIQUE.

Ain après v0.2 : mêmes 6 retenues, 47 IDENTIQUE, 23 requêtes (+2 popups pour les consultations RSS seul sans balise `Lot`), 27 s. 67 tests hors ligne OK.
