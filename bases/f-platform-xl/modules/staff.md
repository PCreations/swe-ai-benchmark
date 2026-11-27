# Module `staff` — personnel, créneaux de travail et planning hebdomadaire

## 1. Objet

Le module `staff` gère le personnel d'organisations indépendantes et ses créneaux de travail : embauche,
mise à jour et départ des employés, pose, modification, réaffectation et suppression de créneaux, sous
des contraintes de droit du travail (durée maximale d'un créneau, pause obligatoire, repos quotidien
minimal entre deux créneaux, durée hebdomadaire maximale, absence de chevauchement). Il calcule les
heures supplémentaires et la paie d'une semaine en deux paliers de majoration, produit le planning
hebdomadaire (JSON ou CSV) et la liste des infractions d'une semaine. Il expose enfin des lectures pour
un module de rapports (§9).

Le module n'a **aucune dépendance** vers un autre module.

Le module compte 14 opérations :

| opération | rôle |
|---|---|
| `staff.set_rules` | modifie les règles de l'organisation |
| `staff.get_rules` | lit les règles |
| `staff.hire` | embauche un employé |
| `staff.update_employee` | modifie un employé actif |
| `staff.deactivate` | fait partir un employé, supprime ses créneaux à venir |
| `staff.get_employee` | lit un employé |
| `staff.list_employees` | liste paginée et filtrée |
| `staff.add_shift` | pose un créneau |
| `staff.update_shift` | modifie un créneau |
| `staff.reassign_shift` | transfère un créneau à un autre employé |
| `staff.remove_shift` | supprime un créneau |
| `staff.week_schedule` | planning d'une semaine ISO (JSON ou CSV) |
| `staff.timesheet` | relevé d'heures et paie d'un employé pour une semaine |
| `staff.violations` | infractions aux règles pour une semaine |

## 2. Conventions générales

### 2.1 Requêtes, réponses, horloge

- Chaque requête porte `op`, `args` et `at` (`'AAAA-MM-JJTHH:MM:SSZ'`, UTC). `at` est la seule horloge ;
  ce module ne s'en sert que pour horodater (`hired_at`, `deactivated_at`). Aucune horloge système, aucun
  hasard, aucune dépendance à la locale ou au fuseau de l'hôte, aucune API `Intl`.
- Succès : `{ "ok": true, ... }`. Échec : `{ "ok": false, "error": "<CODE>" }`, sans autre champ.
- Une opération qui échoue n'a **aucun effet**. Les contrôles se font dans l'ordre indiqué ; le premier
  qui échoue donne la réponse.
- Les champs décrits « `null` possible » sont toujours présents.
- L'état survit au redémarrage du processus.

### 2.2 Validation des arguments (toujours le premier contrôle)

Code `INVALID_ARGUMENT` si : `args` n'est pas un objet JSON ; `args` contient un champ non décrit pour
l'opération ; un champ obligatoire manque ; un champ a un mauvais type, un mauvais format ou sort de ses
bornes ; une contrainte croisée décrite comme telle n'est pas respectée. Un champ optionnel absent prend
sa valeur par défaut ; un champ optionnel présent à `null` est refusé sauf mention « `null` permis ». Un
entier est un nombre JSON entier.

### 2.3 Types de base

| type | définition |
|---|---|
| identifiant | chaîne conforme à `^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$` (ASCII, sensible à la casse). Pour `org`, `employee_id`, `shift_id`, `cursor`. |
| date | `'AAAA-MM-JJ'`, date réelle du calendrier grégorien (année 0001–9999). |
| heure de début | `'HH:MM'`, `00:00` à `23:59` (toute minute). |
| heure de fin | heure de début, ou `'24:00'`. |
| semaine | `'AAAA-Www'` (ex. `2026-W45`), semaine ISO 8601 **existante** (§2.5) ; `2025-W53` est refusé, `2026-W53` accepté. |
| compétence | chaîne conforme à `^[a-z0-9-]{1,32}$`. |
| liste de compétences | tableau de 0 à 10 compétences (avant dédoublonnage) ; le module retire les doublons et trie par points de code croissants. |

Comparaison de chaînes par points de code Unicode.

### 2.4 Normalisation du nom

`name` : NFC ; chaque suite de caractères parmi U+0009, U+000A, U+000D, U+0020 devient une espace
U+0020 ; espaces initiale et finale retirées ; refus (`INVALID_ARGUMENT`) s'il reste un caractère de
U+0000 à U+001F ou U+007F ; longueur 1 à 100 points de code après normalisation.

### 2.5 Temps local et semaines ISO

Le module travaille en **heure locale naïve**, sans fuseau : une date et une heure désignent un instant
du calendrier local de l'organisation, sans heure d'été. On numérote les minutes locales depuis
1970-01-01T00:00 : `minute(date, HH:MM) = jour(date) × 1440 + HH × 60 + MM`, où `jour(date)` est le
nombre de jours depuis le 1970-01-01 (un jeudi). Les instants locaux sont rendus `'AAAA-MM-JJTHH:MM'`.

Semaine ISO d'une date `d` : soit `j` le jour de la semaine de `d` (lundi = 0 … dimanche = 6) et
`t = d − j + 3` le jeudi de la même semaine (lundi→dimanche) ; l'année ISO est l'année civile de `t` ; le
numéro est `floor((rang de t dans son année − 1) / 7) + 1`, où le 1er janvier a le rang 1. Rendu
`'AAAA-Www'` (année sur 4 chiffres, numéro sur 2). Le lundi de la semaine `AAAA-Www` est le lundi de la
semaine qui contient le 4 janvier de `AAAA`, plus `7 × (ww − 1)` jours ; la semaine n'existe que si la
semaine ISO de ce lundi est bien `AAAA-Www`.

### 2.6 Arrondi

`arrondi(n / d) = floor((2·n + d) / (2·d))` pour des entiers `n ≥ 0`, `d > 0` (demi vers le haut).
Les montants sont des **centimes entiers**.

## 3. Modèle de données

L'état est partitionné par `org`, créée implicitement par la première écriture réussie. Une organisation
inconnue se lit comme une organisation vide aux règles par défaut.

### 3.1 Règles (par organisation)

| champ | bornes | défaut | sens |
|---|---|---|---|
| `max_weekly_minutes` | 60–4800 | 2880 (48 h) | durée travaillée maximale d'un employé dans une semaine ISO |
| `min_rest_minutes` | 0–1440 | 660 (11 h) | repos minimal entre la fin d'un créneau et le début du suivant |
| `max_shift_minutes` | 60–1440 | 600 (10 h) | amplitude maximale d'un créneau (pause comprise) |
| `overtime_tier1_minutes` | 0–2400 | 480 (8 h) | taille du premier palier d'heures supplémentaires |

Constantes fixes (non configurables) : un créneau dont le temps travaillé dépasse **360 minutes** exige une
pause d'au moins **20 minutes** ; majorations : **125 %** pour le premier palier, **150 %** au-delà.

Les règles s'appliquent **au moment de la pose** d'un créneau ; les modifier n'invalide ni ne supprime
aucun créneau existant. `staff.violations` et `staff.timesheet` utilisent toujours les règles courantes.

### 3.2 Employé

Clé (`org`, `employee_id`).

| champ | type |
|---|---|
| `employee_id` | identifiant |
| `name` | nom normalisé (§2.4) |
| `status` | `"active"` ou `"inactive"` ; un départ est définitif (aucune réactivation) |
| `contract_minutes` | entier 0–4800 : durée hebdomadaire contractuelle, en minutes |
| `hourly_rate_cents` | entier 1–100000 : taux horaire brut en centimes |
| `skills` | liste de compétences, triée, sans doublon |
| `hired_at` | instant (`at` de l'embauche) |
| `end_date` | date ou `null` : premier jour sans travail après départ |
| `deactivated_at` | instant ou `null` |

Invariant : un employé actif a `contract_minutes ≤ max_weekly_minutes` des règles courantes.

### 3.3 Créneau

Clé (`org`, `shift_id`) : un `shift_id` est unique dans toute l'organisation, quel que soit l'employé.

| champ | type | règle |
|---|---|---|
| `shift_id` | identifiant | fourni par l'appelant |
| `employee_id` | identifiant | employé existant |
| `date` | date | jour **de début** |
| `start` | heure de début | |
| `end` | heure de fin | si `end > start` : même jour ; sinon (`end ≤ start`) : le lendemain. `'24:00'` = minuit fin du jour. |
| `break_minutes` | entier 0–180 | pause non payée |
| `skill` | compétence ou `null` | compétence requise |
| `forced` | booléen | le créneau a été posé ou modifié en dernier avec `force = true` |

Grandeurs dérivées :
- `a = minute(date, start)` ; `duration_minutes` = `end − start` si `end > start`, sinon
  `end + 1440 − start` (donc de 1 à 1440 ; `start = end` donne 1440) ; `b = a + duration_minutes` ;
- `worked_minutes = duration_minutes − break_minutes` ;
- `week` = semaine ISO de `date`. **Tout** le temps travaillé d'un créneau est compté dans la semaine (et
  le jour) de sa date de début, même s'il finit le lendemain ou la semaine suivante.

Deux créneaux `[a1, b1)` et `[a2, b2)` se **chevauchent** si `a1 < b2` et `a2 < b1` (des créneaux contigus
ne se chevauchent pas). Invariant : les créneaux d'un même employé ne se chevauchent jamais.

Ordre des créneaux d'un employé : `a` croissant, puis `shift_id` croissant.

### 3.4 Vue d'un créneau

    { "shift_id", "employee_id", "date", "start": "HH:MM", "end": "HH:MM",
      "starts_at": "AAAA-MM-JJTHH:MM", "ends_at": "AAAA-MM-JJTHH:MM",
      "break_minutes", "duration_minutes", "worked_minutes", "week", "skill": <chaîne | null>, "forced": <booléen> }

`end` est rendu tel que saisi (`"24:00"` reste `"24:00"`) ; `ends_at` est l'instant local de fin (`b`), donc
`"…T00:00"` du lendemain pour une fin à `24:00`.

### 3.5 Vue d'un employé

    { "employee_id", "name", "status", "contract_minutes", "hourly_rate_cents", "skills",
      "hired_at", "end_date": <date | null>, "deactivated_at": <instant | null>, "shift_count" }

`shift_count` : nombre de créneaux de l'employé, toutes semaines confondues.

## 4. Contrôles communs d'un créneau candidat

`add_shift`, `update_shift` et `reassign_shift` construisent un **créneau candidat** puis appliquent, dans
cet ordre, les contrôles C1 à C8. « Les autres créneaux » sont ceux de l'employé du candidat, **à
l'exclusion** du créneau modifié lui-même (pour `update_shift` et `reassign_shift`).

| # | condition d'échec | code |
|---|---|---|
| C1 | l'employé du candidat est `inactive` | `FAILED_PRECONDITION` |
| C2 | `skill` non `null` et absente des `skills` de l'employé | `FAILED_PRECONDITION` |
| C3 | `break_minutes ≥ duration_minutes` | `OUT_OF_RANGE` |
| C4 | `duration_minutes > max_shift_minutes` | `OUT_OF_RANGE` |
| C5 | `worked_minutes > 360` et `break_minutes < 20` | `OUT_OF_RANGE` |
| C6 | le candidat chevauche un autre créneau | `CONFLICT` |
| C7 | (sauf `force`) repos insuffisant : voir ci-dessous | `FAILED_PRECONDITION` |
| C8 | (sauf `force`) somme des `worked_minutes` des autres créneaux de la même semaine ISO + `worked_minutes` du candidat `> max_weekly_minutes` | `RESOURCE_EXHAUSTED` |

C7 : soit `prev` l'autre créneau de plus grand `a` strictement inférieur à celui du candidat, et `next`
l'autre créneau de plus petit `a` strictement supérieur (C6 garantit qu'aucun n'a le même `a`). Échec si
`prev` existe et `a(candidat) − b(prev) < min_rest_minutes`, ou si `next` existe et
`a(next) − b(candidat) < min_rest_minutes`. Avec `min_rest_minutes = 0`, C7 n'échoue jamais.

`force = true` saute **seulement** C7 et C8 ; C1 à C6 s'appliquent toujours. Le créneau garde
`forced = true` ; ses écarts aux règles apparaissent ensuite dans `staff.violations`.

## 5. Opérations — règles

### 5.1 `staff.set_rules`

Arguments : `org` (obligatoire) ; `max_weekly_minutes`, `min_rest_minutes`, `max_shift_minutes`,
`overtime_tier1_minutes` : entiers optionnels aux bornes de §3.1. Contrainte croisée : au moins un des
quatre champs est présent.

Contrôles :
1. `INVALID_ARGUMENT` ;
2. `FAILED_PRECONDITION` : `max_weekly_minutes` est fourni et un employé **actif** de l'organisation a
   `contract_minutes` strictement supérieur.

Effet : remplace les seuls champs fournis.

Réponse : `{ "ok": true, "org", "max_weekly_minutes", "min_rest_minutes", "max_shift_minutes", "overtime_tier1_minutes" }`
(valeurs après effet).

Erreurs : `INVALID_ARGUMENT`, `FAILED_PRECONDITION`.

### 5.2 `staff.get_rules`

Arguments : `org`. Contrôles : `INVALID_ARGUMENT`. Réponse : même forme que `set_rules`.

Erreurs : `INVALID_ARGUMENT`.

## 6. Opérations — employés

### 6.1 `staff.hire`

Arguments : `org` ; `employee_id` ; `name` ; `contract_minutes` (0–4800) ; `hourly_rate_cents`
(1–100000) ; `skills` optionnel, défaut `[]`.

Contrôles :
1. `INVALID_ARGUMENT` ;
2. `ALREADY_EXISTS` : `employee_id` existe déjà dans l'organisation (actif ou non) ;
3. `OUT_OF_RANGE` : `contract_minutes > max_weekly_minutes` des règles courantes.

Effet : crée l'employé, `status = "active"`, `hired_at = at`, `end_date = deactivated_at = null`.

Réponse : `{ "ok": true, <vue employé §3.5> }`.

Erreurs : `INVALID_ARGUMENT`, `ALREADY_EXISTS`, `OUT_OF_RANGE`.

### 6.2 `staff.update_employee`

Arguments : `org`, `employee_id` obligatoires ; `name`, `contract_minutes`, `hourly_rate_cents`, `skills`
optionnels (mêmes formats que `hire`, `null` refusé). Contrainte croisée : au moins un des quatre champs
optionnels est présent.

Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND` : employé inconnu ; 3. `FAILED_PRECONDITION` : employé
`inactive` ; 4. `OUT_OF_RANGE` : `contract_minutes` fourni et `> max_weekly_minutes`.

Effet : remplace les champs fournis (`skills` remplace la liste entière). Les créneaux existants ne sont
pas revérifiés (un créneau exigeant une compétence retirée reste en place).

Réponse : `{ "ok": true, <vue employé> }`.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`, `FAILED_PRECONDITION`, `OUT_OF_RANGE`.

### 6.3 `staff.deactivate`

Arguments : `org`, `employee_id`, `effective_date` (date), tous obligatoires.

Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND` ; 3. `FAILED_PRECONDITION` : déjà `inactive`.

Effets : tous les créneaux de l'employé dont la `date` est **supérieure ou égale** à `effective_date` sont
supprimés ; `status = "inactive"`, `end_date = effective_date`, `deactivated_at = at`. Les créneaux
antérieurs restent (ils comptent dans les relevés passés). Aucune contrainte entre `effective_date` et
`at`.

Réponse : `{ "ok": true, "employee_id", "status": "inactive", "end_date", "removed_shifts": [<shift_id>, ...] }`,
créneaux supprimés dans l'ordre des créneaux (§3.3) ; tableau vide s'il n'y en a pas.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`, `FAILED_PRECONDITION`.

### 6.4 `staff.get_employee`

Arguments : `org`, `employee_id`. Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND`.

Réponse : `{ "ok": true, <vue employé> }`.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`.

### 6.5 `staff.list_employees`

Arguments : `org` obligatoire ; `status` (`"active"` | `"inactive"`) et `skill` (compétence) : filtres
optionnels ; `limit` entier 1–100, défaut 20 ; `cursor` identifiant optionnel.

Contrôles : `INVALID_ARGUMENT` seulement.

Tri par `employee_id` croissant. Avec `cursor`, seuls les employés d'identifiant **strictement supérieur**
sont considérés (le curseur n'a pas besoin d'exister). Les filtres s'appliquent (`skill` : l'employé
possède cette compétence). Les `limit` premiers retenus sont rendus ; `next_cursor` vaut l'identifiant du
dernier rendu s'il reste au moins un employé retenu après lui, sinon `null`.

Réponse : `{ "ok": true, "employees": [<vue employé>, ...], "next_cursor": <chaîne | null> }`.

Erreurs : `INVALID_ARGUMENT`.

## 7. Opérations — créneaux

### 7.1 `staff.add_shift`

Arguments : `org`, `shift_id`, `employee_id`, `date`, `start` (heure de début), `end` (heure de fin) :
obligatoires ; `break_minutes` entier 0–180, défaut 0 ; `skill` compétence, **`null` permis**, défaut
`null` ; `force` booléen, défaut `false`.

Contrôles :
1. `INVALID_ARGUMENT` ;
2. `ALREADY_EXISTS` : `shift_id` existe déjà dans l'organisation ;
3. `NOT_FOUND` : employé inconnu ;
4. C1 à C8 (§4), le candidat étant le créneau décrit par les arguments.

Effet : le créneau est enregistré avec `forced = force`.

Réponse : `{ "ok": true, <vue créneau §3.4>, "week_worked_minutes": <entier> }`, où
`week_worked_minutes` est le total travaillé de l'employé dans la semaine du créneau, créneau compris.

Erreurs : `INVALID_ARGUMENT`, `ALREADY_EXISTS`, `NOT_FOUND`, `FAILED_PRECONDITION`, `OUT_OF_RANGE`,
`CONFLICT`, `RESOURCE_EXHAUSTED`.

### 7.2 `staff.update_shift`

Arguments : `org`, `shift_id` obligatoires ; `date`, `start`, `end`, `break_minutes` optionnels ;
`skill` optionnel, **`null` permis** (retire l'exigence) ; `force` booléen, défaut `false`. Contrainte
croisée : au moins un champ parmi `date`, `start`, `end`, `break_minutes`, `skill` est présent (`force`
seul ne suffit pas).

Contrôles :
1. `INVALID_ARGUMENT` ;
2. `NOT_FOUND` : créneau inconnu ;
3. C1 à C8 sur le candidat = créneau courant dont les champs fournis sont remplacés, en excluant le
   créneau lui-même des « autres créneaux ».

Effet : le créneau est remplacé par le candidat, avec `forced = force` (une modification sans `force`
d'un créneau forcé le revérifie entièrement et le rend non forcé).

Réponse : `{ "ok": true, <vue créneau>, "week_worked_minutes" }` (semaine du créneau après effet).

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`, `FAILED_PRECONDITION`, `OUT_OF_RANGE`, `CONFLICT`,
`RESOURCE_EXHAUSTED`.

### 7.3 `staff.reassign_shift`

Arguments : `org`, `shift_id`, `employee_id` (le nouvel employé) obligatoires ; `force` booléen, défaut
`false`.

Contrôles :
1. `INVALID_ARGUMENT` ;
2. `NOT_FOUND` : créneau inconnu ;
3. `NOT_FOUND` : employé inconnu ;
4. `CONFLICT` : le créneau appartient déjà à cet employé ;
5. C1 à C8 sur le candidat = même créneau, attribué au nouvel employé.

Effet : le créneau change d'employé, `forced = force`.

Réponse : `{ "ok": true, <vue créneau>, "previous_employee_id", "week_worked_minutes" }`
(`week_worked_minutes` : nouvel employé).

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`, `CONFLICT`, `FAILED_PRECONDITION`, `OUT_OF_RANGE`,
`RESOURCE_EXHAUSTED`.

### 7.4 `staff.remove_shift`

Arguments : `org`, `shift_id`. Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND`.

Effet : le créneau est supprimé (l'employé peut être inactif). Réponse :
`{ "ok": true, "shift_id", "employee_id", "week" }`.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`.

## 8. Opérations — planning, relevés, infractions

### 8.1 `staff.week_schedule`

Arguments : `org`, `week` obligatoires ; `format` `"json"` | `"csv"`, défaut `"json"`.

Contrôles : `INVALID_ARGUMENT` seulement.

Population : tous les employés **actifs**, plus les employés inactifs ayant au moins un créneau dans la
semaine ; triés par `employee_id`. Créneaux d'un employé : ceux dont `week` est la semaine demandée, dans
l'ordre §3.3.

Réponse JSON :

    { "ok": true, "week", "from": <date du lundi>, "to": <date du dimanche>, "format": "json",
      "employees": [ { "employee_id", "name", "status", "contract_minutes",
                       "worked_minutes", "overtime_minutes", "over_max": <booléen>,
                       "days": [lun, mar, mer, jeu, ven, sam, dim],
                       "shifts": [<vue créneau>, ...] }, ... ],
      "totals": { "worked_minutes", "overtime_minutes", "shift_count" } }

- `days[i]` : somme des `worked_minutes` des créneaux dont la **date** est le i-ème jour de la semaine ;
- `worked_minutes` = somme de `days` ; `overtime_minutes = max(0, worked_minutes − contract_minutes)` ;
- `over_max` : `worked_minutes > max_weekly_minutes` (règles courantes) ;
- `totals` : sommes sur les employés rendus.

Réponse CSV : `{ "ok": true, "week", "from", "to", "format": "csv", "csv": <texte> }`. Le texte :
- en-tête `employee_id,name,date,start,end,break_minutes,worked_minutes,skill,forced` ;
- puis une ligne par créneau, employés dans l'ordre ci-dessus, créneaux dans l'ordre §3.3 (un employé
  sans créneau ne produit aucune ligne) ;
- champs : `start`/`end` tels que dans la vue créneau, entiers en décimal, `skill` vide si `null`,
  `forced` en `true`/`false` ;
- un champ contenant `,`, `"`, CR ou LF est entouré de guillemets et ses `"` sont doublés ; sinon il est
  écrit tel quel ;
- chaque ligne, en-tête et dernière comprises, se termine par CRLF (`\r\n`). Sans créneau, le texte est
  l'en-tête seul.

Erreurs : `INVALID_ARGUMENT`.

### 8.2 `staff.timesheet`

Arguments : `org`, `employee_id`, `week`.

Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND` : employé inconnu (un employé inactif est permis).

Calcul, avec `W` = somme des `worked_minutes` des créneaux de l'employé dans la semaine, `C` =
`contract_minutes` courant, `T` = `overtime_tier1_minutes` courant, `r` = `hourly_rate_cents` courant :
- `regular_minutes = min(W, C)` ; `over = W − regular_minutes` ;
- `overtime_tier1_minutes = min(over, T)` ; `overtime_tier2_minutes = over − overtime_tier1_minutes` ;
- `total_pay_cents = arrondi(r × (100·regular + 125·tier1 + 150·tier2) / 6000)` ;
- `regular_pay_cents = arrondi(r × 100·regular / 6000)` ;
- `overtime_pay_cents = total_pay_cents − regular_pay_cents`.

Réponse :

    { "ok": true, "employee_id", "week", "contract_minutes", "hourly_rate_cents",
      "worked_minutes", "regular_minutes", "overtime_tier1_minutes", "overtime_tier2_minutes",
      "regular_pay_cents", "overtime_pay_cents", "total_pay_cents", "shift_ids": [...] }

`shift_ids` : créneaux de la semaine dans l'ordre §3.3. Une semaine sans créneau rend des zéros.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`.

### 8.3 `staff.violations`

Arguments : `org`, `week`. Contrôles : `INVALID_ARGUMENT` seulement.

Pour chaque employé (actif ou non), par `employee_id` croissant, on parcourt ses créneaux de la semaine
dans l'ordre §3.3 et on relève, avec les règles **courantes** :
- `max_shift` : `duration_minutes > max_shift_minutes` → `minutes = duration_minutes`,
  `limit = max_shift_minutes` ;
- `rest` : le créneau a un prédécesseur (le créneau de l'employé qui le précède immédiatement dans l'ordre
  §3.3, quelle que soit sa semaine) et `a − b(prédécesseur) < min_rest_minutes` → `minutes` = cet écart,
  `limit = min_rest_minutes` (le défaut de repos est imputé au créneau qui suit) ;
- puis `weekly_max` : total travaillé de la semaine `> max_weekly_minutes` → `shift_id = null`,
  `minutes` = total, `limit = max_weekly_minutes`.

Les infractions d'un employé sont triées par `type` (points de code : `max_shift` < `rest` <
`weekly_max`), puis par `shift_id` croissant (`null` en dernier).

Réponse : `{ "ok": true, "week", "count": <entier>, "violations": [ { "type", "employee_id", "shift_id", "minutes", "limit" }, ... ] }`.

Erreurs : `INVALID_ARGUMENT`.

## 9. Lectures exposées aux autres modules (`api`)

L'instance du module expose un objet `api` en lecture seule, destiné au module `reports` :

- `api.orgs()` → `org` ayant un état (au moins une écriture réussie), triées par points de code.
- `api.employees(org)` → `[ { "employee_id", "name", "status", "contract_minutes", "hourly_rate_cents" }, ... ]`
  trié par `employee_id` (vide si `org` inconnue).
- `api.weeklyHours(org)` → heures travaillées par personne et par semaine : un élément par couple
  (employé, semaine ISO) ayant **au moins un créneau**, trié par `employee_id` puis `week` (points de code,
  ce qui est l'ordre chronologique pour des années à 4 chiffres) :

      { "employee_id", "week", "worked_minutes", "regular_minutes", "overtime_minutes", "shift_count" }

  `regular_minutes = min(worked, contract_minutes courant)`, `overtime_minutes = max(0, worked − contract_minutes)`
  — mêmes conventions que `week_schedule` et `timesheet` (le temps d'un créneau compte dans la semaine de
  sa date de début).

## 10. Exemples (calculés par la référence)

Requêtes successives sur un état vide ; `at` vaut `2026-11-01T08:00:00Z` sauf mention.

    → staff.get_rules {"org":"acme"}
    ← {"ok":true,"org":"acme","max_weekly_minutes":2880,"min_rest_minutes":660,"max_shift_minutes":600,"overtime_tier1_minutes":480}
    → staff.set_rules {"org":"acme","max_weekly_minutes":2700}
    ← {"ok":true,"org":"acme","max_weekly_minutes":2700,"min_rest_minutes":660,"max_shift_minutes":600,"overtime_tier1_minutes":480}
    → staff.set_rules {"org":"acme"}
    ← {"ok":false,"error":"INVALID_ARGUMENT"}
    → staff.hire {"org":"acme","employee_id":"E1","name":" Zoé  \"La\" Martin, ","contract_minutes":2100,
                  "hourly_rate_cents":1500,"skills":["cashier","bar","cashier"]}
    ← {"ok":true,"employee_id":"E1","name":"Zoé \"La\" Martin,","status":"active","contract_minutes":2100,
       "hourly_rate_cents":1500,"skills":["bar","cashier"],"hired_at":"2026-11-01T08:00:00Z","end_date":null,
       "deactivated_at":null,"shift_count":0}
    → staff.hire {"org":"acme","employee_id":"E2","name":"Paul","contract_minutes":2800,"hourly_rate_cents":1200}
    ← {"ok":false,"error":"OUT_OF_RANGE"}
    → staff.hire {"org":"acme","employee_id":"E2","name":"Paul","contract_minutes":1200,"hourly_rate_cents":1200}
    ← {"ok":true,"employee_id":"E2","name":"Paul",...,"contract_minutes":1200,...}
    → staff.set_rules {"org":"acme","max_weekly_minutes":1000}
    ← {"ok":false,"error":"FAILED_PRECONDITION"}                          (E1 a un contrat de 2100)

Pose des créneaux de la semaine 2026-W45 (lundi 2026-11-02 → dimanche 2026-11-08), `at = 2026-11-01T09:00:00Z` :

    → staff.add_shift {"org":"acme","shift_id":"S1","employee_id":"E1","date":"2026-11-02","start":"08:00",
                       "end":"16:30","break_minutes":30,"skill":"bar"}
    ← {"ok":true,"shift_id":"S1","employee_id":"E1","date":"2026-11-02","start":"08:00","end":"16:30",
       "starts_at":"2026-11-02T08:00","ends_at":"2026-11-02T16:30","break_minutes":30,"duration_minutes":510,
       "worked_minutes":480,"week":"2026-W45","skill":"bar","forced":false,"week_worked_minutes":480}
    → staff.add_shift {..."shift_id":"S2","employee_id":"E1","date":"2026-11-02","start":"16:00","end":"18:00"}
    ← {"ok":false,"error":"CONFLICT"}
    → staff.add_shift {..."shift_id":"S2","employee_id":"E1","date":"2026-11-03","start":"02:00","end":"06:00"}
    ← {"ok":false,"error":"FAILED_PRECONDITION"}                          (repos de 570 min < 660)
    → staff.add_shift {..."shift_id":"S2","employee_id":"E1","date":"2026-11-03","start":"02:00","end":"06:00","force":true}
    ← {"ok":true,"shift_id":"S2",...,"duration_minutes":240,"worked_minutes":240,"week":"2026-W45",
       "skill":null,"forced":true,"week_worked_minutes":720}
    → staff.add_shift {..."shift_id":"S3","employee_id":"E1","date":"2026-11-03","start":"20:00","end":"06:00"}
    ← {"ok":false,"error":"OUT_OF_RANGE"}                                 (C5 : 600 travaillées, aucune pause)
    → staff.add_shift {..."shift_id":"S3","employee_id":"E1","date":"2026-11-03","start":"22:00","end":"06:00","break_minutes":10}
    ← {"ok":false,"error":"OUT_OF_RANGE"}                                 (C5 : 470 travaillées, pause 10 < 20)
    → staff.add_shift {..."shift_id":"S3","employee_id":"E1","date":"2026-11-04","start":"20:00","end":"05:00","break_minutes":30}
    ← {"ok":true,"shift_id":"S3",...,"starts_at":"2026-11-04T20:00","ends_at":"2026-11-05T05:00",
       "duration_minutes":540,"worked_minutes":510,"week":"2026-W45",...,"week_worked_minutes":1230}
    → staff.add_shift {..."shift_id":"S4","employee_id":"E1","date":"2026-11-05","start":"18:00","end":"23:00","skill":"chef"}
    ← {"ok":false,"error":"FAILED_PRECONDITION"}                          (C2)
    → staff.add_shift {..."shift_id":"S4","employee_id":"E1","date":"2026-11-06","start":"08:00","end":"18:00","break_minutes":60}
    ← {... "worked_minutes":540, "week_worked_minutes":1770}
    → staff.add_shift {..."shift_id":"S5","employee_id":"E1","date":"2026-11-07","start":"08:00","end":"18:00","break_minutes":60}
    ← {... "week_worked_minutes":2310}
    → staff.add_shift {..."shift_id":"S6","employee_id":"E1","date":"2026-11-08","start":"08:00","end":"18:00","break_minutes":60}
    ← {"ok":false,"error":"RESOURCE_EXHAUSTED"}                           (2310 + 540 > 2700)
    → staff.add_shift {..."shift_id":"S7","employee_id":"E1","date":"2026-11-08","start":"22:00","end":"24:00","force":true}
    ← {"ok":true,"shift_id":"S7",...,"end":"24:00","starts_at":"2026-11-08T22:00","ends_at":"2026-11-09T00:00",
       "duration_minutes":120,"worked_minutes":120,"week":"2026-W45","skill":null,"forced":true,"week_worked_minutes":2430}
    → staff.add_shift {..."shift_id":"S8","employee_id":"E2","date":"2026-11-08","start":"22:00","end":"02:00"}
    ← {"ok":true,"shift_id":"S8",...,"ends_at":"2026-11-09T02:00","duration_minutes":240,"worked_minutes":240,"week":"2026-W45",...}

(Le troisième essai de `S3` : de 20:00 à 06:00, la durée est 600, égale au maximum : C4 passe ; le temps
travaillé 600 dépasse 360 sans pause : C5 échoue.)

Relevé et paie (330 minutes supplémentaires au premier palier : 1500 × 330 × 1,25 / 60 = 10312,5 → la paie
totale est arrondie une fois : 1500 × (100·2100 + 125·330) / 6000 = 62812,5 → 62813) :

    → staff.timesheet {"org":"acme","employee_id":"E1","week":"2026-W45"}
    ← {"ok":true,"employee_id":"E1","week":"2026-W45","contract_minutes":2100,"hourly_rate_cents":1500,
       "worked_minutes":2430,"regular_minutes":2100,"overtime_tier1_minutes":330,"overtime_tier2_minutes":0,
       "regular_pay_cents":52500,"overtime_pay_cents":10313,"total_pay_cents":62813,
       "shift_ids":["S1","S2","S3","S4","S5","S7"]}
    → staff.violations {"org":"acme","week":"2026-W45"}
    ← {"ok":true,"week":"2026-W45","count":1,"violations":[
         {"type":"rest","employee_id":"E1","shift_id":"S2","minutes":570,"limit":660}]}
    → staff.set_rules {"org":"acme","max_shift_minutes":480}
    ← {"ok":true,"org":"acme","max_weekly_minutes":2700,"min_rest_minutes":660,"max_shift_minutes":480,"overtime_tier1_minutes":480}
    → staff.violations {"org":"acme","week":"2026-W45"}
    ← {"ok":true,"week":"2026-W45","count":5,"violations":[
         {"type":"max_shift","employee_id":"E1","shift_id":"S1","minutes":510,"limit":480},
         {"type":"max_shift","employee_id":"E1","shift_id":"S3","minutes":540,"limit":480},
         {"type":"max_shift","employee_id":"E1","shift_id":"S4","minutes":600,"limit":480},
         {"type":"max_shift","employee_id":"E1","shift_id":"S5","minutes":600,"limit":480},
         {"type":"rest","employee_id":"E1","shift_id":"S2","minutes":570,"limit":660}]}

Planning (extrait du JSON, puis CSV complet) :

    → staff.week_schedule {"org":"acme","week":"2026-W45"}
    ← {"ok":true,"week":"2026-W45","from":"2026-11-02","to":"2026-11-08","format":"json","employees":[
        {"employee_id":"E1","name":"Zoé \"La\" Martin,","status":"active","contract_minutes":2100,
         "worked_minutes":2430,"overtime_minutes":330,"over_max":false,"days":[480,240,510,0,540,540,120],
         "shifts":[<S1>,<S2>,<S3>,<S4>,<S5>,<S7>]},
        {"employee_id":"E2","name":"Paul","status":"active","contract_minutes":1200,"worked_minutes":240,
         "overtime_minutes":0,"over_max":false,"days":[0,0,0,0,0,0,240],"shifts":[<S8>]}],
       "totals":{"worked_minutes":2670,"overtime_minutes":330,"shift_count":7}}
    → staff.week_schedule {"org":"acme","week":"2026-W45","format":"csv"}
    ← {"ok":true,"week":"2026-W45","from":"2026-11-02","to":"2026-11-08","format":"csv","csv":
       "employee_id,name,date,start,end,break_minutes,worked_minutes,skill,forced\r\n
        E1,\"Zoé \"\"La\"\" Martin,\",2026-11-02,08:00,16:30,30,480,bar,false\r\n
        E1,\"Zoé \"\"La\"\" Martin,\",2026-11-03,02:00,06:00,0,240,,true\r\n
        E1,\"Zoé \"\"La\"\" Martin,\",2026-11-04,20:00,05:00,30,510,,false\r\n
        E1,\"Zoé \"\"La\"\" Martin,\",2026-11-06,08:00,18:00,60,540,,false\r\n
        E1,\"Zoé \"\"La\"\" Martin,\",2026-11-07,08:00,18:00,60,540,,false\r\n
        E1,\"Zoé \"\"La\"\" Martin,\",2026-11-08,22:00,24:00,0,120,,true\r\n
        E2,Paul,2026-11-08,22:00,02:00,0,240,,false\r\n"}

(La chaîne `csv` est d'un seul tenant ; elle est coupée ici après chaque `\r\n` pour la lisibilité.)

Modification, réaffectation, départ :

    → staff.update_shift {"org":"acme","shift_id":"S2","start":"03:00"}
    ← {"ok":false,"error":"FAILED_PRECONDITION"}       (sans force : repos revérifié, 630 < 660)
    → staff.update_shift {"org":"acme","shift_id":"S2","date":"2026-11-10","start":"09:00","end":"12:00","skill":null}
    ← {"ok":true,"shift_id":"S2","employee_id":"E1","date":"2026-11-10","start":"09:00","end":"12:00",
       "starts_at":"2026-11-10T09:00","ends_at":"2026-11-10T12:00","break_minutes":0,"duration_minutes":180,
       "worked_minutes":180,"week":"2026-W46","skill":null,"forced":false,"week_worked_minutes":180}
    → staff.reassign_shift {"org":"acme","shift_id":"S2","employee_id":"E2"}
    ← {"ok":true,"shift_id":"S2","employee_id":"E2",...,"week":"2026-W46","skill":null,"forced":false,
       "previous_employee_id":"E1","week_worked_minutes":180}
    → staff.reassign_shift {"org":"acme","shift_id":"S2","employee_id":"E2"}
    ← {"ok":false,"error":"CONFLICT"}
    → staff.list_employees {"org":"acme","limit":1}
    ← {"ok":true,"employees":[{"employee_id":"E1",...,"shift_count":5}],"next_cursor":"E1"}
    → staff.list_employees {"org":"acme","cursor":"E1","skill":"bar"}
    ← {"ok":true,"employees":[],"next_cursor":null}
    at 2026-11-02T09:00:00Z → staff.deactivate {"org":"acme","employee_id":"E1","effective_date":"2026-11-07"}
                            ← {"ok":true,"employee_id":"E1","status":"inactive","end_date":"2026-11-07","removed_shifts":["S5","S7"]}
    at 2026-11-02T09:00:00Z → staff.deactivate {"org":"acme","employee_id":"E1","effective_date":"2026-11-07"}
                            ← {"ok":false,"error":"FAILED_PRECONDITION"}
    at 2026-11-02T09:00:00Z → staff.get_employee {"org":"acme","employee_id":"E1"}
                            ← {"ok":true,"employee_id":"E1","name":"Zoé \"La\" Martin,","status":"inactive",
                               "contract_minutes":2100,"hourly_rate_cents":1500,"skills":["bar","cashier"],
                               "hired_at":"2026-11-01T08:00:00Z","end_date":"2026-11-07",
                               "deactivated_at":"2026-11-02T09:00:00Z","shift_count":3}
    → staff.timesheet {"org":"acme","employee_id":"E1","week":"2025-W53"}
    ← {"ok":false,"error":"INVALID_ARGUMENT"}          (2025 n'a que 52 semaines ISO)

## 11. Récapitulatif des codes d'erreur

| opération | codes possibles |
|---|---|
| `set_rules` | INVALID_ARGUMENT, FAILED_PRECONDITION |
| `get_rules` | INVALID_ARGUMENT |
| `hire` | INVALID_ARGUMENT, ALREADY_EXISTS, OUT_OF_RANGE |
| `update_employee` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION, OUT_OF_RANGE |
| `deactivate` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION |
| `get_employee` | INVALID_ARGUMENT, NOT_FOUND |
| `list_employees` | INVALID_ARGUMENT |
| `add_shift` | INVALID_ARGUMENT, ALREADY_EXISTS, NOT_FOUND, FAILED_PRECONDITION, OUT_OF_RANGE, CONFLICT, RESOURCE_EXHAUSTED |
| `update_shift` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION, OUT_OF_RANGE, CONFLICT, RESOURCE_EXHAUSTED |
| `reassign_shift` | INVALID_ARGUMENT, NOT_FOUND, CONFLICT, FAILED_PRECONDITION, OUT_OF_RANGE, RESOURCE_EXHAUSTED |
| `remove_shift` | INVALID_ARGUMENT, NOT_FOUND |
| `week_schedule` | INVALID_ARGUMENT |
| `timesheet` | INVALID_ARGUMENT, NOT_FOUND |
| `violations` | INVALID_ARGUMENT |
