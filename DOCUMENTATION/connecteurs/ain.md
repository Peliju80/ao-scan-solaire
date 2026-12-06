# Connecteur Marchés publics de l'Ain — brique de collecte (v0.1, 18/09/2026) — **VALIDÉ par le propriétaire le 18/09/2026**

Périmètre : **collecte publique, lecture seule**, sans identifiant, sans retrait de DCE, sans interface ni base définitive. Architecture validée le 18/09/2026 (voir `DOCUMENTATION/audit/ain/ain-audit-technique.md` §14).

## 1. Fichiers

```
src/ao_collecte/
├── __init__.py
├── profil_metier.py            filtre métier (mots-clés OU, floue, titre + objet + lots, catégorie, départements)
├── mpe/                        moteur commun Atexo MPE (réutilisable pour PLACE)
│   ├── modele.py               PlateformeMpe (paramètres d'instance), Consultation, Lot, empreintes
│   ├── client.py               ClientMpe : requests.Session, politesse, liste blanche d'URLs, postbacks
│   ├── prado.py                rejeu des postbacks PRADO (pagination, tri, lancer la recherche) + garde-fous
│   ├── parse_rss.py            flux RSS public (rssOnline.xml…) → ItemRss
│   ├── parse_liste.py          liste de résultats (AllCons / recherche) → LigneListe
│   ├── parse_fiche.py          fiche consultation → Fiche (dates, CPV, tailles RC/DCE, nb questions)
│   ├── parse_lots.py           popup « Descriptif des lots » → [Lot]
│   ├── dates.py                dates MPE (RFC 822, « 25 Sept. 2026 12:00 », « 25/09/2026 12:00 ») → ISO 8601 Europe/Paris
│   ├── html_utils.py           nettoyage HTML, normalisation sans accents
│   └── collecte.py             CollecteurMpe : orchestration RSS → liste → lots → profil → fiche → empreintes
└── connecteurs/
    └── ain.py                  PLATEFORME_AIN, collecter_ain(), charger_profil_pilote()
profils/
├── plateformes/ain.json        paramètres de la plateforme (documentation de la config codée)
└── metiers/carrelage-faiences-sols-chapes.json   profil pilote (mots-clés exacts de la recherche métier existante)
scripts/collecter_ain.py        ligne de commande → sorties/ain/<horodatage>_ain.json (+ _retenues.json)
tests/                          unittest (19 tests : parseurs, PRADO, profil, fusion, réel)
tests/fixtures/                 captures de l'audit (HTML brut et rendu, RSS, fiche, lots) — données personnelles masquées
requirements.txt                requests uniquement (le reste = bibliothèque standard Python 3.13)
```

## 2. Fonctionnement

```
rssOnline.xml (1 GET)  ──► 48 consultations AAPC : titre, objet, dates, acheteur (nom, SIREN, CP), CPV, intitulés de lots
        │
AllCons (1 GET + 3 POST PRADO) ──► 47 consultations en ligne : référence, procédure, organisme, pictos, date limite (fraîche)
        │   fusion par clé stable  cle = "ain:<id>:<org>"   ─ statut : en_ligne / rss_seulement (clôturée depuis le RSS)
        ▼
popup lots (1 GET / consultation)  seulement si : allotie et lots inconnus (publiée après le RSS)
        │
filtre métier (local, sans requête)  carrelage | faïences | sols | chapes  (OU, floue) sur titre + objet + lots ; Travaux ; 12 dép. AURA
        │
popup lots + fiche (2 GET / consultation RETENUE)  description + CPV par lot ; tailles RC/DCE/complément ; nb questions ; CPV
        ▼
empreintes SHA-256 :  empreinte (annonce : date limite, titre, objet, procédure, catégorie, lots, CPV, lieux)
                      empreinte_fiche (tailles RC/DCE/complément, nb questions)
```

- **Lecture seule garantie par le code** : `ClientMpe` refuse toute URL de retrait/téléchargement/compte (`DemandeTelechargementDce`, `Download*`, `panierEntreprise`, `login`…) ; `prado.charge_postback` n'accepte que les contrôles de pagination/tri/`lancerRecherche` et rejette `saveRecherche`, `sauvegarde*`, `validateButton`, panier, suppression. Tests dédiés (`TestPrado.test_garde_fous`).
- **Politesse** : 1 s entre requêtes, User-Agent explicite `ao-collecte/0.1 (…lecture seule)`, 2 tentatives sur erreur réseau.
- **Coût d'un scan complet** (18/09/2026) : **18 requêtes HTTP** (RSS 1 + liste 4 + popups lots 7 + fiches 6), ~25 s.

Exécution :
```
python scripts/collecter_ain.py                 # profil pilote ; fiches des retenues
python scripts/collecter_ain.py --sans-profil   # tout le périmètre sans filtre
python -m unittest discover -s tests -t .       # tests hors ligne (PYTHONPATH=src)
AO_TEST_RESEAU=1 python -m unittest tests.test_reel_ain   # test réel (réseau)
```

## 3. Résultats du test réel (18/09/2026, 18:02)

| Indicateur | Valeur |
|---|---|
| RSS | 61 items, 48 consultations en cours (généré 06:33) |
| Liste AllCons | 47 résultats, 3 pages de 20, 47 lignes lues |
| Consultations normalisées | **52** (47 en ligne + 5 `rss_seulement`, toutes avec date limite 18/09 12:00 = clôturées dans la journée) |
| Couverture des champs (47 en ligne) | référence, intitulé, objet, procédure (+ libellé), catégorie, organisme, dates, lieux : **47/47** ; SIREN 43/47 et CPV 42/47 (absents côté plateforme) ; 32 consultations non alloties |
| Popups lots | 7 (1 allotie hors RSS + 6 retenues enrichies) |
| Fiches | 6 (retenues) |
| **Retenues profil pilote** | **6 = les 5 de la recherche sauvegardée « Appels d'offres AURA » (509921, 509925, 509929, 509948, 509959) + 509911** (clôturée à 12:00, présente dans le RSS du matin) |
| Requêtes HTTP | 18 |
| Erreurs | 0 |

Test unitaire `test_reproduit_la_recherche_metier_952` : le filtre local appliqué au RSS du 18/09 donne exactement l'ensemble attendu. Test réseau `tests/test_reel_ain.py` : OK (21,7 s).

## 4. Données normalisées produites pour un appel d'offres

Exemple réel (509929, extrait) :

| Champ | Valeur | Source |
|---|---|---|
| `cle` | `ain:509929:ad_007` — **identifiant stable** (`plateforme:id:orgAcronyme`) | liste/RSS |
| `reference` | `2025-18` | RSS (guid) / liste |
| `intitule`, `objet` | « Travaux de construction d'un office de tourisme … Pérouges - Reconsultation (8 lots) » | RSS / liste / fiche |
| `type_avis` | `AAPC` | RSS |
| `procedure`, `procedure_libelle` | `MAPA`, « Procédure adaptée » | liste |
| `categorie` | `Travaux` | RSS / liste |
| `organisme`, `organisme_nom`, `organisme_siren`, `organisme_code_postal`, `entite_achat` | « Communauté de Communes de la Plaine de l'Ain (01150 - CHAZEY SUR AIN) », SIREN 240100883, 01150, « ain - Communauté de Communes… » | liste / RSS |
| `date_publication` | `2026-09-09T11:52:00+02:00` | RSS (DateOuverture) |
| `date_limite` | `2026-10-12T14:00:00+02:00` | liste (puis fiche, prioritaire) |
| `lieux_execution` | `["01"]` (codes département) | RSS / liste |
| `cpv` | `["45000000"]` | RSS / fiche / lots |
| `lots[]` | `{numero, intitule, description, categorie, cpv}` — ex. lot 4 : « Lot n°3 : Chapes et finition de sol minéral », CPV 45262321 | RSS (intitulés) → popup (détail) |
| `nb_lots` | 8 | liste / lots |
| `url_fiche`, `url_lots`, `url_rc` | URLs (le RC n'est jamais téléchargé) | calculées |
| `taille_rc`, `taille_dce`, `taille_complement`, `nb_questions` | `429,93Ko`, `102,05Mo`, `null`, `0` | fiche |
| `pictos` | DUME, considérations sociales/environnementales, BOAMP… | liste |
| `sources`, `statut`, `collecte_le` | `["rss","liste","lots","fiche"]`, `en_ligne`, horodatage | — |
| `empreinte`, `empreinte_fiche` | SHA-256 | calculées |
| `profil` | `{correspond: true, mots_trouves: ["sols","chapes"], lots_correspondants: ["Lot n°3 : Chapes et finition de sol minéral"], lieux_inconnus: false, raisons_rejet: []}` | filtre |

Sortie JSON complète : `sorties/ain/<horodatage>_ain.json` (toutes) et `_retenues.json` (profil).

## 4 bis. Évolutions du 18/09/2026 (soir) — connecteur PLACE et profil v2
Le moteur a été étendu pour PLACE **sans changer le mode Ain** (`AllCons`) : corrections des écarts n° 1 (mois « Fév./Avril »), n° 3 (CPV secondaires « ; », le lot 3 de 509921 lit maintenant 4 codes), n° 2/4/5 sans effet sur l'Ain ; profil pilote v2 (mots-clés OU CPV, descriptions de lots, zone certaine/possible/inconnue) → +9 popups de candidates sur l'Ain (21 requêtes au lieu de 18), **mêmes 6 retenues**. Script : `python scripts/collecter.py ain` (`collecter_ain.py` reste un raccourci). Détail : `DOCUMENTATION/connecteurs/place.md`.

## 5. Ce qui est mutualisable avec PLACE (état au 18/09 après-midi — réalisé depuis, voir `place.md`)

Tout le paquet `ao_collecte.mpe` est indépendant de l'Ain : la seule différence connue est portée par `PlateformeMpe` (`base_url`, `prefixe_fiche="/app.php"`, `flux_rss`, `taille_page_max`). Réutilisables tels quels (à vérifier sur PLACE lors de son audit, sans développement PLACE pour l'instant) :
- `client.py`, `prado.py` (même formulaire PRADO, 39/40 champs identiques, mêmes contrôles de pagination) ;
- `parse_liste.py` (même structure `row-consultation-`/`refCons`/`orgCons`… — observée sur PLACE en anonyme), `parse_fiche.py`, `parse_lots.py` (mêmes pages MPE) ;
- `parse_rss.py` **si** PLACE expose les mêmes flux (`/rssOnline.xml`) — non vérifié ;
- `modele.py`, `profil_metier.py`, `collecte.py` (orchestration ; sur PLACE, `AllCons` ≈ 2 000 consultations : prévoir le mode « recherche filtrée » via `lancerRecherche` — déjà autorisé dans la liste blanche PRADO — ou la recherche sauvegardée connectée).

Un connecteur PLACE se résumerait à `connecteurs/place.py` (une `PlateformeMpe` + un mode de collecte) et un profil `profils/plateformes/place.json`.

## 6. Limitations restantes

1. **Sémantique « floue » approximée** : tolérance accents/casse/pluriel (« s » final) et mot entier. Suffit pour reproduire les résultats observés ; d'autres variantes du moteur MPE (troncature, racines) ne sont pas connues — **À CONFIRMER** au fil des scans (comparer régulièrement avec la recherche 952 tant qu'elle existe).
2. **Fraîcheur du RSS** : généré une fois par jour (~06:33) ; la liste `AllCons` comble l'écart intra-journée mais **sans intitulés de lots** → 1 popup par consultation allotie nouvelle (7 aujourd'hui).
3. **Consultations `rss_seulement`** : présentes dans le RSS mais plus dans `AllCons` = clôturées ou retirées dans la journée ; conservées avec leur statut, à traiter par la future logique de suivi (elles peuvent aussi avoir été annulées).
4. **Détection de modification** : les empreintes sont calculées mais **aucune comparaison entre scans n'est implémentée** (pas de stockage) — prévu pour l'étape suivante. Les rectificatifs ne sont pas identifiés en tant que tels (aucun champ « modifié le » côté MPE) ; l'empreinte capte date limite, lots, CPV, titre/objet, tailles RC/DCE, complément, nb questions.
5. **`nb_questions`** : seul le cas « Aucun résultat trouvé » (0) est observé ; la structure avec questions n'a pas été vue → compteur **À CONFIRMER**.
6. **`procedure_libelle`** peut être vide côté plateforme (ex. fiche 509929) ; **SIREN** et **CPV** absents pour quelques consultations (données non renseignées par l'acheteur).
7. **Zone** : toutes les consultations Ain sont en (01) ; le filtre départemental n'a donc pas d'effet ici et reste **non éprouvé** (il sera déterminant sur PLACE). Les consultations sans lieu connu sont conservées avec `lieux_inconnus: true`.
8. **Dépendance à la structure HTML MPE** (sélecteurs `refCons`, `cons_procedure`, `cloture-line`, `panel-heading`/`collapse_N`…) et au mécanisme PRADO : un changement de version MPE peut casser les parseurs ; les fixtures/tests permettent de le détecter rapidement.
9. **Pas d'interface, pas de base** : sortie JSON par exécution uniquement ; pas de planification.
10. **Type d'avis** : seuls les `AAPC` du RSS sont collectés ; les annonces d'information / projets d'achat (`AllAnn`, `AvisInformation`) sont hors périmètre.
