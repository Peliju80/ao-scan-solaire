# Connecteur Achatpublic — brique de collecte (v0.1, 18/09/2026) — **VALIDÉ par le propriétaire le 18/09/2026**

Périmètre : **collecte publique, lecture seule, sans compte** (aucun identifiant, aucun cookie de compte, aucune session authentifiée — la partie authentifiée est volontairement reportée), sans retrait ni téléchargement de DCE/RC, sans recherche sauvegardée (recherche **temporaire** uniquement), sans favori, sans question, sans interface, sans scheduler. Basé sur `DOCUMENTATION/audit/achatpublic/achatpublic-audit-technique.md` (18/09/2026, validé par le propriétaire du projet). Critères métier = **profil interne** `profils/metiers/carrelage-faiences-sols-chapes.json` (v2, inchangé).

Le scan n'utilise que du code classique : HTTP (`requests`) + parsing (bibliothèque standard) + règles locales + tolérance aux fautes (Damerau-Levenshtein) + SQLite. **Aucun LLM, aucune API d'IA** n'intervient pendant un scan ; le résultat est déterministe.

## 1. Fichiers créés / modifiés

```
src/ao_collecte/
├── achatpublic/                     NOUVEAU paquet, indépendant de mpe/ (Achatpublic = Struts 2, pas Atexo MPE)
│   ├── plateforme.py                PlateformeAchatpublic : base_url, politesse 2 s, URLs (accueil, recherche, fiche, avis), clé achatpublic:<PCSLID>
│   ├── client.py                    ClientAchatpublic : session anonyme, User-Agent, politesse, liste blanche stricte (GET accueil/fiche/avis/ajaxSuggest,
│   │                                POST rechercheCsl uniquement ; refus de login/saveRecherche/telecharger*/getDceDetails/favori/question/espace/…)
│   ├── recherche.py                 CriteresAchatpublic → valeurs du formulaire (nature, départements « !;! », mot-clé facultatif, alloties, CPV, page, tri ; dates VIDES)
│   ├── parse_liste.py               cartes de résultats → CarteAchatpublic (PCSLID, titre, date limite, organisme, référence, lots/marché unique, nature, procédure, lieu, pictos) ; compteur, pagination, bandeau de maintenance
│   ├── parse_fiche.py               fiche → FicheAchatpublic (entête, description, CPV, dates, onglet Lots, onglet Avis, onglet Pièces = métadonnées DCE, compteur Q/R, état clôturé/inexistant)
│   ├── parse_avis.py                avis public rendu en HTML → AvisAchatpublic (4 formats : national / BOAMP / libre / court ; lots avec CPV, lieu, estimation ; SIRET ; rectificatif) + rapprocher_lots()
│   ├── lieux.py + lieux.json        libellé de lieu → codes (« Rhône » → 69, « France Métropolitaine » → FR, listes « 01 - Ain 03 - Allier … », régions R20 → 12 départements)
│   ├── dates.py                     « 21 Sept. 2026 12 : 00 », « 21 septembre 2026 12:00 (heure de Paris) », « 21 septembre 2026 à 12 h 00 », « 03/08/26 », « Indéterminée » → ISO 8601 Europe/Paris
│   └── collecte.py                  CollecteurAchatpublic + OptionsAchatpublic → ResultatCollecte (même structure que Ain/PLACE)
├── connecteurs/achatpublic.py       PLATEFORME_ACHATPUBLIC, collecter_achatpublic(), criteres_depuis_profil(), options_achatpublic() (nouveau)
├── mpe/modele.py                    MODIFIÉ (rétrocompatible) : Consultation.id: int | str ; champs dce, avis, url_avis, date_derniere_reponse,
│                                    date_limite_questions, lieu_execution_libelle ; propriété rectificatif ; Lot.lieu/estimation/date_limite/statut ;
│                                    empreinte annonce + « lots_cpv », empreinte fiche + dce/avis/date_derniere_reponse (seulement si renseignés)
├── suivi/diff.py                    MODIFIÉ : champs suivis « lots_cpv » (dérivé), « dce », « avis », « date_derniere_reponse » ; résumés ajoutés/retirés
├── suivi/suivi.py                   MODIFIÉ : une fiche publique « clôturée » (statut cloturee) → CLOTURE même sans date limite connue (sinon DISPARU)
└── profil_metier.py                 MODIFIÉ : trace « champs_source » (mot → intitule / objet / lot N) et « sols_seulement » dans le résultat
profils/plateformes/achatpublic.json documentation de la configuration (nouveau)
scripts/collecter.py                 `collecter.py achatpublic [--rapide] [--sans-avis] [--fiche …]` ; marqueurs SOLS SEULEMENT / FUZZY / RECTIFICATIF ; sources des mots (modifié)
tests/test_achatpublic.py            41 tests hors ligne (nouveau) ; tests/test_reel_achatpublic.py (réseau, AO_TEST_RESEAU=1, 2 pages)
tests/fixtures/achatpublic/          12 échantillons masqués de l'audit (2 pages de liste, 4 fiches, 5 avis, 118 cartes JSON)
```

Aucune table SQLite spécifique : `suivi/` reste générique (clé `achatpublic:<PCSLID>`, `org` vide). Ain et PLACE : aucune modification fonctionnelle (les nouveaux champs sont vides chez eux, donc absents des empreintes et ignorés par le diff) — 67 tests existants inchangés et verts.

## 2. Fonctionnement exact du connecteur (mode complet, par défaut)

```
1. POST rechercheCsl.action  (nature=Travaux, departement=01!;!03!;!…!;!74, dates VIDES, page=0…N)   12 POST (10 cartes/page)
   → 118 Consultation « en_ligne » (clé achatpublic:<PCSLID>), date limite, organisme, référence, nb lots / marché unique, lieu, procédure
2. GET ficheCsl.action?PCSLID=…  pour CHAQUE candidate (Travaux + zone ≠ hors_zone, marchés uniques compris)    118 GET
   → intitulés de lots (onglet Lots, 100 % disponibles), description, « Code CPV recherché », dates (limite précise,
     ouverture de la salle, questions), archives DCE (nom, taille, date — métadonnées seulement), avis (n°, format, date, type),
     compteur de questions + date de la dernière question/réponse, état (clôturée : plus de délai/dépôt/DCE)
3. GET pub/affichageAvis.action  pour chaque avis XML des candidates ALLOTIES                                       ~40 GET (0,04 s chacun)
   → CPV principal (+ secondaires) / lieu / estimation par lot rapprochés des lots de la fiche (numéro puis intitulé),
     SIRET/CP de l'acheteur, rectificatif détecté (« Informations rectificatives », nouvelle date limite)
4. filtre métier local ProfilMetier v2 : mots-clés tolérants (titre, objet, intitulés de lots) OU CPV (lots + consultation) ; catégorie ; zone
5. GET fiche pour chaque clé ACTIVE connue du suivi absente de la liste (clôturée ? disparue ? encore ouverte hors périmètre ?)    ~0-10 GET
6. empreintes (annonce / fiche), statistiques ; TOUTES les consultations du périmètre sont conservées (suivi complet Travaux × AURA)
```

- **Aucune connexion** : la liste blanche du client refuse `login`, `espace/`, `saveRecherche`, `favori`, `telecharger*`, `getDceDetails`, `question`, `repondre`, `messag`, `depot`, etc. Un test vérifie ces refus.
- **Aucun filtre de délai** : `dlrpStart`/`dlrpEnd` sont envoyés vides (comportement serveur = consultations dont la date limite n'est pas dépassée) ; la date limite réelle est normalisée (`2026-09-21T12:00:00+02:00`) ; « Indéterminée » (SAD) → `None`.
- **Mode rapide** (`--rapide`, `OptionsAchatpublic.mots_cles_serveur=True`) : une recherche serveur par mot du profil (`carrelage`, `faience`, `sols`, `chape` — sous-chaîne, insensible accents/casse, sans flou, titre + intitulés de lots + organisme + référence, pas la description) → union → fiches. ~70 requêtes au lieu de 170, mais rate les fautes d'orthographe et les mots de la description. Non recommandé pour le suivi ; disponible pour un rafraîchissement ponctuel.
- Bandeau de maintenance (`stats["maintenance"]`) : signalé, pas bloquant (les pages restent servies avant la fenêtre).

## 3. Lots — exigence prioritaire

| Donnée | Source | Disponibilité (scan du 18/09) |
|---|---|---|
| numéro, intitulé | fiche, onglet Lots (préfixe « Lot N : » retiré) | **451 / 451 lots** des 62 consultations alloties |
| CPV principal (+ secondaires) | avis XML au format national ou libre | **277 lots** (23 + 1 consultations) — jamais dans la fiche |
| lieu d'exécution du lot, estimation HT | avis format national | texte libre (« Chambéry », « Gex - 01170 ») — conservé, pas utilisé pour la zone |
| description | avis (rare) | — |
| date limite propre au lot, statut | colonne « Date limite de dépôt » annoncée mais jamais rendue ; pas de statut | non observé (champs prévus dans `Lot`) |

L'absence de CPV n'exclut jamais un lot : les intitulés suffisent (« Construction de la salle des fêtes » → lot 10 « CARRELAGE-FAIENCE » retenu par mots-clés, puis confirmé par le CPV 45431000 lu dans l'avis). Statistique `retenues_lots_seulement` : consultations dont la correspondance ne tient qu'aux lots (aucun mot dans le titre/l'objet, aucun CPV de consultation) — **27 sur 32** le 18/09.

## 4. CPV

- Fiche : un seul « Code CPV recherché » (consultation) sur ~80 % des fiches ; la recherche serveur par CPV ne porte que sur ce code → **non utilisée**.
- Avis : CPV par lot (« Code CPV principal : 45431000 » ; format libre « CPV : 45262321-7 - 45431000-7 » → deux codes, suffixe de contrôle ignoré). `rapprocher_lots()` associe chaque lot de l'avis au lot de la fiche (numéro si cohérent, sinon intitulé normalisé ; repli par numéro quand les numérotations concordent — cas « Gros-uvre » / « GROS-OEUVRE »).
- Profil : préfixes `4543*`, `45431*`, `45262321`, `441122*` comparés aux CPV des lots puis de la consultation ; **MOT-CLÉ OU CPV** ; chaque code trouvé est tracé avec sa source (`lot 9`, `consultation`). Bruit connu du préfixe `45430000` : 45432210 « revêtements muraux » (lot Plâtrerie/Peinture, `CSL_2026_oHLfp1IbH9`) — décision métier en attente, inchangée.

## 5. Géographie

- Recherche serveur : 12 départements du profil (`01!;!03!;!…`) ≡ région `R20`.
- Lieu affiché (carte + fiche) → `lieux_execution` (codes) + `lieu_execution_libelle` (brut) : « Rhône » → `["69"]` → **certaine** ; « France Métropolitaine » → `["FR"]` → **possible** (conservée, signalée — 18/118, dont des chantiers réellement hors AURA : Challans 85, Tarn 81, mais aussi Lyon/Ambilly) ; liste « 01 - Ain 03 - Allier 10 - Aube … » → codes → certaine si un département AURA ; libellé inconnu → `[]` → **inconnue** (conservée, signalée) ; **hors_zone** rejetée (n'arrive pas avec la recherche filtrée par départements, sauf clé vérifiée sortie du périmètre).
- Le lieu par lot (avis) est conservé dans `Lot.lieu` mais n'intervient pas dans la qualification.

## 6. Fuzzy / fautes

Logique commune `profil_metier` (validée sur PLACE) réutilisée telle quelle : normalisation (casse, accents, ponctuation, tirets = séparateurs), singulier/pluriel (« s » final), Damerau-Levenshtein ≤ 1 pour les mots ≥ 7 lettres, ≤ 1 + même initiale pour 5-6 lettres, **exact pour ≤ 4 lettres (« sol »)**. Tests Achatpublic : `carelage` → `carrelage≈carelage`, `falence(s)` → `faïences≈falence(s)`, `Carrelages`/`FAÏENCES`/`faiences`/`Faience`/`chapes`/`Chape` exacts ; « isolation » ne déclenche pas « sol » ; « hors-sol » le déclenche (jeton « sol » exact — bruit connu, tracé). Chaque correspondance tolérante est visible (`mots_fuzzy`, trace `≈`) et comptée (`retenues_fuzzy_implique`, `retenues_fuzzy_seulement`). Scan réel du 18/09 : **0 fuzzy** (aucune faute dans les 451 intitulés).

## 7. Intégration SQLite et suivi des modifications

`Suivi.enregistrer_scan()` inchangé dans son principe : clé `achatpublic:<PCSLID>`, `id_plateforme` = PCSLID, `org` = `""`. Statuts NOUVEAU / IDENTIQUE / MODIFIE / CLOTURE / DISPARU / REAPPARU (tests : premier scan, second scan identique, modifications simulées, fiche non relue sans faux changement, disparition → réapparition, clôture par date, clôture par fiche sans date, liste incomplète sans clôture).

Champs suivis (`diff.CHAMPS_SUIVIS`) et indicateurs Achatpublic :

| Changement | Champ | Source |
|---|---|---|
| date limite | `date_limite` | liste / fiche (+ `nouvelle_date_limite` de l'avis rectificatif) |
| titre / objet / procédure / lieux / nb lots | `intitule`, `objet`, `procedure`, `lieux_execution`, `nb_lots` | liste / fiche |
| lots ajoutés / retirés / renommés | `lots` (intitulés) | fiche |
| **CPV par lot** | `lots_cpv` (« 10:45431000 », dérivé) | avis |
| CPV consultation | `cpv` | fiche / avis |
| **DCE modifié** (nouvelle archive `dce-vN.zip`, annexe, taille, date) | `dce` (nom, taille, date) | fiche — métadonnées, jamais téléchargé |
| **avis rectificatif / attribution** (nouvelle ligne) | `avis` (n°, date, type) + `Consultation.rectificatif` | fiche + avis |
| questions / réponses | `nb_questions`, `date_derniere_reponse` | fiche (textes non conservés) |
| clôture | absente de la liste + date dépassée, **ou** fiche clôturée (plus de délai/dépôt/DCE) | liste + fiche |
| disparition / réapparition | absente avant la date limite (fiche vérifiée : « Inscription » = introuvable) / de retour | liste + fiche |

Cas réel : `achatpublic:CSL_2026_C4j25icAeY` (Aix-les-Bains) — 2e avis du 17/09 typé « Original » mais contenant « Informations rectificatives : date limite repoussée du 21.09 au 02.10 » → `avis[1].rectificatif = True`, `resume` du rectificatif, marqueur RECTIFICATIF dans le rapport de scan ; fixture `avis_rectificatif_CSL_2026_C4j25icAeY.html`.

## 8. Scan réel du 18/09/2026 (21:38, public, lecture seule)

| Mesure | Valeur |
|---|---|
| Consultations examinées (liste Travaux × 12 dép. AURA) | **118** (56 marchés uniques, 62 alloties) |
| Candidates géographiques | 118 (dont 18 « France Métropolitaine » = zone possible) |
| Fiches interrogées | **118** (3 clôturées : SAD/accords-cadres 2021 à date « Indéterminée ») |
| Lots inspectés | **451** |
| Avis publics lus | **40** (23 national, 8 court, 5 BOAMP, 1 libre, 3 texte) → **277 lots avec CPV** |
| Rectificatifs détectés | 1 |
| **Retenues** | **32** : mots-clés 31, CPV 10, mots-clés + CPV 9, mots-clés seuls 22, CPV seul 1 |
| Retenues par les **lots uniquement** | **27** |
| Fuzzy impliqué | 0 |
| **« sol/sols » uniquement** | **5** (voir §9) |
| Zone possible (France Métropolitaine) | 4 retenues |
| Requêtes HTTP | **170** (12 + 118 + 40) — 24 Mo reçus |
| Durée | **406 s** (≈ 6 min 46 s, politesse 2 s ; temps serveur ≈ 1 min) |
| Erreurs | 0 |
| Suivi | scan #8 (21:38) : 118 NOUVEAU (115 actives, 3 clôturées) ; scan #9 (21:55, 170 requêtes, 402 s, 0 erreur, mêmes 32 retenues) : **115 IDENTIQUE**, 0 modifié — clé PCSLID et empreintes stables |

Exemples métier : « Construction de la salle des fêtes » (titre muet, lot 10 CARRELAGE-FAIENCE, CPV 45431000) ; « HP 3078 - Réhabilitation d'un immeuble de logements » (lot 9 Chape flottante - Carrelage - faïence, CPV 45262321 + 45431000 lus dans un avis libre) ; « Restructuration et extension du club d'aviron d'Aix-les-Bains » (17 lots, lots 13/14, rectificatif) ; « Marché de travaux … patrimoine IRA 2027-2030 » (56 lots : 8 lots CARRELAGE FAÏENCE par secteur) ; « Rénovation des salles d'eau en revêtement taradouche » (marché unique retenu par la description + CPV consultation 45431000).

## 9. Bruit « sol / sols » (stratégie inchangée, observation)

Retenues uniquement par « sols » (marqueur `SOLS SEULEMENT`, `profil.sols_seulement`, `stats.retenues_sols_seulement`) : 5 / 32 le 18/09 —
2 pertinentes (« Revêtement de sol dur », « Revêtement de sols durs et coulés »), 3 bruits (« désimperméabilisation des sols » — renaturation ; « garages en sous sol » ; relance lot 7 Étanchéité dont l'objet mentionne les sols). Les autres retenues contenant « sols » ont aussi carrelage/faïence/chape ou un CPV. Rien n'a été changé : les résultats réels sont désormais observables dans `sorties/achatpublic/*_retenues.json` et la base.

## 10. Performance et optimisations possibles (non activées)

- Coût mesuré : 170 requêtes / 406 s ; le serveur répond en 0,05-1 s, la politesse de 2 s fait l'essentiel de la durée.
- Pistes : (a) ne relire la fiche que si la carte a changé (date limite, nb lots, titre) — réduirait ~100 GET par scan mais retarderait la détection des DCE/avis/questions ; (b) mode rapide `--rapide` (~70 requêtes) ; (c) politesse 1 s (≈ 3 min) ; (d) lire les avis seulement pour les retenues (`lire_avis="retenues"`). Aucune n'est activée : la fiabilité prime, et la fréquence de scan n'est pas décidée.

## 11. Limitations connues

- Partie authentifiée reportée : recherches sauvegardées / favoris du compte non lus (non nécessaires au connecteur).
- CPV par lot disponibles pour ~37 % des consultations alloties (avis XML au format national/libre) ; avis PDF/DOCX ignorés.
- Lieu par lot non codifié (texte libre) → pas de qualification de zone par lot.
- « France Métropolitaine » regroupe des chantiers AURA et hors AURA : toujours `possible`, à trier dans l'interface.
- Date limite par lot et statut par lot : non exposés par la plateforme (champs prévus, vides).
- `nb_questions` = compteur du bandeau d'onglets (le second compteur du gabarit est une constante « 5 »).
- Consultations à date « Indéterminée » (SAD) : `date_limite = None` ; leur clôture n'est détectable que par la fiche.
- `getDceDetails` (liste des fichiers d'un DCE) volontairement non utilisé (décision du 18/09) ; `robots.txt` du site (`Disallow: /`, `Crawl-delay: 10`) : collecte acceptée par le propriétaire avec 2 s de politesse.
- Aucune déduplication inter-plateformes (hors périmètre).
