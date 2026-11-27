# Module `reports` — rapports internes agrégés

## 1. Objet

Le module `reports` produit des rapports de gestion agrégés à partir des données de quatre autres
modules de fond : `inventory` (parc d'équipements et stock), `support` (tickets et SLA), `staff`
(personnel et créneaux) et `ledger` (comptabilité). Chaque rapport filtre, regroupe, trie, calcule des
sous-totaux et des totaux, se pagine par curseur et peut être rendu en JSON ou en CSV au format exact
décrit ici. Le module permet aussi d'enregistrer des **définitions** de rapports (paramètres nommés,
avec dates relatives), de les rejouer, de les **planifier** et d'en consulter l'**historique
d'exécutions**.

Dépendances (`depends_on`) : `inventory`, `support`, `staff`, `ledger`. Le module **lit** leurs
données dans le même processus, au cours de ses propres opérations, et ne les modifie jamais. Les
lectures utilisées sont celles que chacun de ces modules décrit pour les autres modules (`inventory`
§9.2, `support` §9, `staff` §9, `ledger` §6) ; le §3 ci-dessous dit exactement ce que chaque rapport
en tire. Une mise en œuvre est libre de la forme technique de ces lectures, pas de leurs résultats.

Le module n'a **pas d'état propre** en dehors des définitions, de leurs planifications et de
l'historique d'exécutions : un rapport est recalculé à chaque appel à partir de l'état courant des
quatre modules et de l'instant `at` de la requête.

Le module compte 13 opérations :

| opération | rôle |
|---|---|
| `reports.asset_valuation` | valorisation du parc par catégorie à une date |
| `reports.stock_movements` | mouvements de stock par emplacement et par mois |
| `reports.sla_compliance` | respect des SLA par mois de création et par priorité |
| `reports.support_workload` | charge de support par agent |
| `reports.staff_hours` | heures et heures supplémentaires par employé et par semaine |
| `reports.payroll_cost` | coût estimé de la paie par semaine ou par employé |
| `reports.ledger_by_class` | balance par classe de comptes et par période |
| `reports.dashboard` | tableau de bord mensuel croisé des quatre modules |
| `reports.save_definition` | enregistre (ou remplace) une définition de rapport, planifiée ou non |
| `reports.list_definitions` | liste paginée des définitions |
| `reports.run_saved` | exécute une définition enregistrée |
| `reports.run_due` | exécute les définitions planifiées arrivées à échéance |
| `reports.history` | historique paginé des exécutions |

## 2. Conventions générales

### 2.1 Requêtes, réponses, horloge

- Chaque requête porte `op`, `args` et `at` (`'AAAA-MM-JJTHH:MM:SSZ'`, UTC). `at` est la **seule
  horloge** : aucune horloge système, aucun hasard, aucune dépendance à la locale ou au fuseau de
  l'hôte, aucune API `Intl`. On note **`today`** les 10 premiers caractères de `at` et **`month`** ses
  7 premiers caractères.
- Succès : `{ "ok": true, ... }`. Échec : `{ "ok": false, "error": "<CODE>" }`, sans autre champ et
  **sans aucun effet**.
- Les contrôles d'une opération sont faits dans l'ordre indiqué ; le premier qui échoue donne la
  réponse.
- Une réponse est comparée comme une valeur JSON : l'ordre des clés est indifférent, l'ordre des
  listes est significatif, une clé à `null` n'est pas une clé absente. Toutes les clés décrites sont
  toujours présentes.

### 2.2 Validation des arguments (toujours le premier contrôle)

Code `INVALID_ARGUMENT` si : `args` n'est pas un objet JSON ; `args` contient un champ non décrit pour
l'opération ; un champ obligatoire manque ; un champ a un mauvais type, un mauvais format ou sort de
ses bornes ; une contrainte croisée décrite comme telle n'est pas respectée. Un champ optionnel absent
prend sa valeur par défaut ; un champ optionnel présent à `null` est refusé, sauf mention « `null`
permis ». Un entier est un nombre JSON entier (`3.5`, `"3"`, `true` sont refusés). Les objets
imbriqués suivent les mêmes règles.

### 2.3 Types de base

| type | définition |
|---|---|
| `org` | chaîne conforme à `^[a-z0-9][a-z0-9_-]{0,31}$`. Cette forme est acceptée par les quatre modules lus ; une organisation inconnue d'un module se lit comme vide dans ce module. |
| identifiant d'inventaire | `^[A-Za-z0-9_-]{1,32}$` (même règle que `category_id` et `item_id` d'`inventory`). |
| identifiant d'employé | `^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$` (même règle que `employee_id` de `staff`). |
| emplacement | `^[A-Za-z0-9_-]{1,16}$`, **normalisé** : les lettres ASCII `a-z` sont mises en majuscules (`"dc1"` → `"DC1"`), comme dans `inventory`. |
| identifiant de définition | `^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$`, sensible à la casse. |
| instant | `'AAAA-MM-JJTHH:MM:SSZ'` : date valide d'année 2000 à 2099, heures 00–23, minutes et secondes 00–59. |
| date | `'AAAA-MM-JJ'`, date réelle du calendrier grégorien, année 2000 à 2099 (`2026-02-29` refusé) ; ou valeur relative (§2.4). |
| mois | `'AAAA-MM'`, mois 01 à 12, année 2000 à 2099 ; ou valeur relative (§2.4). Les périodes comptables de `ledger` sont des mois. |
| semaine | `'AAAA-Www'`, semaine ISO 8601 **existante** (règle de `staff` §2.5 : `2026-W53` existe, `2025-W53` non), année ISO 2000 à 2099 ; ou valeur relative (§2.4). |

Comparaison de chaînes : par points de code (tous les identifiants sont ASCII). Dates, mois, instants
et semaines, dans ces formats fixes, se comparent comme chaînes ; c'est l'ordre chronologique.

### 2.4 Valeurs temporelles relatives

Partout où un argument (ou un paramètre de définition) est de type date, mois ou semaine, il peut
aussi être une **valeur relative**, résolue avec l'instant `at` de la requête qui exécute le rapport :

| type | valeur relative | résolution |
|---|---|---|
| date | `@today` ou `@today-N`, N de 1 à 3660 | `today − N` jours |
| date | `@eom` ou `@eom-N`, N de 1 à 120 | dernier jour du mois `month − N mois` (`@eom` : dernier jour du mois de `today`) |
| mois | `@month` ou `@month-N`, N de 1 à 120 | `month − N mois` |
| semaine | `@week` ou `@week-N`, N de 1 à 520 | semaine ISO du jour `L − 7N`, où `L` est le lundi de la semaine ISO de `today` |

`N` s'écrit en décimal sans zéro de tête (`@month-01` est refusé) ; sans suffixe, `N = 0`. Toute
autre chaîne commençant par `@`, ou un `N` hors bornes, est `INVALID_ARGUMENT`. Exemples avec
`at = 2026-11-15T12:00:00Z` : `@today-30` → `2026-10-16` ; `@eom-1` → `2026-10-31` ; `@month-11` →
`2025-12` ; `@week` → `2026-W46` ; `@week-2` → `2026-W44`.

Une valeur résolue dont l'année (l'année ISO pour une semaine) sort de 2000–2099 donne
`OUT_OF_RANGE` (§2.9, étape 2). Les rapports rendent toujours les valeurs **résolues** (§2.8).

### 2.5 Arrondi

`arrondi(n / d) = floor((2·n + d) / (2·d))` pour des entiers `n ≥ 0`, `d > 0` (demi vers le haut).
C'est la seule règle d'arrondi du module ; elle s'applique sur des entiers exacts, au moment précis
indiqué pour chaque grandeur. Les montants sont des **centimes entiers** ; les taux et parts sont en
**points de base** (`bp`, 1 bp = 0,01 %).

### 2.6 Format CSV commun

Tout rapport accepte `format: "csv"`. Le texte CSV suit exactement ces règles :

- encodage : la chaîne JSON de la réponse (aucun BOM) ;
- séparateur : la virgule `,` ; aucune espace ajoutée autour des champs ;
- fins de ligne : **CRLF** (`\r\n`) après **chaque** ligne, en-tête et dernière ligne comprises ;
- première ligne : l'en-tête, noms de colonnes donnés pour chaque rapport, dans l'ordre donné ;
- première colonne de chaque ligne de données : `row_type`, qui vaut `detail` (ligne de détail),
  `subtotal` (sous-total d'un groupe) ou `total` (ligne finale, toujours présente, même sans détail) ;
- guillemets : un champ qui contient `,`, `"`, CR (U+000D) ou LF (U+000A) est entouré de guillemets
  doubles et chacun de ses `"` est doublé ; tout autre champ est écrit tel quel (pas de guillemets) ;
- valeur `null`, ou colonne sans objet pour la ligne (par exemple le mois d'une ligne de
  sous-total) : champ vide ;
- entiers (effectifs, quantités, minutes, classes) : décimal, signe `-` s'il est négatif, sans zéro de
  tête ni séparateur de milliers ;
- **montant** (colonnes `cost`, `debit`, `revenue`…, issues de `*_cents`) : `[-]E.CC` où `E` est
  `floor(|c| / 100)` en décimal et `CC` les deux chiffres de `|c| mod 100` ; `-` si `c < 0`.
  `123456` → `1234.56` ; `-5` → `-0.05` ; `0` → `0.00` ;
- **pourcentage** (colonnes `*_pct`, issues de `*_bp`) : même écriture que le montant appliquée au
  nombre de bp (`3333` → `33.33` ; `10000` → `100.00`) ; vide si `null` ;
- **heures** (colonnes `*_hours`, issues de minutes `m ≥ 0`) : `h = arrondi(m × 100 / 60)` centièmes
  d'heure, écrits comme un montant (`450` min → `7.50` ; `25` min → `0.42` ; `930` → `15.50`) ;
- textes (noms, libellés) : tels que rendus par le module d'origine (déjà normalisés), soumis à la
  règle des guillemets.

En CSV, il n'y a pas de pagination : toutes les lignes sont rendues.

### 2.7 Pagination des rapports

Les rapports, sauf `dashboard`, acceptent `limit` (entier 1 à 100, défaut 50) et `cursor`, qui ne
s'appliquent qu'au format JSON. Contrainte croisée : `format: "csv"` avec `limit` ou `cursor`
présent est `INVALID_ARGUMENT`.

Le curseur est une chaîne `r:<n>` où `<n>` est un entier décimal de 1 à 9 999 999 sans zéro de tête
(expression `^r:[1-9][0-9]{0,6}$`) : le rang (à partir de 0) de la première ligne de la page dans la
liste complète `rows` du rapport. Sans curseur, `n = 0`. Après les contrôles métier, si
`n > row_count` : `OUT_OF_RANGE` ; sinon la page est `rows[n … n + limit − 1]` (vide si
`n = row_count`). `next_cursor` vaut `r:<n + limit>` si `n + limit < row_count`, sinon `null`.

Les sous-totaux et totaux portent **toujours** sur toutes les lignes du rapport, jamais sur la seule
page. Le rapport étant recalculé à chaque appel, une page suivante reflète l'état au moment de son
propre appel.

### 2.8 Forme commune des réponses de rapport

Format JSON :

    { "ok": true, "report": "<nom court>", "generated_at": <at>, "params": { ... },
      "format": "json", "row_count": <entier>, "rows": [ ... ], "next_cursor": <chaîne | null>,
      <sous-totaux propres au rapport>, "totals": { ... } }

Format CSV :

    { "ok": true, "report": "<nom court>", "generated_at": <at>, "params": { ... },
      "format": "csv", "row_count": <entier>, "csv": <texte> }

- `report` : le nom de l'opération sans le préfixe `reports.` (ex. `"asset_valuation"`) ;
- `params` : **tous** les paramètres du rapport (les arguments de son tableau, sauf `org`, `format`,
  `limit`, `cursor`), valeurs par défaut appliquées et valeurs relatives résolues ; un paramètre
  optionnel absent sans valeur par défaut vaut `null` ; un emplacement est rendu normalisé ;
- `row_count` : nombre total de lignes de détail du rapport (toutes pages) ; c'est aussi le nombre de
  lignes `detail` du CSV.

### 2.9 Ordre commun des contrôles d'un rapport

1. `INVALID_ARGUMENT` : forme (§2.2), y compris la contrainte de §2.7 ;
2. `OUT_OF_RANGE` : une valeur relative se résout hors des années 2000–2099 (§2.4) ;
3. `OUT_OF_RANGE` : contrôles d'intervalle propres au rapport (bornes inversées, intervalle trop long) ;
4. `NOT_FOUND` : entité désignée inconnue (propre au rapport) ;
5. `OUT_OF_RANGE` : curseur au-delà de `row_count` (§2.7).

Les intervalles se mesurent ainsi : un intervalle de mois `[a, b]` compte
`(aa(b)×12 + mm(b)) − (aa(a)×12 + mm(a)) + 1` mois ; un intervalle de semaines `[a, b]` compte
`(lundi(b) − lundi(a)) / 7 + 1` semaines, `lundi(w)` étant le lundi de la semaine ISO `w`
(`staff` §2.5). Les bornes inversées se jugent après résolution des valeurs relatives.

## 3. Données lues dans les autres modules

Toutes les lectures se font avec l'`org` de la requête et, quand c'est utile, l'instant `at` de la
requête. Elles reflètent l'état courant du module lu (les effets de toutes les requêtes déjà
traitées, quel que soit leur module).

### 3.1 `inventory`

- **Catégories** : la liste de `inventory.list_categories` (`inventory` §5.2) : pour chaque
  catégorie `category_id`, `name`, `parent_id`, `depth`. La **catégorie racine** d'une catégorie est
  celle qu'on atteint en remontant les `parent_id` jusqu'à une catégorie de `parent_id` `null`
  (profondeur 1).
- **Équipements valorisés à une date `d`** : les équipements **comptés à `d`** au sens d'`inventory`
  §4.5 (en service à `d` et non sortis à `d`), éventuellement restreints à une catégorie et à ses
  descendantes, avec pour chacun `category_id`, `method`, `cost_cents`, et `accumulated_cents`,
  `book_value_cents` de la valorisation à `d` (`inventory` §4.4). C'est exactement la population et
  les montants de `inventory.valuation` à `as_of = d`.
- **Mouvements** : les mouvements d'`inventory` §3.3 (`movement_id`, `item_id`, `kind`, `location`,
  `to_location`, `quantity`, `delta`, `at`), filtrés par `item_id` et par intervalle d'instants
  `from <= at < to`.
- **Existence d'un équipement** : un `item_id` existe s'il désigne un équipement de l'organisation,
  quel que soit son statut (y compris sorti).

### 3.2 `support`

Pour chaque ticket de l'organisation, les valeurs que rendrait `support.get_ticket` **à l'instant
`at` de la requête de rapport** (`support` §5, §6) : `ticket_id`, `status`, `priority` (courante),
`assignee`, `escalation_level`, `created_at`, `resolved_at`, l'état de première réponse
(`sla.first_response.state`), l'état de résolution (`sla.resolution.state`) et
`sla.resolution.elapsed_minutes`. On note **`sla_met`** le booléen « aucun des deux états ne vaut
`"breached"` » (`support` §9).

Le **mois de création** d'un ticket est les 7 premiers caractères de `created_at` (mois **UTC** ; le
décalage horaire de l'organisation n'intervient pas, contrairement à `support.metrics`). Sa **date de
création** est les 10 premiers caractères de `created_at`.

### 3.3 `staff`

- **Employés** : pour chaque employé, `employee_id`, `name`, `status`, `contract_minutes`,
  `hourly_rate_cents` **courants** (`staff` §3.2). Un employé n'est jamais supprimé.
- **Heures hebdomadaires** : un élément par couple (employé, semaine ISO) ayant au moins un créneau :
  `shift_count` (nombre de créneaux de l'employé dont la semaine est cette semaine), `worked_minutes`
  (somme de leurs `worked_minutes`, tout le temps d'un créneau comptant dans la semaine de sa date de
  début, `staff` §3.3), `regular_minutes = min(worked, contract_minutes courant)` et
  `overtime_minutes = max(0, worked − contract_minutes courant)` — mêmes valeurs que
  `staff.week_schedule` (`staff` §8.1, §9).
- Le **mois d'une semaine ISO** est le mois de son jeudi (`lundi + 3` jours).

### 3.4 `ledger`

Seules les écritures **validées** comptent (`ledger` §3.4) ; les brouillons sont ignorés.

- **Comptes** : tous les comptes de l'organisation, archivés compris : `code`, `name`, `type`
  (`ledger` §3.1). La **classe** d'un compte est le premier chiffre de son code (1 à 9).
- **Solde d'un compte à une date `d`** : solde signé positif au débit (`ledger` §2.4) des lignes
  validées du compte de date `<= d`.
- **Mouvements d'une période `p`** : pour un compte, la somme des montants au débit et la somme des
  montants au crédit de ses lignes validées dont la date est dans le mois `p`.

## 4. Modèle de données propre

L'état est partitionné par `org` ; une organisation existe implicitement dès la première écriture
réussie (une définition). Une organisation inconnue se lit comme vide.

### 4.1 Définition

| champ | type | règle |
|---|---|---|
| `definition_id` | identifiant de définition | unique dans l'organisation ; jamais supprimée |
| `report` | nom court d'un des 8 rapports | |
| `title` | texte 1–80 | normalisé (§4.4) ; défaut : `definition_id` |
| `params` | objet | paramètres du rapport, **stockés tels que fournis** (valeurs relatives non résolues, emplacement non normalisé, aucun défaut ajouté) |
| `version` | entier ≥ 1 | 1 à la création, +1 à chaque remplacement |
| `schedule` | planification ou `null` | §4.2 |
| `created_at`, `updated_at` | instant | `at` de la création ; `at` du dernier enregistrement |
| `run_count` | entier | nombre d'exécutions enregistrées pour cette définition (toutes, y compris celles sorties de l'historique) |
| `last_run_at` | instant ou `null` | `at` de la dernière exécution enregistrée |

Au plus **50 définitions** par organisation.

Vue d'une définition (« vue définition ») :

    { "definition_id", "report", "title", "params", "version",
      "schedule": { "every", "start", "next_run" } | null,
      "created_at", "updated_at", "run_count", "last_run_at" }

### 4.2 Planification

Une planification est `{ "every": "day" | "week" | "month", "start": <instant> }`. Ses **occurrences**
sont, pour `k = 0, 1, 2, …` :
- `day` : `start + k` jours ; `week` : `start + 7k` jours (même heure) ;
- `month` : la date de `start` plus `k` mois par la règle `ajout_mois` d'`inventory` §2.6 (même jour
  du mois, ou dernier jour du mois d'arrivée s'il n'existe pas), **toujours calculée depuis `start`**,
  à la même heure. Ex. `start = 2026-01-31T00:00:00Z` : `2026-02-28T00:00:00Z`,
  `2026-03-31T00:00:00Z`, …, `2026-11-30T00:00:00Z`, `2026-12-31T00:00:00Z`.

La définition mémorise sa **prochaine occurrence** `next_run`. À l'enregistrement, `next_run` est la
plus petite occurrence **`>= at`**. Après une exécution planifiée à l'instant `at`, `next_run` devient
la plus petite occurrence **`> at`**. Une définition est **due** à l'instant `at` si elle a une
planification et `next_run <= at`.

### 4.3 Exécution (historique)

| champ | type | règle |
|---|---|---|
| `run_id` | `"RUN-"` + numéro | compteur par organisation, à partir de 1, écrit sur 6 chiffres au moins avec zéros en tête (`RUN-000001`, …, `RUN-1000000`) ; jamais réattribué |
| `definition_id`, `version`, `report` | | de la définition au moment de l'exécution |
| `trigger` | `"manual"` \| `"schedule"` | `run_saved` ou `run_due` |
| `scheduled_for` | instant ou `null` | occurrence exécutée (`null` pour `manual`) |
| `at` | instant | `at` de la requête |
| `status` | `"ok"` \| `"error"` | |
| `error` | code ou `null` | code d'échec du rapport (seulement pour `run_due`) |
| `row_count` | entier ou `null` | `row_count` du rapport ; `null` si `status = "error"` |

L'historique d'une organisation garde les **100** exécutions les plus récentes : enregistrer la 101e
retire la plus ancienne (plus petit numéro). Les numéros continuent sans réutilisation.

Vue d'une exécution : les dix champs ci-dessus, exactement.

### 4.4 Normalisation du titre

NFC ; chaque suite de caractères parmi U+0009, U+000A, U+000D, U+0020 devient une espace U+0020 ;
espaces initiale et finale retirées ; refus (`INVALID_ARGUMENT`) s'il reste un caractère de U+0000 à
U+001F ou U+007F ; longueur 1 à 80 points de code après normalisation.

## 5. Les rapports

Chaque rapport prend `org` (obligatoire), ses paramètres propres et `format` (`"json"` | `"csv"`,
défaut `"json"`), plus `limit` et `cursor` (§2.7) sauf `dashboard`. Les contrôles suivent §2.9 ;
seules les étapes 3 et 4 propres au rapport sont indiquées (une étape non mentionnée n'existe pas pour
ce rapport).

### 5.1 `reports.asset_valuation` — valorisation du parc par catégorie

Paramètres :
- `as_of` : date, défaut `"@today"` ;
- `category_id` : identifiant d'inventaire, optionnel : restreint aux équipements de cette catégorie
  et de ses descendantes ;
- `group_by` : `"category"` (catégorie directe de l'équipement) | `"root"` (catégorie racine), défaut
  `"category"` ;
- `sort` : `"category"` | `"book_value"`, défaut `"category"`.

Contrôles propres : 4. `NOT_FOUND` : `category_id` fourni et absent des catégories de l'organisation.

Population : les équipements valorisés à `as_of` (§3.1). Une ligne par catégorie de regroupement
ayant au moins un équipement :

    { "category_id", "name", "depth", "count", "cost_cents", "accumulated_cents",
      "book_value_cents", "depreciation_bp" }

`name` et `depth` sont ceux de la catégorie de regroupement ; `count` le nombre d'équipements ;
les trois montants sont des sommes ; `depreciation_bp = arrondi(accumulated × 10000 / cost)` calculé
**sur les sommes** de la ligne, `null` si `cost_cents = 0`.

Tri : `sort = "category"` : `category_id` croissant ; `sort = "book_value"` : `book_value_cents`
décroissant, puis `category_id` croissant.

Sous-totaux : `by_method`, exactement trois éléments dans l'ordre `linear`, `declining`, `none` :
`{ "method", "count", "cost_cents", "accumulated_cents", "book_value_cents", "depreciation_bp" }`
(méthode effective de l'équipement ; zéros et `null` si aucun). Totaux : `{ "count", "cost_cents",
"accumulated_cents", "book_value_cents", "depreciation_bp" }` sur toute la population.

CSV : `row_type,category_id,name,count,cost,accumulated,book_value,depreciation_pct` ; une ligne
`detail` par ligne du rapport dans l'ordre du tri, puis une ligne `total` (`category_id` et `name`
vides). `depth` et `by_method` n'apparaissent pas en CSV.

Erreurs : `INVALID_ARGUMENT`, `OUT_OF_RANGE`, `NOT_FOUND`.

### 5.2 `reports.stock_movements` — mouvements par emplacement et par mois

Paramètres : `from_month`, `to_month` : mois, obligatoires ; `location` : emplacement, optionnel ;
`item_id` : identifiant d'inventaire, optionnel.

Contrôles propres : 3. `OUT_OF_RANGE` : `from_month > to_month`, ou l'intervalle compte plus de
24 mois ; 4. `NOT_FOUND` : `item_id` fourni et inconnu (§3.1).

Population : les mouvements (§3.1) dont `at` est dans `[from_month-01T00:00:00Z,
<mois suivant to_month>-01T00:00:00Z)`, restreints à `item_id` s'il est fourni. Chaque mouvement
contribue à une ou deux **cellules** (emplacement, mois), le mois étant les 7 premiers caractères de
son `at` :

| `kind` | contribution |
|---|---|
| `initial`, `receipt` | cellule (`location`) : `in_qty += quantity` |
| `issue` | cellule (`location`) : `out_qty += quantity` |
| `transfer` | cellule (`location`) : `transfer_out += quantity` ; cellule (`to_location`) : `transfer_in += quantity` |
| `adjustment` | cellule (`location`) : `adjustment += delta` (signé) |
| `disposal` | cellule (`location`) : `disposed += quantity` |

`movements` d'une cellule compte les mouvements qui y contribuent (un transfert compte une fois dans
chacune de ses deux cellules). `net = in_qty + transfer_in + adjustment − out_qty − transfer_out −
disposed`. Si `location` est fourni, seules les cellules de cet emplacement (normalisé) sont gardées
(un transfert y apparaît donc par sa seule moitié). Une cellule sans mouvement n'existe pas.

Ligne : `{ "location", "month", "movements", "in_qty", "out_qty", "transfer_in", "transfer_out",
"adjustment", "disposed", "net" }`. Tri : `location` puis `month` croissants.

Sous-totaux : `by_location`, un élément par emplacement présent, par `location` croissant :
`{ "location", <les huit grandeurs sommées> }`. Totaux : les huit grandeurs sommées sur toutes les
lignes (sans `location`).

CSV : `row_type,location,month,movements,in,out,transfer_in,transfer_out,adjustment,disposed,net`.
Pour chaque emplacement dans l'ordre : ses lignes `detail`, puis une ligne `subtotal` (mois vide) ;
enfin une ligne `total` (emplacement et mois vides).

Erreurs : `INVALID_ARGUMENT`, `OUT_OF_RANGE`, `NOT_FOUND`.

### 5.3 `reports.sla_compliance` — respect des SLA par mois et par priorité

Paramètres : `from_month`, `to_month` : mois, obligatoires ; `priority` : `"low"` | `"normal"` |
`"high"` | `"urgent"`, optionnel (priorité **courante**).

Contrôles propres : 3. `OUT_OF_RANGE` : `from_month > to_month`, ou plus de 24 mois.

Population : les tickets (§3.2) dont le mois de création est dans `[from_month, to_month]` et, si
`priority` est fourni, de cette priorité. États SLA calculés à `at`. Une ligne par couple (mois de
création, priorité) ayant au moins un ticket :

    { "month", "priority", "tickets", "first_response_met", "first_response_breached",
      "resolution_met", "resolution_breached", "sla_met", "compliance_bp", "avg_resolution_minutes" }

- `first_response_met` / `first_response_breached` : tickets dont l'état de première réponse vaut
  `"met"` / `"breached"` (les états `running` et `cancelled` ne sont comptés nulle part) ; de même
  pour la résolution (`running`, `paused`, `cancelled` non comptés) ;
- `sla_met` : nombre de tickets ayant `sla_met` vrai ;
- `compliance_bp = arrondi(sla_met × 10000 / tickets)` ;
- `avg_resolution_minutes` : sur les `n` tickets dont `resolved_at` n'est pas `null`,
  `arrondi(Σ elapsed_minutes / n)` ; `null` si `n = 0`.

Tri : `month` croissant, puis priorité dans l'ordre `low`, `normal`, `high`, `urgent` (et non
alphabétique).

Sous-totaux : `by_month`, un élément par mois présent, par mois croissant, mêmes champs sans
`priority`. Totaux : mêmes champs sans `month` ni `priority`. `compliance_bp` et
`avg_resolution_minutes` d'un sous-total ou du total se calculent sur ses propres effectifs et sommes
(jamais en moyennant les lignes).

CSV : `row_type,month,priority,tickets,fr_met,fr_breached,res_met,res_breached,sla_met,compliance_pct,avg_resolution_minutes`.
Pour chaque mois : ses lignes `detail`, puis une ligne `subtotal` (priorité vide) ; enfin `total`
(mois et priorité vides).

Erreurs : `INVALID_ARGUMENT`, `OUT_OF_RANGE`.

### 5.4 `reports.support_workload` — charge de support par agent

Paramètres : `created_from`, `created_to` : dates, optionnelles (bornes incluses sur la date de
création, chacune ignorée si absente) ; `sort` : `"assignee"` | `"active"` | `"breached"`, défaut
`"assignee"`.

Contrôles propres : 3. `OUT_OF_RANGE` : les deux bornes sont fournies et `created_from > created_to`.

Population : les tickets (§3.2) dont la date de création est dans les bornes. Une ligne par valeur
d'`assignee` (courant) ayant au moins un ticket, y compris `null` (tickets non affectés) :

    { "assignee", "tickets", "active", "resolved", "cancelled", "breached", "escalated",
      "avg_resolution_minutes", "share_bp" }

- `active` : statut `new`, `open` ou `pending` ; `resolved` : statut `resolved` ou `closed` ;
  `cancelled` : statut `cancelled` (donc `tickets = active + resolved + cancelled`) ;
- `breached` : tickets dont `sla_met` est faux ; `escalated` : `escalation_level > 0` ;
- `avg_resolution_minutes` : comme en §5.3 ;
- `share_bp = arrondi(tickets × 10000 / T)`, `T` étant le nombre total de tickets de la population
  (la somme des parts peut s'écarter de 10000 à cause des arrondis).

Tri : les lignes d'`assignee` non `null` d'abord, selon `sort` : `"assignee"` : `assignee` croissant ;
`"active"` : `active` décroissant puis `assignee` croissant ; `"breached"` : `breached` décroissant
puis `assignee` croissant. La ligne `assignee = null`, si elle existe, est **toujours la dernière**.

Totaux : `{ "tickets", "active", "resolved", "cancelled", "breached", "escalated",
"avg_resolution_minutes" }` (pas de `share_bp`).

CSV : `row_type,assignee,tickets,active,resolved,cancelled,breached,escalated,avg_resolution_minutes,share_pct` ;
lignes `detail` (`assignee` vide pour `null`), puis `total` (`assignee` et `share_pct` vides).

Erreurs : `INVALID_ARGUMENT`, `OUT_OF_RANGE`.

### 5.5 `reports.staff_hours` — heures par employé et par semaine

Paramètres : `from_week`, `to_week` : semaines, obligatoires ; `employee_id` : identifiant
d'employé, optionnel ; `status` : `"active"` | `"inactive"`, optionnel (statut courant).

Contrôles propres : 3. `OUT_OF_RANGE` : `from_week > to_week`, ou plus de 26 semaines ;
4. `NOT_FOUND` : `employee_id` fourni et absent des employés de l'organisation.

Lignes : les heures hebdomadaires (§3.3) dont la semaine est dans `[from_week, to_week]`, filtrées par
`employee_id` et par `status` de l'employé :

    { "employee_id", "name", "week", "shift_count", "worked_minutes", "regular_minutes", "overtime_minutes" }

Tri : `employee_id` puis `week` croissants. Un couple sans créneau n'a pas de ligne.

Sous-totaux :
- `by_employee`, par `employee_id` croissant : `{ "employee_id", "name", "weeks" (nombre de lignes
  de l'employé), "shift_count", "worked_minutes", "regular_minutes", "overtime_minutes" }` ;
- `by_week`, par `week` croissante : `{ "week", "employees" (nombre de lignes de la semaine),
  "shift_count", "worked_minutes", "regular_minutes", "overtime_minutes" }`.

Totaux : `{ "weeks" (nombre de semaines distinctes présentes), "shift_count", "worked_minutes",
"regular_minutes", "overtime_minutes" }`.

CSV : `row_type,employee_id,name,week,shifts,worked_hours,regular_hours,overtime_hours` ; pour chaque
employé ses lignes `detail` puis un `subtotal` (semaine vide) ; enfin `total` (`employee_id`, `name`,
`week` vides). `by_week` n'apparaît pas en CSV.

Erreurs : `INVALID_ARGUMENT`, `OUT_OF_RANGE`, `NOT_FOUND`.

### 5.6 `reports.payroll_cost` — coût estimé de la paie

Ce rapport est une **estimation** propre à `reports` : il valorise toutes les heures supplémentaires
à un taux unique et n'applique pas les deux paliers de `staff.timesheet` ; ses montants peuvent donc
différer de ceux de `staff`.

Paramètres : `from_week`, `to_week` : semaines, obligatoires ; `overtime_premium_pct` : entier 100 à
300, défaut 125 ; `employer_charge_bp` : entier 0 à 10000, défaut 0 ; `group_by` : `"week"` |
`"employee"`, défaut `"week"`.

Contrôles propres : 3. `OUT_OF_RANGE` : `from_week > to_week`, ou plus de 26 semaines.

Calcul, pour chaque couple (employé, semaine) des heures hebdomadaires (§3.3) de semaine dans
l'intervalle, avec `r` = `hourly_rate_cents` **courant** de l'employé, `R` = `regular_minutes`,
`O` = `overtime_minutes`, `p` = `overtime_premium_pct`, `c` = `employer_charge_bp` :
- `regular_pay_cents = arrondi(r × R / 60)` ;
- `overtime_pay_cents = arrondi(r × O × p / 6000)` ;
- `gross_cents = regular_pay_cents + overtime_pay_cents` ;
- `charges_cents = arrondi(gross_cents × c / 10000)` ;
- `cost_cents = gross_cents + charges_cents`.

Les arrondis se font **par couple** ; les lignes additionnent ensuite les couples. Une ligne par
semaine (`group_by = "week"`) ou par employé (`"employee"`) ayant au moins un couple :

    group_by "week"     : { "week", "lines", ... }
    group_by "employee" : { "employee_id", "name", "lines", ... }
    ... = "worked_minutes", "overtime_minutes", "regular_pay_cents", "overtime_pay_cents",
          "gross_cents", "charges_cents", "cost_cents", "avg_hourly_cost_cents"

`lines` est le nombre de couples ; `worked_minutes` et `overtime_minutes` sont des sommes ;
`avg_hourly_cost_cents = arrondi(cost_cents × 60 / worked_minutes)` sur les sommes de la ligne,
`null` si `worked_minutes = 0`. Tri : `week` ou `employee_id` croissant. Totaux : `{ "lines",
"worked_minutes", "overtime_minutes", "regular_pay_cents", "overtime_pay_cents", "gross_cents",
"charges_cents", "cost_cents", "avg_hourly_cost_cents" }` (sommes, et moyenne recalculée).

CSV : `group_by = "week"` : `row_type,week,lines,worked_hours,overtime_hours,regular_pay,overtime_pay,gross,charges,cost,avg_hourly_cost` ;
`group_by = "employee"` : `row_type,employee_id,name,lines,worked_hours,overtime_hours,regular_pay,overtime_pay,gross,charges,cost,avg_hourly_cost`.
Lignes `detail` puis `total` (colonnes d'identification vides). `avg_hourly_cost` est un montant.

Erreurs : `INVALID_ARGUMENT`, `OUT_OF_RANGE`.

### 5.7 `reports.ledger_by_class` — balance par classe et par période

Paramètres : `from_period`, `to_period` : mois, obligatoires ; `class` : entier 1 à 9, optionnel ;
`include_zero` : booléen, défaut `false`.

Contrôles propres : 3. `OUT_OF_RANGE` : `from_period > to_period`, ou plus de 24 mois.

Classes considérées : les classes (§3.4) d'au moins un compte de l'organisation (archivés compris),
restreintes à `class` s'il est fourni, par ordre croissant. Libellés fixes :

| classe | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 |
|---|---|---|---|---|---|---|---|---|---|
| `label` | `Capitaux` | `Immobilisations` | `Stocks` | `Tiers` | `Financier` | `Charges` | `Produits` | `Comptes spéciaux` | `Analytique` |

Pour une classe `K` et chaque période `p` de `from_period` à `to_period` :
- `opening_cents` : somme, sur les comptes de `K`, du solde au dernier jour du mois précédant `p`
  (§3.4) ;
- `debit_cents`, `credit_cents` : sommes des mouvements de la période `p` (§3.4) sur les comptes de
  `K` ;
- `closing_cents = opening_cents + debit_cents − credit_cents` (qui est aussi l'`opening_cents` de la
  période suivante).

Ligne : `{ "class", "label", "period", "opening_cents", "debit_cents", "credit_cents",
"closing_cents" }`. Une ligne dont `opening_cents`, `debit_cents` et `credit_cents` sont tous nuls
est omise, sauf si `include_zero` vaut `true`. Tri : `class` puis `period` croissants. Les soldes
sont signés, positifs au débit (aucun arrondi).

Sous-totaux : `by_class`, un élément par classe ayant **au moins une ligne** (après omission), par
classe croissante : `{ "class", "label", "opening_cents" (ouverture de `from_period`),
"debit_cents", "credit_cents" (sommes sur **toutes** les périodes de l'intervalle, lignes omises
comprises), "closing_cents" (clôture de `to_period`) }`.

Totaux : `{ "opening_cents", "debit_cents", "credit_cents", "closing_cents" }`, sommes des
sous-totaux, et `net_income_cents = Σ (credit_cents − debit_cents)` des sous-totaux des classes 6 et
7 présentes (positif = bénéfice).

CSV : `row_type,class,label,period,opening,debit,credit,closing` ; pour chaque classe ses lignes
`detail` puis un `subtotal` (période vide) ; enfin `total` (`class`, `label`, `period` vides).
`net_income_cents` n'apparaît pas en CSV.

Erreurs : `INVALID_ARGUMENT`, `OUT_OF_RANGE`.

### 5.8 `reports.dashboard` — tableau de bord mensuel

Paramètres : `from_month`, `to_month` : mois, obligatoires. Pas de `limit` ni de `cursor` (champs
inconnus : `INVALID_ARGUMENT`) ; en JSON, `next_cursor` vaut toujours `null`.

Contrôles propres : 3. `OUT_OF_RANGE` : `from_month > to_month`, ou plus de 12 mois.

Une ligne par mois `M` de l'intervalle, **même vide**, par mois croissant, `E` étant le dernier jour
de `M` :

| champ | définition |
|---|---|
| `month` | `M` |
| `assets_count` | nombre d'équipements valorisés à `E` (§3.1) |
| `assets_book_value_cents` | somme de leurs `book_value_cents` à `E` |
| `stock_movements` | nombre de mouvements d'`inventory` dont `at` est dans le mois `M` (un transfert compte une fois) |
| `tickets_created` | tickets dont le mois de création est `M` (§3.2) |
| `tickets_sla_met` | parmi eux, ceux ayant `sla_met` vrai (états à `at`) |
| `sla_compliance_bp` | `arrondi(tickets_sla_met × 10000 / tickets_created)`, `null` si aucun ticket |
| `worked_minutes`, `overtime_minutes` | sommes sur les heures hebdomadaires (§3.3) des semaines dont le **mois** (mois du jeudi) est `M`, tous employés |
| `revenue_cents` | `Σ (crédit − débit)` des mouvements de la période `M` sur les comptes de type `revenue` |
| `expense_cents` | `Σ (débit − crédit)` des mouvements de la période `M` sur les comptes de type `expense` |
| `net_income_cents` | `revenue_cents − expense_cents` |

Pas de sous-totaux. Totaux : `assets_count` et `assets_book_value_cents` **du dernier mois** ; sommes
des lignes pour `stock_movements`, `tickets_created`, `tickets_sla_met`, `worked_minutes`,
`overtime_minutes`, `revenue_cents`, `expense_cents`, `net_income_cents` ; `sla_compliance_bp`
recalculé sur ces sommes.

CSV : `row_type,month,assets_count,assets_book_value,stock_movements,tickets_created,tickets_sla_met,sla_compliance_pct,worked_hours,overtime_hours,revenue,expense,net_income` ;
une ligne `detail` par mois, puis `total` (mois vide).

Erreurs : `INVALID_ARGUMENT`, `OUT_OF_RANGE`.

## 6. Définitions, planification, historique

### 6.1 `reports.save_definition`

Arguments :
- `org` ; `definition_id` : identifiant de définition ; `report` : nom court d'un des 8 rapports
  (`"asset_valuation"`, `"stock_movements"`, `"sla_compliance"`, `"support_workload"`,
  `"staff_hours"`, `"payroll_cost"`, `"ledger_by_class"`, `"dashboard"`) — tous obligatoires ;
- `params` : objet, obligatoire : les paramètres du rapport, validés selon son tableau de §5 (champ
  inconnu, champ obligatoire manquant, mauvais type ou format : `INVALID_ARGUMENT`). `org`, `format`,
  `limit` et `cursor` n'en font pas partie (ce sont des champs inconnus de `params`). Les valeurs
  relatives (§2.4) y sont permises ; elles ne sont pas résolues ;
- `title` : texte (§4.4), optionnel, défaut `definition_id` ;
- `schedule` : `{ "every", "start" }` (§4.2 ; `every` parmi `"day"`, `"week"`, `"month"` ; `start`
  instant ; ces deux champs obligatoires), optionnel, **`null` permis** (aucune planification, comme
  l'absence) ;
- `replace` : booléen, défaut `false`.

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT` (y compris `params` et `schedule`) ;
2. `ALREADY_EXISTS` : la définition existe et `replace` vaut `false` ;
3. `NOT_FOUND` : la définition n'existe pas et `replace` vaut `true` ;
4. `RESOURCE_EXHAUSTED` : création d'une nouvelle définition alors que l'organisation en a déjà 50.

Les contrôles métier du rapport (résolution, intervalles, entités désignées) ne sont **pas** faits
ici : ils le sont à chaque exécution.

Effets : création (`version = 1`, `created_at = updated_at = at`, `run_count = 0`,
`last_run_at = null`) ou remplacement (`report`, `params`, `title`, `schedule` remplacés,
`version + 1`, `updated_at = at` ; `created_at`, `run_count`, `last_run_at` conservés ; un titre
absent redevient `definition_id`, une planification absente est supprimée). Avec une planification,
`next_run` est calculée selon §4.2 à partir de `at`. Les exécutions déjà enregistrées gardent leur
`version`.

Réponse : `{ "ok": true, "definition": <vue définition> }`.

Erreurs : `INVALID_ARGUMENT`, `ALREADY_EXISTS`, `NOT_FOUND`, `RESOURCE_EXHAUSTED`.

### 6.2 `reports.list_definitions`

Arguments : `org` ; `report` (nom court, optionnel) : filtre ; `scheduled` (booléen, optionnel) :
`true` ne garde que les définitions planifiées, `false` que les autres ; `limit` (1 à 100, défaut
20) ; `cursor` (identifiant de définition, optionnel).

Contrôles : `INVALID_ARGUMENT` seulement.

Tri par `definition_id` croissant. Avec `cursor`, seules les définitions d'identifiant
**strictement supérieur** sont considérées (le curseur n'a pas à exister). Les filtres s'appliquent ;
les `limit` premières sont rendues ; `next_cursor` vaut l'identifiant de la dernière rendue s'il en
reste au moins une autre retenue après elle, sinon `null`. (Ce curseur est un identifiant, pas la
forme `r:<n>` des rapports.)

Réponse : `{ "ok": true, "definitions": [<vue définition>, …], "next_cursor" }`.

Erreurs : `INVALID_ARGUMENT`.

### 6.3 `reports.run_saved`

Arguments : `org` ; `definition_id` ; `format` (défaut `"json"`) ; `limit` (1 à 100) et `cursor`
(`r:<n>`), optionnels.

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT` : forme des arguments ci-dessus ;
2. `NOT_FOUND` : définition inconnue ;
3. `INVALID_ARGUMENT` : l'appel composé est mal formé pour le rapport de la définition : `format:
   "csv"` avec `limit` ou `cursor`, ou `limit`/`cursor` fournis pour une définition `dashboard` ;
4. les contrôles 2 à 5 de §2.9 du rapport, appliqués à l'appel composé.

L'**appel composé** est l'appel du rapport `report` de la définition avec pour arguments ses `params`
stockés, plus `org`, `format`, et `limit`/`cursor` s'ils sont fournis ; les valeurs relatives sont
résolues avec l'`at` de cette requête.

Effet : si le rapport réussit **et que `cursor` est absent**, une exécution est enregistrée
(`trigger: "manual"`, `scheduled_for: null`, `status: "ok"`, `error: null`, `row_count` du rapport)
et la définition reçoit `run_count + 1`, `last_run_at = at`. La lecture d'une page suivante (avec
`cursor`) n'enregistre rien. Un échec n'enregistre rien.

Réponse : la réponse du rapport (§2.8) augmentée de `"definition_id"`, `"version"` (version courante)
et `"run_id"` (l'exécution enregistrée, ou `null` si `cursor` était fourni).

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`, `OUT_OF_RANGE`.

### 6.4 `reports.run_due`

Arguments : `org` ; `max_runs` : entier 1 à 50, défaut 50.

Contrôles : `INVALID_ARGUMENT` seulement.

Effet : les définitions dues à `at` (§4.2) sont triées par `next_run` croissant puis `definition_id`
croissant ; les `max_runs` premières sont traitées dans cet ordre (les autres restent dues). Pour
chacune :
1. `n` = nombre d'occurrences dans `[next_run, at]` (au moins 1) ; l'occurrence exécutée
   (`scheduled_for`) est la plus grande d'entre elles ; `skipped = n − 1` (occurrences manquées, non
   rattrapées) ;
2. le rapport est exécuté avec ses `params` plus `org`, au format JSON, sans `limit` ni `cursor`, à
   l'instant `at` ; s'il échoue (étapes 2 à 4 de §2.9), l'exécution est enregistrée avec
   `status: "error"`, `error` = le code, `row_count: null` (l'opération `run_due` elle-même réussit) ;
3. l'exécution est enregistrée (`trigger: "schedule"`) ; `run_count + 1`, `last_run_at = at` ;
4. `next_run` devient la plus petite occurrence `> at`.

Réponse :

    { "ok": true, "runs": [ <vue exécution> + "skipped", … ], "next_due": <instant | null> }

`runs` dans l'ordre de traitement (vide si rien n'était dû) ; chaque élément est la vue de
l'exécution enregistrée (§4.3) plus `skipped`. `next_due` est le plus petit `next_run` parmi toutes
les définitions planifiées de l'organisation **après** traitement (`null` s'il n'y en a aucune). Un
second appel au même instant ne fait rien de plus, sauf s'il restait des définitions au-delà de
`max_runs`.

Erreurs : `INVALID_ARGUMENT`.

### 6.5 `reports.history`

Arguments : `org` ; filtres optionnels `definition_id`, `trigger` (`"manual"` | `"schedule"`),
`status` (`"ok"` | `"error"`) ; `limit` (1 à 100, défaut 20) ; `cursor` : chaîne `RUN-` suivie d'au
moins 6 chiffres (`^RUN-[0-9]{6,}$`).

Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND` : `definition_id` fourni et inconnu.

Population : les exécutions encore présentes dans l'historique (§4.3), filtrées, triées par numéro
**décroissant** (la plus récente d'abord). Avec `cursor`, seules celles de numéro strictement
inférieur à celui du curseur (comparaison **numérique** des chiffres ; le curseur n'a pas à exister)
sont considérées. Les `limit` premières sont rendues ; `next_cursor` = `run_id` de la dernière rendue
s'il en reste au moins une après elle, sinon `null`.

Réponse : `{ "ok": true, "runs": [<vue exécution>, …], "next_cursor" }`.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`.

## 7. Exemples (calculés par la référence)

### 7.1 Données des autres modules

Les requêtes suivantes, toutes réussies, alimentent l'organisation `acme` (dates de requête entre
parenthèses) :

- `inventory` : catégories `IT` « Informatique » (racine, dégressif 60 mois), `IT-LAP` « Portables »
  (fille de `IT`, linéaire 36), `FURN` « Mobilier » (racine, linéaire 120) ; équipements `EQ-1`
  (`IT`, 1 200 000 c, service `2025-03-15`, 1 unité à `DC1`), `EQ-2` (`FURN`, 250 000 c, résiduel
  10 000, service `2024-01-31`, 20 unités à `HQ`), `EQ-3` (`IT-LAP`, 180 000 c, service
  `2025-11-02`, 3 unités à `HQ`), `EQ-4` (`FURN`, 0 c, méthode `none`, service `2026-01-02`,
  1 unité à `ANNEX`), créés le `2026-01-10` (mouvements `initial` MV-000001 à MV-000004) ; transfert
  de 5 `EQ-2` de `HQ` vers `ANNEX` (`2026-01-11`) ; ajustement de `EQ-2` à 14 à `HQ`, delta −1
  (`2026-02-03`) ; entrée de 2 `EQ-3` à `HQ` (`2026-02-04`) ; sortie de 1 `EQ-3` à `HQ`
  (`2026-02-05`) ; `EQ-4` sorti à la date `2026-02-28` (mouvement `disposal` à `ANNEX`, requête du
  `2026-03-01`).
- `ledger` : comptes 101 Capital (`equity`), 401 Fournisseurs (`liability`), 512 Banque (`asset`),
  606 Achats non stockés (`expense`), 706 Prestations de services (`revenue`) ; écritures validées
  E1 `2026-01-03` (512 D / 101 C 1 000 000), E2 `2026-02-10` (512 D / 706 C 120 050), E3
  `2026-03-02` (606 D / 401 C 4 500) ; un brouillon E4 en mars (ignoré).
- `support` (calendrier par défaut) : `T-0` (`normal`, ouvert `2026-10-20T08:10:00Z`, annulé sans
  réponse) ; `T-1` (`high`, ouvert `2026-11-02T08:00:00Z`, affecté à `agent7`, réponse publique à
  09:00, résolu à 10:00) ; `T-2` (`low`, ouvert `2026-11-03T08:00:00Z`, non affecté) ; `T-3`
  (`urgent`, ouvert `2026-11-03T08:00:00Z`, affecté à `agent2`, sans réponse).
- `staff` : `E1` « Zoé "La" Martin, » (contrat 2100 min, 1500 c/h), `E2` « Paul » (1200 min,
  1200 c/h) ; créneaux de `E1` : 2026-10-30 (240 min travaillées, semaine W44), puis en W45
  2026-11-02 (480), 04, 06, 07, 08 (540 chacun) ; de `E2` : 2026-11-03 (480) et 2026-11-05 (450) en
  W45, 2026-11-10 (240) en W46.

Sauf mention, les rapports ci-dessous sont demandés à `at = 2026-11-15T12:00:00Z`. Dans les textes
CSV, montrés décodés, `⏎` note CRLF.

### 7.2 Rapports

    → reports.asset_valuation {"org":"acme","as_of":"2026-06-30"}
    ← {"ok":true,"report":"asset_valuation","generated_at":"2026-11-15T12:00:00Z",
       "params":{"as_of":"2026-06-30","category_id":null,"group_by":"category","sort":"category"},
       "format":"json","row_count":3,"rows":[
        {"category_id":"FURN","name":"Mobilier","depth":1,"count":1,"cost_cents":250000,"accumulated_cents":58000,"book_value_cents":192000,"depreciation_bp":2320},
        {"category_id":"IT","name":"Informatique","depth":1,"count":1,"cost_cents":1200000,"accumulated_cents":488250,"book_value_cents":711750,"depreciation_bp":4069},
        {"category_id":"IT-LAP","name":"Portables","depth":2,"count":1,"cost_cents":180000,"accumulated_cents":35000,"book_value_cents":145000,"depreciation_bp":1944}],
       "next_cursor":null,
       "by_method":[
        {"method":"linear","count":2,"cost_cents":430000,"accumulated_cents":93000,"book_value_cents":337000,"depreciation_bp":2163},
        {"method":"declining","count":1,"cost_cents":1200000,"accumulated_cents":488250,"book_value_cents":711750,"depreciation_bp":4069},
        {"method":"none","count":0,"cost_cents":0,"accumulated_cents":0,"book_value_cents":0,"depreciation_bp":null}],
       "totals":{"count":3,"cost_cents":1630000,"accumulated_cents":581250,"book_value_cents":1048750,"depreciation_bp":3566}}

(`EQ-4` n'est pas compté au 2026-06-30 : il est sorti le 2026-02-28.) Regroupé par racine, trié par
valeur, en CSV :

    → reports.asset_valuation {"org":"acme","as_of":"2026-06-30","group_by":"root","sort":"book_value","format":"csv"}
    ← {"ok":true,"report":"asset_valuation",...,"format":"csv","row_count":2,"csv":
       row_type,category_id,name,count,cost,accumulated,book_value,depreciation_pct⏎
       detail,IT,Informatique,2,13800.00,5232.50,8567.50,37.92⏎
       detail,FURN,Mobilier,1,2500.00,580.00,1920.00,23.20⏎
       total,,,3,16300.00,5812.50,10487.50,35.66⏎ }
    → reports.asset_valuation {"org":"acme","category_id":"NOPE"}   ← {"ok":false,"error":"NOT_FOUND"}

Mouvements (le transfert du 2026-01-11 donne `transfer_out` à `HQ` et `transfer_in` à `ANNEX`) :

    → reports.stock_movements {"org":"acme","from_month":"2026-01","to_month":"2026-03","format":"csv"}
    ← {...,"params":{"from_month":"2026-01","to_month":"2026-03","location":null,"item_id":null},
       "format":"csv","row_count":5,"csv":
       row_type,location,month,movements,in,out,transfer_in,transfer_out,adjustment,disposed,net⏎
       detail,ANNEX,2026-01,2,1,0,5,0,0,0,6⏎
       detail,ANNEX,2026-03,1,0,0,0,0,0,1,-1⏎
       subtotal,ANNEX,,3,1,0,5,0,0,1,5⏎
       detail,DC1,2026-01,1,1,0,0,0,0,0,1⏎
       subtotal,DC1,,1,1,0,0,0,0,0,1⏎
       detail,HQ,2026-01,3,23,0,0,5,0,0,18⏎
       detail,HQ,2026-02,3,2,1,0,0,-1,0,0⏎
       subtotal,HQ,,6,25,1,0,5,-1,0,18⏎
       total,,,10,27,1,5,5,-1,1,24⏎ }
    → (même rapport en JSON, "limit":2)          ← lignes ANNEX/2026-01 et ANNEX/2026-03, "next_cursor":"r:2"
    → (même rapport, "limit":2,"cursor":"r:2")   ← lignes DC1/2026-01 et HQ/2026-01, "next_cursor":"r:4",
                                                    "by_location" et "totals" identiques à la première page
    → (même rapport, "cursor":"r:9")             ← {"ok":false,"error":"OUT_OF_RANGE"}   (row_count 5)
    → {"org":"acme","from_month":"@month-11","to_month":"@month","format":"csv","limit":2}
                                                 ← {"ok":false,"error":"INVALID_ARGUMENT"}
    → {"org":"acme","from_month":"@month-24","to_month":"@month"}
                                                 ← {"ok":false,"error":"OUT_OF_RANGE"}   (25 mois)

SLA : à `at`, `T-0` a été annulé après son échéance de première réponse (`breached` sur les deux
SLA) ; `T-2` n'a pas reçu de réponse en 1440 minutes ouvrées (première réponse `breached`,
résolution `running`) ; `T-3` dépasse ses deux SLA ; `T-1` a tout respecté et a été résolu en 60
minutes ouvrées.

    → reports.sla_compliance {"org":"acme","from_month":"@month-1","to_month":"@month","format":"csv"}
    ← {...,"params":{"from_month":"2026-10","to_month":"2026-11","priority":null},"format":"csv","row_count":4,"csv":
       row_type,month,priority,tickets,fr_met,fr_breached,res_met,res_breached,sla_met,compliance_pct,avg_resolution_minutes⏎
       detail,2026-10,normal,1,0,1,0,1,0,0.00,⏎
       subtotal,2026-10,,1,0,1,0,1,0,0.00,⏎
       detail,2026-11,low,1,0,1,0,0,0,0.00,⏎
       detail,2026-11,high,1,1,0,1,0,1,100.00,60⏎
       detail,2026-11,urgent,1,0,1,0,1,0,0.00,⏎
       subtotal,2026-11,,3,1,2,1,1,1,33.33,60⏎
       total,,,4,1,3,1,2,1,25.00,60⏎ }

    → reports.support_workload {"org":"acme","sort":"active"}
    ← {...,"params":{"created_from":null,"created_to":null,"sort":"active"},"format":"json","row_count":3,"rows":[
        {"assignee":"agent2","tickets":1,"active":1,"resolved":0,"cancelled":0,"breached":1,"escalated":0,"avg_resolution_minutes":null,"share_bp":2500},
        {"assignee":"agent7","tickets":1,"active":0,"resolved":1,"cancelled":0,"breached":0,"escalated":0,"avg_resolution_minutes":60,"share_bp":2500},
        {"assignee":null,"tickets":2,"active":1,"resolved":0,"cancelled":1,"breached":2,"escalated":0,"avg_resolution_minutes":null,"share_bp":5000}],
       "next_cursor":null,
       "totals":{"tickets":4,"active":2,"resolved":1,"cancelled":1,"breached":3,"escalated":0,"avg_resolution_minutes":60}}

Heures (`@week` vaut `2026-W46` ; le nom de `E1` contient `"` et `,` : il est entre guillemets, ses
guillemets doublés) :

    → reports.staff_hours {"org":"acme","from_week":"2026-W44","to_week":"@week","format":"csv"}
    ← {...,"params":{"from_week":"2026-W44","to_week":"2026-W46","employee_id":null,"status":null},"format":"csv","row_count":4,"csv":
       row_type,employee_id,name,week,shifts,worked_hours,regular_hours,overtime_hours⏎
       detail,E1,"Zoé ""La"" Martin,",2026-W44,1,4.00,4.00,0.00⏎
       detail,E1,"Zoé ""La"" Martin,",2026-W45,5,44.00,35.00,9.00⏎
       subtotal,E1,"Zoé ""La"" Martin,",,6,48.00,39.00,9.00⏎
       detail,E2,Paul,2026-W45,2,15.50,15.50,0.00⏎
       detail,E2,Paul,2026-W46,1,4.00,4.00,0.00⏎
       subtotal,E2,Paul,,3,19.50,19.50,0.00⏎
       total,,,,9,67.50,58.50,9.00⏎ }

En JSON, le même rapport rend
`"by_week":[{"week":"2026-W44","employees":1,"shift_count":1,"worked_minutes":240,"regular_minutes":240,"overtime_minutes":0},{"week":"2026-W45","employees":2,"shift_count":7,"worked_minutes":3570,"regular_minutes":3030,"overtime_minutes":540},{"week":"2026-W46","employees":1,"shift_count":1,"worked_minutes":240,"regular_minutes":240,"overtime_minutes":0}]`
et `"totals":{"weeks":3,"shift_count":9,"worked_minutes":4050,"regular_minutes":3510,"overtime_minutes":540}`.

Paie (W45 de `E1` : `R` = 2100, `O` = 540 → `arrondi(1500 × 2100 / 60)` = 52 500 et
`arrondi(1500 × 540 × 125 / 6000)` = 16 875 ; de `E2` : 930 min → 18 600 ; brut de la semaine
87 975, charges `arrondi(87 975 × 4200 / 10000)` = 36 950) :

    → reports.payroll_cost {"org":"acme","from_week":"@week-2","to_week":"@week","employer_charge_bp":4200}
    ← {...,"params":{"from_week":"2026-W44","to_week":"2026-W46","overtime_premium_pct":125,"employer_charge_bp":4200,"group_by":"week"},
       "format":"json","row_count":3,"rows":[
        {"week":"2026-W44","lines":1,"worked_minutes":240,"overtime_minutes":0,"regular_pay_cents":6000,"overtime_pay_cents":0,"gross_cents":6000,"charges_cents":2520,"cost_cents":8520,"avg_hourly_cost_cents":2130},
        {"week":"2026-W45","lines":2,"worked_minutes":3570,"overtime_minutes":540,"regular_pay_cents":71100,"overtime_pay_cents":16875,"gross_cents":87975,"charges_cents":36950,"cost_cents":124925,"avg_hourly_cost_cents":2100},
        {"week":"2026-W46","lines":1,"worked_minutes":240,"overtime_minutes":0,"regular_pay_cents":4800,"overtime_pay_cents":0,"gross_cents":4800,"charges_cents":2016,"cost_cents":6816,"avg_hourly_cost_cents":1704}],
       "next_cursor":null,
       "totals":{"lines":4,"worked_minutes":4050,"overtime_minutes":540,"regular_pay_cents":81900,"overtime_pay_cents":16875,"gross_cents":98775,"charges_cents":41486,"cost_cents":140261,"avg_hourly_cost_cents":2078}}

(Les charges sont arrondies par couple : `E1` 29 138 et `E2` 7 812 en W45, d'où 36 950 ; les
totaux additionnent ces valeurs arrondies.) Par employé, en CSV :

    → reports.payroll_cost {"org":"acme","from_week":"@week-2","to_week":"@week","group_by":"employee","format":"csv"}
    ← {...,"row_count":2,"csv":
       row_type,employee_id,name,lines,worked_hours,overtime_hours,regular_pay,overtime_pay,gross,charges,cost,avg_hourly_cost⏎
       detail,E1,"Zoé ""La"" Martin,",2,48.00,9.00,585.00,168.75,753.75,0.00,753.75,15.70⏎
       detail,E2,Paul,2,19.50,0.00,234.00,0.00,234.00,0.00,234.00,12.00⏎
       total,,,4,67.50,9.00,819.00,168.75,987.75,0.00,987.75,14.63⏎ }

Balance par classe (le brouillon E4 n'apparaît pas ; les classes 2, 3, 8, 9 n'ont aucun compte) :

    → reports.ledger_by_class {"org":"acme","from_period":"2026-02","to_period":"2026-03","format":"csv"}
    ← {...,"params":{"from_period":"2026-02","to_period":"2026-03","class":null,"include_zero":false},"format":"csv","row_count":8,"csv":
       row_type,class,label,period,opening,debit,credit,closing⏎
       detail,1,Capitaux,2026-02,-10000.00,0.00,0.00,-10000.00⏎
       detail,1,Capitaux,2026-03,-10000.00,0.00,0.00,-10000.00⏎
       subtotal,1,Capitaux,,-10000.00,0.00,0.00,-10000.00⏎
       detail,4,Tiers,2026-03,0.00,0.00,45.00,-45.00⏎
       subtotal,4,Tiers,,0.00,0.00,45.00,-45.00⏎
       detail,5,Financier,2026-02,10000.00,1200.50,0.00,11200.50⏎
       detail,5,Financier,2026-03,11200.50,0.00,0.00,11200.50⏎
       subtotal,5,Financier,,10000.00,1200.50,0.00,11200.50⏎
       detail,6,Charges,2026-03,0.00,45.00,0.00,45.00⏎
       subtotal,6,Charges,,0.00,45.00,0.00,45.00⏎
       detail,7,Produits,2026-02,0.00,0.00,1200.50,-1200.50⏎
       detail,7,Produits,2026-03,-1200.50,0.00,0.00,-1200.50⏎
       subtotal,7,Produits,,0.00,0.00,1200.50,-1200.50⏎
       total,,,,0.00,1245.50,1245.50,0.00⏎ }

(La ligne `4/2026-02` est omise : ouverture, débit et crédit nuls.) Sur `2026-01` à `2026-03` en
JSON, `totals` vaut
`{"opening_cents":0,"debit_cents":1124550,"credit_cents":1124550,"closing_cents":0,"net_income_cents":115550}`.

Tableau de bord (en janvier, `EQ-4` est encore compté ; ses quatre créations et le transfert font 5
mouvements) :

    → reports.dashboard {"org":"acme","from_month":"2026-01","to_month":"2026-03"}
    ← {...,"row_count":3,"rows":[
        {"month":"2026-01","assets_count":4,"assets_book_value_cents":1222000,"stock_movements":5,"tickets_created":0,"tickets_sla_met":0,"sla_compliance_bp":null,"worked_minutes":0,"overtime_minutes":0,"revenue_cents":0,"expense_cents":0,"net_income_cents":0},
        {"month":"2026-02","assets_count":3,"assets_book_value_cents":1180000,"stock_movements":3,"tickets_created":0,"tickets_sla_met":0,"sla_compliance_bp":null,"worked_minutes":0,"overtime_minutes":0,"revenue_cents":120050,"expense_cents":0,"net_income_cents":120050},
        {"month":"2026-03","assets_count":3,"assets_book_value_cents":1138000,"stock_movements":1,"tickets_created":0,"tickets_sla_met":0,"sla_compliance_bp":null,"worked_minutes":0,"overtime_minutes":0,"revenue_cents":0,"expense_cents":4500,"net_income_cents":-4500}],
       "next_cursor":null,
       "totals":{"assets_count":3,"assets_book_value_cents":1138000,"stock_movements":9,"tickets_created":0,"tickets_sla_met":0,"sla_compliance_bp":null,"worked_minutes":0,"overtime_minutes":0,"revenue_cents":120050,"expense_cents":4500,"net_income_cents":115550}}
    → reports.dashboard {"org":"acme","from_month":"@month","to_month":"@month","format":"csv"}
    ← {...,"params":{"from_month":"2026-11","to_month":"2026-11"},"format":"csv","row_count":1,"csv":
       row_type,month,assets_count,assets_book_value,stock_movements,tickets_created,tickets_sla_met,sla_compliance_pct,worked_hours,overtime_hours,revenue,expense,net_income⏎
       detail,2026-11,3,9000.00,0,3,1,33.33,63.50,9.00,0.00,0.00,0.00⏎
       total,,3,9000.00,0,3,1,33.33,63.50,9.00,0.00,0.00,0.00⏎ }

(Novembre reçoit les semaines W45 et W46, dont les jeudis sont les 5 et 12 novembre ; W44, jeudi
29 octobre, appartient à octobre.)

### 7.3 Définitions, exécutions, planification

    at 2026-11-15T12:00:00Z
    → reports.save_definition {"org":"acme","definition_id":"weekly-hours","report":"staff_hours",
        "title":"  Heures   hebdo ","params":{"from_week":"@week-1","to_week":"@week"},
        "schedule":{"every":"week","start":"2026-11-02T06:00:00Z"}}
    ← {"ok":true,"definition":{"definition_id":"weekly-hours","report":"staff_hours","title":"Heures hebdo",
        "params":{"from_week":"@week-1","to_week":"@week"},"version":1,
        "schedule":{"every":"week","start":"2026-11-02T06:00:00Z","next_run":"2026-11-16T06:00:00Z"},
        "created_at":"2026-11-15T12:00:00Z","updated_at":"2026-11-15T12:00:00Z","run_count":0,"last_run_at":null}}
    → reports.save_definition {"org":"acme","definition_id":"weekly-hours","report":"staff_hours","params":{"from_week":"@week-1"}}
    ← {"ok":false,"error":"INVALID_ARGUMENT"}                    (to_week manque dans params)
    → reports.save_definition {"org":"acme","definition_id":"sla","report":"sla_compliance","params":{"from_month":"@month","to_month":"@month"}}
    ← {"ok":true,"definition":{..."title":"sla","version":1,"schedule":null,...}}
    → reports.save_definition {"org":"acme","definition_id":"stock","report":"stock_movements",
        "params":{"from_month":"@month-30","to_month":"@month"},"schedule":{"every":"month","start":"2026-01-31T00:00:00Z"}}
    ← {"ok":true,"definition":{...,"schedule":{"every":"month","start":"2026-01-31T00:00:00Z","next_run":"2026-11-30T00:00:00Z"},...}}
    → reports.run_saved {"org":"acme","definition_id":"sla","format":"csv"}
    ← {"ok":true,"report":"sla_compliance",...,"params":{"from_month":"2026-11","to_month":"2026-11","priority":null},
       "format":"csv","row_count":3,"csv":"…","definition_id":"sla","version":1,"run_id":"RUN-000001"}
    → reports.run_saved {"org":"acme","definition_id":"weekly-hours","limit":1}
    ← {...,"params":{"from_week":"2026-W45","to_week":"2026-W46",...},"row_count":3,"rows":[<E1, W45>],
       "next_cursor":"r:1",...,"run_id":"RUN-000002"}
    → reports.run_saved {"org":"acme","definition_id":"weekly-hours","limit":1,"cursor":"r:1"}
    ← {...,"rows":[<E2, W45>],"next_cursor":"r:2",...,"run_id":null}

    at 2026-11-16T07:00:00Z
    → reports.run_due {"org":"acme"}
    ← {"ok":true,"runs":[{"run_id":"RUN-000003","definition_id":"weekly-hours","version":1,"report":"staff_hours",
        "trigger":"schedule","scheduled_for":"2026-11-16T06:00:00Z","at":"2026-11-16T07:00:00Z","status":"ok",
        "error":null,"row_count":1,"skipped":0}],"next_due":"2026-11-23T06:00:00Z"}
    → reports.run_due {"org":"acme"}   ← {"ok":true,"runs":[],"next_due":"2026-11-23T06:00:00Z"}

(À cet instant `@week` vaut `2026-W47` : seule la ligne `E2`/W46 tombe dans `[2026-W46, 2026-W47]`.)

    at 2026-12-31T00:00:00Z
    → reports.run_due {"org":"acme"}
    ← {"ok":true,"runs":[
        {"run_id":"RUN-000004","definition_id":"weekly-hours","version":1,"report":"staff_hours","trigger":"schedule",
         "scheduled_for":"2026-12-28T06:00:00Z","at":"2026-12-31T00:00:00Z","status":"ok","error":null,"row_count":0,"skipped":5},
        {"run_id":"RUN-000005","definition_id":"stock","version":1,"report":"stock_movements","trigger":"schedule",
         "scheduled_for":"2026-12-31T00:00:00Z","at":"2026-12-31T00:00:00Z","status":"error","error":"OUT_OF_RANGE","row_count":null,"skipped":1}],
       "next_due":"2027-01-04T06:00:00Z"}

(`weekly-hours` était due depuis le 23 novembre : six occurrences jusqu'au 28 décembre, la dernière
est exécutée, cinq sont manquées. `stock` était due le 30 novembre et le 31 décembre ; son intervalle
`@month-30 … @month` compte 31 mois : l'exécution échoue et est enregistrée en erreur. `next_due` est
la prochaine occurrence de `weekly-hours` ; celle de `stock` est `2027-01-31T00:00:00Z`.)

    → reports.history {"org":"acme","limit":3}
    ← {"ok":true,"runs":[<RUN-000005>,<RUN-000004>,<RUN-000003>],"next_cursor":"RUN-000003"}
    → reports.history {"org":"acme","limit":3,"cursor":"RUN-000003"}
    ← {"ok":true,"runs":[
        {"run_id":"RUN-000002","definition_id":"weekly-hours","version":1,"report":"staff_hours","trigger":"manual","scheduled_for":null,"at":"2026-11-15T12:00:00Z","status":"ok","error":null,"row_count":3},
        {"run_id":"RUN-000001","definition_id":"sla","version":1,"report":"sla_compliance","trigger":"manual","scheduled_for":null,"at":"2026-11-15T12:00:00Z","status":"ok","error":null,"row_count":3}],
       "next_cursor":null}
    → reports.save_definition {"org":"acme","definition_id":"sla","report":"sla_compliance",
        "params":{"from_month":"@month","to_month":"@month","priority":"high"},"replace":true}
    ← {"ok":true,"definition":{"definition_id":"sla","report":"sla_compliance","title":"sla",
        "params":{"from_month":"@month","to_month":"@month","priority":"high"},"version":2,"schedule":null,
        "created_at":"2026-11-15T12:00:00Z","updated_at":"2026-12-31T00:00:00Z","run_count":1,"last_run_at":"2026-11-15T12:00:00Z"}}
    → reports.save_definition {"org":"acme","definition_id":"nouveau","report":"dashboard",
        "params":{"from_month":"@month","to_month":"@month"},"replace":true}
    ← {"ok":false,"error":"NOT_FOUND"}

## 8. Récapitulatif des codes d'erreur

| Opération | Codes |
|---|---|
| `asset_valuation` | INVALID_ARGUMENT, OUT_OF_RANGE, NOT_FOUND |
| `stock_movements` | INVALID_ARGUMENT, OUT_OF_RANGE, NOT_FOUND |
| `sla_compliance` | INVALID_ARGUMENT, OUT_OF_RANGE |
| `support_workload` | INVALID_ARGUMENT, OUT_OF_RANGE |
| `staff_hours` | INVALID_ARGUMENT, OUT_OF_RANGE, NOT_FOUND |
| `payroll_cost` | INVALID_ARGUMENT, OUT_OF_RANGE |
| `ledger_by_class` | INVALID_ARGUMENT, OUT_OF_RANGE |
| `dashboard` | INVALID_ARGUMENT, OUT_OF_RANGE |
| `save_definition` | INVALID_ARGUMENT, ALREADY_EXISTS, NOT_FOUND, RESOURCE_EXHAUSTED |
| `list_definitions` | INVALID_ARGUMENT |
| `run_saved` | INVALID_ARGUMENT, NOT_FOUND, OUT_OF_RANGE |
| `run_due` | INVALID_ARGUMENT |
| `history` | INVALID_ARGUMENT, NOT_FOUND |

## 9. Invariants et persistance

- Un rapport n'a aucun effet, ni sur `reports`, ni sur les modules lus. Deux appels identiques au même
  instant, sans écriture entre eux, rendent la même réponse.
- Les sous-totaux et totaux d'un rapport sont égaux aux sommes de ses lignes (sauf les grandeurs
  recalculées : `*_bp`, moyennes, et les champs « du dernier mois » de `dashboard`) ; ils ne dépendent
  ni de `limit` ni de `cursor`.
- `row_count` est le même en JSON et en CSV pour les mêmes paramètres.
- Les numéros d'exécution d'une organisation sont consécutifs dans l'ordre d'enregistrement ;
  l'historique en garde au plus 100.
- `next_run` d'une définition planifiée est toujours une occurrence de sa planification ; après
  `run_due` à l'instant `at`, aucune définition traitée n'est encore due à `at`.
- Une définition n'est jamais supprimée ; une organisation a au plus 50 définitions.
- Persistance : définitions (avec `next_run`), historique et compteur d'exécutions de chaque
  organisation survivent au redémarrage du processus sur le même `BENCH_DATA_DIR` ; après relance,
  chaque opération répond exactement comme sans relance (les données lues dans les autres modules
  survivent selon leurs propres règles).
