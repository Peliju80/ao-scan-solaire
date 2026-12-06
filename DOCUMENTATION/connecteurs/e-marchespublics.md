# Connecteur e-marchespublics — brique de collecte (v0.2 hybride, 19/09/2026) — **VALIDÉ par le propriétaire le 19/09/2026 ; purge des anciens `emp:<n>-<n>` exécutée le 19/09/2026 (18:58)**

> v0.1 (19/09/2026, public seul, relayés conservés) validée puis **remplacée** par cette v0.2 après le ré-audit du 19/09/2026 (partie D de
> `DOCUMENTATION/audit/e-marchespublics/e-marchespublics-audit-technique.md`) : l'objet contenait parfois tout le texte de l'avis, les
> lots de plusieurs formats n'étaient pas lus, et les résultats « Abonné » polluaient la base.

Périmètre : **recherche publique** `www.e-marchespublics.com` (lecture seule, sans compte) **+ espace entreprise** `private.e-marchespublics.com`
en **lecture seule stricte** (« Mes alertes reçues », pages d'avis connectées) si `EMP_LOGIN` / `EMP_PASSWORD` sont dans `.env` — sinon
mode public seul. Sans retrait ni téléchargement de DCE/RC, **sans ouvrir la page Dossier** (le lien est lu et enregistré), sans favori,
corbeille, mémo, question, dépôt, sans modification d'alerte / profil / compte, sans migration SSO, sans recherche enregistrée, sans
interface, sans scheduler. Critères métier = **profil interne** `profils/metiers/carrelage-faiences-sols-chapes.json` (v2, inchangé) ; le
profil de veille du compte EMP n'est ni lu ni copié (ses résultats — « Mes alertes reçues » — sont une source complémentaire).

Le scan n'utilise que du code classique : HTTP (`requests`) + parsing (bibliothèque standard) + règles locales + fuzzy local + SQLite.
**Aucun LLM, aucune API d'IA.** **Aucun contournement** du quota / reCAPTCHA (une seule session de chaque côté, la 21e page n'est jamais demandée).

## 1. Décisions du propriétaire (19/09/2026) appliquées

| Décision | Application |
|---|---|
| Exclusion **totale** des « Abonné » | tout identifiant `26-…` (ou `<n>-<n>`) de la recherche publique est écarté à la liste (`relayes_exclus`) ; les lignes Source = Abonné des alertes ne laissent qu'un compteur (`abonne_ignores`) ; `option_payante.html` n'est jamais appelé ; `ClientEmpPrive.ouvrir_avis()` refuse un identifiant non entier |
| Anciens `emp:26-…` en base | **purge ponctuelle exécutée le 19/09/2026 à 18:58** (`scripts/purger_emp_relayes.py --executer`) : sauvegarde `donnees/ao.sqlite.2026-09-19_185850.avant-purge-emp-relayes.bak`, 89 consultations + 191 observations + 89 versions + 1 avis_utilisateur retirées, 89 lignes `suppressions`, 393 → 304 consultations (EMP 129 → 40), integrity ok ; le connecteur n'émet plus ces clés |
| URL principale | `url_fiche` = **Dossier** (`…/dossier_de_consultation_electronique_<uuid>.html`, sans `?ong=`) pour un Gratuit hébergé en cours ; sinon avis public (natif connu publiquement) ou avis connecté (`…/societe/avis_<id>.html`) ; `complement.url_publique`, `url_avis_prive`, `url_dossier`, `url_source_externe` conservées |
| Dossier jamais ouvert | liste blanche du client privé : `dossier_de_consultation`, `getfile`, `dce`… refusés avant envoi ; `stats.dossiers_ouverts` (toujours `False`) et `ClientEmpPrive.journal` en font la preuve |
| Objet | `objet` = « Intitulé du marché », « Objet du marché », « Objet de la consultation », « Objet », eForms « Titre » — **jamais le texte intégral** (`None` sinon) ; texte dans `complement.texte_avis`, « Description succincte » dans `complement.description` ; les anciens objets = texte de la base sont corrigés **hors ligne** au scan suivant (24 MODIFIE observés sur la copie de test) |
| Lots | formats : `Lot N° 17 -`, `Lot 1 :`, `Lot(s) 9`, `LOT <nom> Classification CPV : …` (sans numéro → `numero = None`), FNS `Description du lot : Lot 08 : … CPV - Objet principal : … Lieu d'exécution du lot`, `Désignation des lots : 02 - …`, tableau `Lot(s) / Désignation / Estimation`, `- Lot 1 “…”`, infobulle `- Lot k : …` / `LOT N° 01 - …` ; un lot ≤ 200 caractères, jamais un paragraphe ; « lots pertinents » = `profil.lots_correspondants` (intitulé ou CPV correspondant) |
| Espace connecté | connexion ancien mode (`login`/`pwd`), `rub=alertes_recues&page=N`, `avis_<id>.html` : **rien d'autre** (listes blanche + noire d'URLs et de paramètres) |
| Identifiants | `.env` seulement, lus au moment du scan, jamais journalisés ni dans les messages d'erreur ; sans identifiants → mode public |
| Quota | compteur **commun** `CompteurQuota` public + connecté, ≤ 20 pages d'avis par scan ; la pagination des alertes n'y compte pas |
| Rectificatifs | lien Rectificatif des cartes publiques (champ certain `avis`), lignes RECT des alertes (`avis[].source = "alertes"`), date limite des cartes et des alertes, relecture de l'avis si la carte change ; aucun Dossier ouvert pour chercher des fichiers |

## 2. Fichiers

```
src/ao_collecte/
├── emp/
│   ├── plateforme.py       + URLs de l'espace privé (connexion, alertes, avis_<id>, url_dossier(uuid) — construite, jamais ouverte), uuid_dossier(href)
│   ├── client.py           ClientEmp (public, inchangé) + CompteurQuota partagé (réservation avant envoi, reCAPTCHA → arrêt commun)
│   ├── prive.py            NOUVEAU — ClientEmpPrive : identifiants .env (IdentifiantsAbsents), connexion ancien mode, page_alertes(n), ouvrir_avis(id)
│   │                       sous quota commun, listes blanche/noire, détection session perdue / CAPTCHA, journal (preuve des URLs visitées)
│   ├── parse_alertes.py    NOUVEAU — lignes « Mes alertes reçues » → LigneAlerte (source, id, dept, parution, organisme, objet, type/RECT,
│   │                       date fin, Clos, actions actives/grisées, UUID Dossier, infobulle → lots), a_page_suivante(), compteurs()
│   ├── parse_avis.py       objet/description propres, lots_depuis_texte() (tous formats), parser_avis_prive() (en-tête + FNS / classique / PDF-lien)
│   ├── dates.py            + mois en lettres (« 15 Octobre 2026 à 12:00 », « 21 septembre 2026 - 12:00 »)
│   ├── collecte.py         pipeline hybride (§3), exclusion des relayés, fusion des alertes, URLs, reprise connectée unique, stats
│   └── recherche.py, parse_liste.py, lieux.py   inchangés
├── connecteurs/emp.py      collecter_emp(…, client_prive=None) ; client connecté implicite seulement pour un usage réel (jamais avec un client simulé)
scripts/collecter.py        `emp [--quota N] [--sans-avis] [--sans-compte]` ; bilan compte / alertes / quota / Dossier ouvert / objets = texte
scripts/purger_emp_relayes.py   NOUVEAU — purge ciblée des emp:<n>-<n> (plan / --executer)
profils/plateformes/emp.json, .env.example (commentaire EMP)
tests/test_emp.py (31, adaptés : 42 natifs) · tests/test_emp_prive.py (26, nouveaux) · tests/test_reel_emp.py (+1 réseau connecté)
tests/fixtures/emp/prive/   pages d'alertes réelles masquées (p1 Gratuit+Clos, p4 infobulle lots, p5 Abonné+RECT, p19 dernière), avis connectés
                            FNS (1182792, 1181798), relais presse classique (1183026) et relais FNS sans numéros de lots (1177356), page de connexion
```

Aucune table SQLite spécifique ; `suivi/`, `profil_metier.py`, `mpe/`, les autres connecteurs et `ao_app/` sont inchangés.

## 3. Fonctionnement exact d'un scan

```
1. GET page région AURA ; POST category=travaux ; POST where=[12 départements]           3 requêtes  (public, anonyme)
2. POST what=[<mot>] + pages, 8 formes (carrelage(s), faience(s), chape(s), sol(s))        ≈ 45 pages → union par identifiant, mots responsables
   → relayés « 26-… » ÉCARTÉS (relayes_exclus ≈ 90) → ≈ 42 candidats natifs
3. Espace connecté (si .env) : GET connexion + POST login → GET rub=alertes_recues&page=1…N   ≈ 21 requêtes, hors quota
   → lignes Gratuit (34 le 19/09 : 10 en cours, 24 closes) ; Abonné = compteur (149) ; fusion par identifiant (8) ;
     Gratuit en cours absent du public → candidat « veille_emp » (2 : Cuiseaux 71, Deux Alpes) ; Gratuit clos absent du public → ignoré (24)
4. Consultation par candidat : meilleur état connu repris de la base (détail lu, objet fiable, liens Dossier, prive_tente…)
5. Enrichissement sous quota commun (≤ 20) : P1 titre muet carrelage/faïence/chape ou veille ; P2 sol/sols seul ; P3 carte modifiée ;
   P4 natif qualifié par le titre ; P5 reprise connectée unique des avis publics « non disponible » / PDF / vide ;
   avis connecté de préférence (FNS structuré) ; page publique sinon ; repli public si le connecté échoue (sauf P5)
6. Parsing : objet (jamais le texte), description, référence, CPV, lots (tous formats), lieux, dates, liens externes, Dossier/Source de l'en-tête
7. URLs : url_fiche = Dossier | avis public | avis connecté ; url_avis = public | connecté
8. ProfilMetier v2 (recherche_serveur=True) → niveau confirme / non_confirme / candidat_incomplet ; lots pertinents = lots_correspondants
9. Empreintes ; suivi SQLite générique
```

## 4. Scans réels du 19/09/2026 (copie purgée de la base, jamais la vraie base)

| Mesure | Scan 1 (18:42) | Scan 2 (18:46) |
|---|---|---|
| Résultats bruts / candidats natifs / relayés exclus | 438 / **42** / **90** | idem |
| Compte | connecté ; 19 pages d'alertes, 183 lignes : **34 Gratuit** (24 clos, 9 hébergés EMP, 1 relais presse, 9 liens Dossier), **149 Abonné ignorés** | idem |
| Fusion alertes | 8 fusionnés, 2 ajoutés (1182792 Cuiseaux, 1178641 Deux Alpes), 24 clos ignorés | idem |
| Avis ouverts (quota 20) | **9** (tous connectés : 2 FNS, 1 HTML, **6 PDF HALPADES** = lien de téléchargement seulement, jamais suivi) | **0** |
| Niveaux | 35 confirmés (7 sols seulement), 2 non confirmés, 5 candidats incomplets (PDF) | idem |
| Lots / avec CPV / AO avec lots pertinents / avec Dossier | 323 / 141 / 33 / 11 | idem |
| Objets = texte intégral | **0** | 0 |
| Dossier ouvert / écriture | **non / aucune** | non / aucune |
| Suivi | 2 NOUVEAU, 16 IDENTIQUE, **24 MODIFIE** (correction hors ligne des objets ; 4 lots, 3 nb_lots, 2 cpv), 0 DISPARU | **42 IDENTIQUE** |
| Requêtes / durée | 80 (dont 30 compte) / 182 s | 71 (dont 21 compte) / 157 s |

Exemples : `1177356` (capture du propriétaire) — objet « TIGNIEU JAMEZIEU-OAP SUD SUD-CONSTRUCTION DE 38 LOGEMENTS LOCATIFS », 20 lots, **lots
pertinents : « Chapes Carrelage » (45262321) et « Sols souples » (45432110)** ; `1181798` Talloires — 19 lots (avis connecté, « non disponible » en
public), pertinents « Chape - carrelage - faïence », « Sols souples » ; `1182715` — 12 lots `Lot(s) n`, pertinents « Chapes - Carrelages - Faïences »,
« Sols souples » ; `1181360` — « CHAPES - CARRELAGES - FAIENCES » (45431000).

## 5. Limitations connues

- La veille EMP (source des alertes) ne voit pas les avis eForms dont les lots sont dans le corps : la recherche publique reste la découverte principale ; `1177356` n'est pas dans les alertes reçues.
- Les lignes Gratuit **closes** absentes du public ne sont pas ajoutées (`inclure_alertes_closes=False`) : les 24 AO morts n'encombrent pas la base.
- Avis PDF (HALPADES) : ni en public (base64) ni en connecté (lien de téléchargement) → `pdf_non_lu` durable (5 le 19/09) ; le lien Dossier est disponible.
- Catégorie d'une ligne d'alerte seule = « Travaux » par hypothèse (la veille est Travaux + « Non renseigné ») **[HYP]**.
- `url_fiche` = Dossier exige une session EMP dans le navigateur (302 vers la connexion sinon) ; le suffixe `?ong=` est retiré **[VÉRIF à l'usage]**.
- Doublons inter-plateformes accrus par les relais presse (`1182715` = Achatpublic, `1179864` = Ain) : moteur `rapprochement.py` inchangé, `url_source_externe` disponible.
- Ancien mode de connexion : si Dematis le coupe (SSO), la connexion échoue proprement → mode public + erreur dans les stats.
- Un RECT Gratuit dans les alertes n'a pas été observé (9 RECT, tous Abonné) **[VÉRIF]**.
