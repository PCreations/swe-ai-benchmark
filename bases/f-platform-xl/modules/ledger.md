# Module `ledger` — comptabilité générale en partie double

## 1. Objet

Le module `ledger` tient, pour chaque organisation, une comptabilité générale minimale mais
rigoureuse : un **plan de comptes**, des **écritures en partie double** (brouillon, validation,
extourne), un **verrou de périodes** mensuelles (clôture et réouverture), et des **restitutions** :
balance générale, grand livre d'un compte, liste des écritures, exports du journal en CSV, en
largeur fixe et en JSON.

Le module ne dépend d'aucun autre module (`depends_on: []`). Il n'a aucune notion propre à la
plateforme de réservation. Tout est rattaché à une organisation désignée par l'argument `org` ;
deux organisations ne partagent rien (comptes, écritures, numérotation, périodes).

Une organisation n'a pas besoin d'être créée : une organisation jamais vue se comporte comme une
organisation vide (aucun compte, aucune écriture, aucune période close, prochain numéro 1).

Ce document est la seule source : tout comportement observable est fixé ici.

## 2. Conventions générales

### 2.1 Requêtes, réponses, erreurs

Chaque opération reçoit un objet `args` et rend soit `{ "ok": true, ... }`, soit
`{ "ok": false, "error": "<CODE>" }`. Une erreur n'a **aucun effet**. Les contrôles d'une opération
sont faits dans l'ordre documenté ; le premier qui échoue donne la réponse.

**Contrôle de forme (toujours en premier, code `INVALID_ARGUMENT`)** : `args` doit être un objet ;
tout champ requis doit être présent ; tout champ non listé (requis ou optionnel) est refusé ; chaque
valeur doit avoir le type, le format et les bornes documentés (y compris les éléments de listes et
les sous-objets). Toutes les règles marquées « forme » ci-dessous font partie de ce premier contrôle,
quel que soit l'ordre dans lequel les champs apparaissent. Un champ optionnel présent avec la valeur
`null` est mal formé (sauf mention contraire).

L'horloge est le champ `at` de la requête (`AAAA-MM-JJTHH:MM:SSZ`, UTC). Aucune autre horloge,
aucun fuseau, aucune locale, aucun hasard.

### 2.2 Formats

| Nom | Règle |
|---|---|
| `org` | chaîne `^[a-z0-9][a-z0-9_-]{0,63}$` |
| code de compte | chaîne `^[1-9][0-9]{2,7}$` (3 à 8 chiffres, premier chiffre non nul) |
| identifiant d'écriture | chaîne `^[A-Za-z0-9_-]{1,40}$`, sensible à la casse |
| date | `AAAA-MM-JJ`, date grégorienne valide, année 2000 à 2099 |
| période | `AAAA-MM`, mois 01 à 12, année 2000 à 2099 |
| montant | entier de centimes, **1 à 100 000 000 000** inclus dans une ligne |
| instant | `AAAA-MM-JJTHH:MM:SSZ`, recopié tel quel depuis `at` |

La période d'une date est ses 7 premiers caractères (`"2026-02-15"` → `"2026-02"`). Dates et
périodes, dans ces formats fixes, se comparent comme des chaînes.

**Comparaison de chaînes** : toujours par points de code Unicode (pour les codes de compte et
identifiants, tous ASCII, c'est l'ordre des octets). Jamais de comparaison sensible à la locale.

### 2.3 Textes libres

Les textes libres sont `name` (compte), `memo` (écriture) et `label` (ligne). Normalisation, dans
cet ordre :

1. la valeur doit être une chaîne bien formée (pas de demi-paire de substitution isolée) ;
2. retrait en tête et en fin des caractères U+0020, U+0009, U+000A, U+000D (et de ceux-là seulement) ;
3. normalisation Unicode NFC ;
4. refus si le résultat contient un caractère U+0000 à U+001F ou U+007F ;
5. la longueur, comptée en **points de code** après normalisation, doit être dans les bornes.

Un échec à l'une de ces étapes est `INVALID_ARGUMENT`. La valeur stockée et rendue est la valeur
normalisée. Bornes : `name` 1 à 80, `memo` 0 à 140, `label` 0 à 60. La casse est conservée.

### 2.4 Signe des soldes

Un **solde** est toujours exprimé en centimes, **signé, positif au débit** :
solde = Σ débits − Σ crédits. Un compte de produits créditeur de 120,50 a un solde de `-12050`.

## 3. Modèle de données

### 3.1 Compte

| Champ | Type | Règle |
|---|---|---|
| `code` | chaîne | code de compte, unique dans l'organisation, immuable |
| `name` | chaîne | texte 1..80 |
| `type` | chaîne | `asset`, `liability`, `equity`, `revenue`, `expense` |
| `normal` | chaîne | dérivé : `debit` pour `asset` et `expense`, `credit` pour les trois autres |
| `status` | chaîne | `active` ou `archived` |
| `created_at`, `updated_at` | instant | `at` de la création ; `at` de la dernière modification effective |

Vue rendue d'un compte (« vue compte ») : les champs ci-dessus plus `balance`, le solde de toutes
les lignes **validées** du compte, toutes dates confondues.

Au plus **500 comptes** par organisation (archivés compris).

### 3.2 Écriture

| Champ | Type | Règle |
|---|---|---|
| `entry_id` | chaîne | identifiant d'écriture, unique dans l'organisation |
| `status` | chaîne | `draft` (brouillon) ou `posted` (validée) |
| `number` | entier ou `null` | numéro de validation ; `null` pour un brouillon |
| `date` | date | date comptable |
| `memo` | chaîne | texte 0..140, `""` par défaut |
| `lines` | liste | 2 à 50 lignes, dans l'ordre fourni |
| `created_at`, `updated_at`, `posted_at` | instant | `posted_at` est `null` pour un brouillon |
| `reverses` | chaîne ou `null` | identifiant de l'écriture extournée par celle-ci |
| `reversed_by` | chaîne ou `null` | identifiant de l'extourne de celle-ci |

Ligne : `account` (code), `side` (`"debit"` ou `"credit"`), `amount` (montant > 0), `label`
(texte 0..60, `""` par défaut). Les lignes sont numérotées à partir de 1 dans l'ordre de la liste
(`line`).

Vue rendue d'une écriture (« vue écriture ») :

    { "entry_id", "status", "number", "date", "period", "memo",
      "lines": [ { "line", "account", "side", "amount", "label" }, ... ],
      "debit_total", "credit_total", "balanced",
      "created_at", "updated_at", "posted_at", "reverses", "reversed_by" }

`period` est la période de `date` ; `debit_total` (resp. `credit_total`) est la somme des montants
des lignes au débit (resp. au crédit) ; `balanced` vaut `debit_total == credit_total`.

Résumé d'une écriture (« résumé ») :

    { "entry_id", "status", "number", "date", "memo", "debit_total", "credit_total",
      "line_count", "reverses", "reversed_by" }

### 3.3 Organisation

Chaque organisation a : ses comptes, ses écritures, `next_number` (entier, initialement 1) et
`closed_through` (période ou `null`, initialement `null`).

### 3.4 Invariants

1. Une écriture validée est **équilibrée** (`debit_total == credit_total`, donc ≥ 1 ligne de
   chaque côté) et **immuable** : seuls `reversed_by` et `updated_at` peuvent changer (par une
   extourne). Elle ne peut pas être supprimée.
2. Un brouillon peut être déséquilibré ; il ne compte dans **aucun** solde ni restitution, sauf
   `list_entries`, `get_entry` et `status`.
3. **Numérotation** : à chaque validation (par `post_entry`, `create_entry` avec `post: true`, ou
   `reverse_entry`), l'écriture reçoit `number = next_number`, puis `next_number` augmente de 1.
   Les numéros sont donc 1, 2, 3… sans trou, dans l'ordre chronologique des validations, quelle que
   soit la date comptable. Un numéro n'est jamais réattribué.
4. **Périodes** : une période `P` est close si `closed_through != null` et `P <= closed_through`.
   Aucune écriture (brouillon ou validée) ne peut avoir une date dans une période close au moment où
   elle est créée, modifiée, validée ou passée en extourne. Fermer une période exige qu'aucun
   brouillon n'y soit daté ; il n'existe donc jamais de brouillon dans une période close.
5. Un compte archivé ne peut figurer dans aucune ligne d'une écriture créée, modifiée ou extournée
   après son archivage. Un compte n'est archivable que si son solde est nul et qu'aucun brouillon ne
   l'utilise.
6. Une écriture est extournée au plus une fois ; une extourne n'est pas extournable.
7. Sommes : tous les calculs sont en entiers exacts (aucun arrondi n'intervient).

## 4. Opérations

Notation : « forme » = contrôle `INVALID_ARGUMENT` du §2.1. Chaque opération exige `org` (forme
du §2.2).

### 4.1 `ledger.create_account`

Arguments : `org`, `code` (code de compte), `name` (texte 1..80), `type` (l'un des cinq types).
Tous requis.

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. un compte de ce code existe déjà (actif ou archivé) → `ALREADY_EXISTS` ;
3. l'organisation a déjà 500 comptes → `RESOURCE_EXHAUSTED`.

Effet : crée le compte, `status: "active"`, `created_at = updated_at = at`.

Réponse : `{ "ok": true, "account": <vue compte> }` (solde 0).

Exemple (`at = 2026-03-01T09:00:00Z`) :

    → {"org":"acme","code":"512","name":"  Banque  ","type":"asset"}
    ← {"ok":true,"account":{"code":"512","name":"Banque","type":"asset","normal":"debit",
       "status":"active","balance":0,"created_at":"2026-03-01T09:00:00Z",
       "updated_at":"2026-03-01T09:00:00Z"}}
    → {"org":"acme","code":"0512","name":"X","type":"asset"}        ← INVALID_ARGUMENT

### 4.2 `ledger.update_account`

Arguments : `org`, `code` requis ; `name` (texte 1..80), `type`, `status` (`active`|`archived`)
optionnels. Forme : au moins un des trois optionnels doit être présent.

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. compte inconnu → `NOT_FOUND` ;
3. `type` présent, différent du type actuel, et le compte figure dans au moins une ligne d'une
   écriture quelconque (brouillon ou validée) → `FAILED_PRECONDITION` ;
4. `status: "archived"` demandé alors que le compte est `active`, et un brouillon utilise le
   compte → `FAILED_PRECONDITION` ;
5. même cas d'archivage, et le solde (validé, toutes dates) du compte n'est pas nul →
   `FAILED_PRECONDITION`.

Effet : applique chaque champ fourni ; changer `type` recalcule `normal`. Si au moins une valeur
change réellement, `updated_at = at` ; sinon rien n'est modifié. Réactiver un compte archivé
(`status: "active"`) est toujours permis.

Réponse : `{ "ok": true, "changed": <booléen>, "account": <vue compte> }`.

### 4.3 `ledger.list_accounts`

Arguments : `org` requis ; `type` (l'un des cinq types) et `status` (`active`|`archived`|`all`,
défaut `all`) optionnels.

Contrôles : forme → `INVALID_ARGUMENT`.

Réponse : `{ "ok": true, "accounts": [<vue compte>, ...] }` — les comptes qui passent les filtres,
triés par `code` croissant (points de code : `"401" < "4010" < "411"`).

### 4.4 `ledger.create_entry`

Arguments :

| Champ | Requis | Règle (forme) |
|---|---|---|
| `org` | oui | §2.2 |
| `entry_id` | oui | identifiant d'écriture |
| `date` | oui | date |
| `lines` | oui | liste de 2 à 50 objets `{account, side, amount, label?}` ; aucun autre champ ; `account` code de compte, `side` `"debit"`/`"credit"`, `amount` montant 1..100 000 000 000, `label` texte 0..60 |
| `memo` | non | texte 0..140, défaut `""` |
| `post` | non | booléen, défaut `false` |

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. une écriture de cet identifiant existe (brouillon ou validée) → `ALREADY_EXISTS` ;
3. une ligne désigne un compte inconnu → `NOT_FOUND` ;
4. la période de `date` est close → `FAILED_PRECONDITION` ;
5. une ligne désigne un compte archivé → `FAILED_PRECONDITION` ;
6. `post: true` et l'écriture n'est pas équilibrée → `FAILED_PRECONDITION`.

Effet : crée un brouillon (`number: null`, `posted_at: null`, `created_at = updated_at = at`). Avec
`post: true`, il est aussitôt validé (§3.4-3) : `status: "posted"`, `posted_at = updated_at = at`.

Plusieurs lignes peuvent viser le même compte, du même côté ou non.

Réponse : `{ "ok": true, "entry": <vue écriture> }`.

Exemple (`at = 2026-03-02T10:00:00Z`, comptes 512 et 101 existants) :

    → {"org":"acme","entry_id":"E1","date":"2026-01-05","memo":"Apport, initial",
       "lines":[{"account":"512","side":"debit","amount":1000000},
                {"account":"101","side":"credit","amount":1000000}],"post":true}
    ← {"ok":true,"entry":{"entry_id":"E1","status":"posted","number":1,"date":"2026-01-05",
       "period":"2026-01","memo":"Apport, initial",
       "lines":[{"line":1,"account":"512","side":"debit","amount":1000000,"label":""},
                {"line":2,"account":"101","side":"credit","amount":1000000,"label":""}],
       "debit_total":1000000,"credit_total":1000000,"balanced":true,
       "created_at":"2026-03-02T10:00:00Z","updated_at":"2026-03-02T10:00:00Z",
       "posted_at":"2026-03-02T10:00:00Z","reverses":null,"reversed_by":null}}

Un brouillon déséquilibré est accepté :

    → {"org":"acme","entry_id":"E3","date":"2026-02-15",
       "lines":[{"account":"606","side":"debit","amount":4500},
                {"account":"401","side":"credit","amount":4000}]}
    ← {"ok":true,"entry":{"entry_id":"E3","status":"draft","number":null, ...
       "debit_total":4500,"credit_total":4000,"balanced":false, ... "posted_at":null, ...}}

### 4.5 `ledger.update_entry`

Arguments : `org`, `entry_id` requis ; `date`, `memo`, `lines` optionnels (mêmes formes qu'au
§4.4). Forme : au moins un des trois optionnels doit être présent.

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. écriture inconnue → `NOT_FOUND` ;
3. l'écriture n'est pas un brouillon → `FAILED_PRECONDITION` ;
4. `lines` fourni et une ligne désigne un compte inconnu → `NOT_FOUND` ;
5. `date` fournie et sa période est close → `FAILED_PRECONDITION` ;
6. `lines` fourni et une ligne désigne un compte archivé → `FAILED_PRECONDITION`.

Effet : remplace chaque champ fourni (`lines` est remplacée en entier) ; `updated_at = at` dans tous
les cas, même si les valeurs sont identiques. L'équilibre n'est pas exigé.

Réponse : `{ "ok": true, "entry": <vue écriture> }`.

### 4.6 `ledger.post_entry`

Arguments : `org`, `entry_id`, requis.

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. écriture inconnue → `NOT_FOUND` ;
3. l'écriture est déjà validée → `CONFLICT` ;
4. l'écriture n'est pas équilibrée → `FAILED_PRECONDITION`.

(Par les invariants 4 et 5, un brouillon n'est jamais dans une période close ni sur un compte
archivé : ces cas n'ont pas de contrôle propre.)

Effet : validation (§3.4-3) ; `posted_at = updated_at = at`.

Réponse : `{ "ok": true, "entry": <vue écriture> }`.

### 4.7 `ledger.delete_entry`

Arguments : `org`, `entry_id`, requis.

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. écriture inconnue → `NOT_FOUND` ;
3. l'écriture est validée → `FAILED_PRECONDITION`.

Effet : le brouillon disparaît entièrement ; son identifiant redevient libre.

Réponse : `{ "ok": true, "entry_id": <chaîne>, "deleted": true }`.

### 4.8 `ledger.reverse_entry`

Arguments : `org`, `entry_id`, `reversal_id` (identifiant d'écriture) requis ; `date` (date, défaut :
les 10 premiers caractères de `at`) et `memo` (texte 0..140, défaut `"Extourne de <entry_id>"`)
optionnels.

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. écriture `entry_id` inconnue → `NOT_FOUND` ;
3. une écriture `reversal_id` existe déjà (y compris `reversal_id == entry_id`) → `ALREADY_EXISTS` ;
4. l'écriture est un brouillon → `FAILED_PRECONDITION` ;
5. l'écriture est elle-même une extourne (`reverses != null`) → `FAILED_PRECONDITION` ;
6. l'écriture est déjà extournée (`reversed_by != null`) → `CONFLICT` ;
7. la date de l'extourne est antérieure à la date de l'écriture → `OUT_OF_RANGE` ;
8. la période de la date de l'extourne est close → `FAILED_PRECONDITION` ;
9. une ligne de l'écriture vise un compte désormais archivé → `FAILED_PRECONDITION`.

Effet : crée l'écriture `reversal_id`, directement validée (§3.4-3) : mêmes lignes, dans le même
ordre, mêmes comptes, montants et libellés, **côtés inversés** ; `reverses = entry_id` ;
`created_at = updated_at = posted_at = at`. L'écriture d'origine reçoit `reversed_by = reversal_id`
et `updated_at = at`.

Réponse : `{ "ok": true, "entry": <vue écriture de l'extourne>, "original": <résumé de l'origine> }`.

Exemple (`at = 2026-03-02T10:00:14Z`, E2 validée n° 2 du 2026-02-10, 512 D 120050 « Client
Durand » / 706 C 120050, prochain numéro 4) :

    → {"org":"acme","entry_id":"E2","reversal_id":"R2"}
    ← {"ok":true,"entry":{"entry_id":"R2","status":"posted","number":4,"date":"2026-03-02",
       "period":"2026-03","memo":"Extourne de E2",
       "lines":[{"line":1,"account":"512","side":"credit","amount":120050,"label":"Client Durand"},
                {"line":2,"account":"706","side":"debit","amount":120050,"label":""}],
       "debit_total":120050,"credit_total":120050,"balanced":true,
       "created_at":"2026-03-02T10:00:14Z","updated_at":"2026-03-02T10:00:14Z",
       "posted_at":"2026-03-02T10:00:14Z","reverses":"E2","reversed_by":null},
       "original":{"entry_id":"E2","status":"posted","number":2,"date":"2026-02-10",
       "memo":"Facture \"F-12\"","debit_total":120050,"credit_total":120050,"line_count":2,
       "reverses":null,"reversed_by":"R2"}}

Rejouée avec `reversal_id: "R2b"` : `CONFLICT`. Extourner `R2` : `FAILED_PRECONDITION`.

### 4.9 `ledger.get_entry`

Arguments : `org`, `entry_id`, requis.

Contrôles : forme → `INVALID_ARGUMENT` ; écriture inconnue → `NOT_FOUND`.

Réponse : `{ "ok": true, "entry": <vue écriture> }`.

### 4.10 `ledger.list_entries`

Arguments : `org` requis ; optionnels :

| Champ | Forme | Sens |
|---|---|---|
| `status` | `draft`\|`posted` | filtre sur le statut |
| `from`, `to` | date | `from <= date <= to` (bornes incluses) |
| `account` | code de compte | écritures ayant au moins une ligne sur ce compte (le compte n'a pas à exister) |
| `limit` | entier 1..100, défaut 20 | taille de page |
| `cursor` | voir ci-dessous | reprise après une page |

**Tri** : `date` croissante, puis `entry_id` croissant (points de code). Brouillons et écritures
validées sont mêlés selon ce seul tri.

**Curseur** : chaîne `<date>~<entry_id>` (date au format date valide, `~` littéral, identifiant
d'écriture), ex. `"2026-02-10~E2"`. Une autre forme est `INVALID_ARGUMENT`. Avec un curseur, la page
commence au premier élément (filtré, trié) **strictement après** la clé `(date, entry_id)` du curseur ;
la clé n'a pas besoin d'exister.

Contrôles :
1. forme (dont le curseur) → `INVALID_ARGUMENT` ;
2. `from` et `to` présents et `from > to` → `OUT_OF_RANGE`.

Réponse : `{ "ok": true, "entries": [<résumé>, ...], "next_cursor": <chaîne ou null> }` —
`entries` contient au plus `limit` résumés ; `next_cursor` vaut la clé du dernier résumé de la page
s'il reste au moins un élément après lui, sinon `null`.

### 4.11 `ledger.close_period`

Arguments : `org`, `period` (période), requis.

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. `closed_through != null` et `period <= closed_through` (déjà close) → `CONFLICT` ;
3. `period` n'est pas strictement antérieure à la période de `at` (`period >= at[0..7]`) →
   `FAILED_PRECONDITION` ;
4. un brouillon a une date dont la période est `<= period` → `FAILED_PRECONDITION`.

Effet : `closed_through = period`. Toutes les périodes jusqu'à `period` incluse sont closes, même
celles qui précédaient sans avoir été closes une à une.

Réponse : `{ "ok": true, "closed_through": <période>, "previously_closed_through": <période ou null>,
"posted_entries": <entier> }` — `posted_entries` compte les écritures validées dont la période est
dans l'intervalle nouvellement fermé : `> previously_closed_through` (ou sans borne basse si `null`)
et `<= period`.

Exemple (`at = 2026-03-02T10:00:11Z`, une écriture validée en janvier, un brouillon en février) :

    → {"org":"acme","period":"2026-02"}  ← {"ok":false,"error":"FAILED_PRECONDITION"}
    → {"org":"acme","period":"2026-01"}
    ← {"ok":true,"closed_through":"2026-01","previously_closed_through":null,"posted_entries":1}
    → {"org":"acme","period":"2026-03"}  ← FAILED_PRECONDITION (mois courant)

### 4.12 `ledger.reopen_period`

Arguments : `org`, `period` (période), requis.

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. `period != closed_through` (y compris `closed_through == null`) → `FAILED_PRECONDITION`.
   Seule la dernière période close se rouvre.

Effet : `closed_through` devient le mois précédant `period` (`"2026-01"` → `"2025-12"`,
`"2000-01"` → `"1999-12"`). Les périodes antérieures restent closes.

Réponse : `{ "ok": true, "reopened": <période>, "closed_through": <période> }`.

### 4.13 `ledger.trial_balance` (balance générale)

Arguments : `org`, `from`, `to` (périodes) requis ; `include_zero` (booléen, défaut `false`).

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. `from > to`, ou l'intervalle couvre plus de 24 mois (`(aa(to)×12 + mm(to)) − (aa(from)×12 +
   mm(from)) >= 24`) → `OUT_OF_RANGE`.

Calcul, sur les seules écritures **validées**, pour chaque compte de l'organisation (actif ou
archivé) :
- `opening` : solde (§2.4) des lignes dont la période est `< from` ;
- `debit`, `credit` : sommes des montants au débit, au crédit, des lignes dont la période est dans
  `[from, to]` ;
- `closing = opening + debit − credit`.

Les lignes de période `> to` sont ignorées.

`rows` : une ligne par compte, triées par code croissant, de la forme
`{ "account", "name", "type", "opening", "debit", "credit", "closing" }` ; un compte dont
`opening`, `debit` et `credit` sont tous nuls est omis, sauf si `include_zero` vaut `true`.

`by_type` : exactement cinq éléments, dans l'ordre `asset`, `liability`, `equity`, `revenue`,
`expense` : `{ "type", "opening", "debit", "credit", "closing" }`, sommes des comptes de ce type
(comptes omis compris, qui sont nuls).

`totals` : `{ "opening_debit", "opening_credit", "debit", "credit", "closing_debit",
"closing_credit" }` où `opening_debit = Σ max(opening, 0)`, `opening_credit = Σ max(−opening, 0)`,
de même pour `closing_*` ; `debit`, `credit` sont les sommes des colonnes. Par construction
`debit == credit`, `opening_debit == opening_credit`, `closing_debit == closing_credit`.

`net_income` : résultat de l'intervalle = Σ (`credit − debit`) sur les comptes `revenue` et
`expense` (positif = bénéfice).

Réponse : `{ "ok": true, "from", "to", "rows", "by_type", "totals", "net_income" }`.

Exemple (après les écritures E1, E2, E3 et l'extourne R2 des exemples) :

    → {"org":"acme","from":"2026-02","to":"2026-03"}
    ← {"ok":true,"from":"2026-02","to":"2026-03",
       "rows":[
        {"account":"101","name":"Capital","type":"equity","opening":-1000000,"debit":0,"credit":0,"closing":-1000000},
        {"account":"401","name":"Fournisseurs","type":"liability","opening":0,"debit":0,"credit":4500,"closing":-4500},
        {"account":"512","name":"Banque","type":"asset","opening":1000000,"debit":120050,"credit":120050,"closing":1000000},
        {"account":"606","name":"Achats non stockés","type":"expense","opening":0,"debit":4500,"credit":0,"closing":4500},
        {"account":"706","name":"Prestations de services","type":"revenue","opening":0,"debit":120050,"credit":120050,"closing":0}],
       "by_type":[
        {"type":"asset","opening":1000000,"debit":120050,"credit":120050,"closing":1000000},
        {"type":"liability","opening":0,"debit":0,"credit":4500,"closing":-4500},
        {"type":"equity","opening":-1000000,"debit":0,"credit":0,"closing":-1000000},
        {"type":"revenue","opening":0,"debit":120050,"credit":120050,"closing":0},
        {"type":"expense","opening":0,"debit":4500,"credit":0,"closing":4500}],
       "totals":{"opening_debit":1000000,"opening_credit":1000000,"debit":244600,"credit":244600,
                 "closing_debit":1004500,"closing_credit":1004500},
       "net_income":-4500}

### 4.14 `ledger.account_ledger` (grand livre d'un compte)

Arguments : `org`, `account` (code), `from`, `to` (dates) requis ; `limit` (entier 1..200, défaut
50) et `cursor` optionnels.

**Curseur** : chaîne `<date>~<number>~<line>` : une date valide, `~`, le numéro d'écriture (entier
décimal 1 à 999 999 999 sans zéro de tête), `~`, le numéro de ligne (1 à 99 sans zéro de tête).
Ex. `"2026-02-10~2~1"`. Une autre forme est `INVALID_ARGUMENT`.

Contrôles :
1. forme (dont le curseur) → `INVALID_ARGUMENT` ;
2. compte inconnu → `NOT_FOUND` ;
3. `from > to` → `OUT_OF_RANGE`.

Calcul sur les lignes **validées** portant sur le compte (un compte archivé reste consultable) :
- tri : `date` croissante, puis `number` croissant, puis `line` croissant ;
- `opening` : solde des lignes de date `< from` ;
- mouvements : les lignes de date dans `[from, to]`, chacune donnant une rangée
  `{ "date", "entry_id", "number", "line", "memo", "label", "debit", "credit", "balance" }` où
  `debit` (resp. `credit`) vaut le montant si la ligne est au débit (resp. au crédit), sinon 0, et
  `balance` le solde cumulé **après** cette ligne, à partir de `opening` (le cumul porte sur tout
  l'intervalle, pas sur la page) ;
- `total_debit`, `total_credit` : sommes sur tout l'intervalle ; `closing = opening + total_debit −
  total_credit`.

Pagination : la page contient au plus `limit` rangées, à partir de la première rangée strictement
après la clé `(date, number, line)` du curseur (comparaison : date en chaîne, puis numéros en
entiers). `next_cursor` vaut la clé de la dernière rangée de la page s'il en reste au moins une
après elle, sinon `null`.

Réponse : `{ "ok": true, "account", "from", "to", "opening", "total_debit", "total_credit",
"closing", "rows", "next_cursor" }` (`opening`, totaux et `closing` sont identiques sur toutes les
pages).

Exemple :

    → {"org":"acme","account":"512","from":"2026-02-01","to":"2026-03-31","limit":1}
    ← {"ok":true,"account":"512","from":"2026-02-01","to":"2026-03-31","opening":1000000,
       "total_debit":120050,"total_credit":120050,"closing":1000000,
       "rows":[{"date":"2026-02-10","entry_id":"E2","number":2,"line":1,"memo":"Facture \"F-12\"",
                "label":"Client Durand","debit":120050,"credit":0,"balance":1120050}],
       "next_cursor":"2026-02-10~2~1"}
    → (même requête avec "cursor":"2026-02-10~2~1")
    ← {... "rows":[{"date":"2026-03-02","entry_id":"R2","number":4,"line":1,
                "memo":"Extourne de E2","label":"Client Durand","debit":0,"credit":120050,
                "balance":1000000}],"next_cursor":null}

### 4.15 `ledger.export` (journal)

Arguments : `org`, `format` (`csv`|`fixed`|`json`), `from`, `to` (dates), tous requis.

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. `from > to` → `OUT_OF_RANGE` ;
3. le nombre total de lignes exportées dépasse 5 000 → `RESOURCE_EXHAUSTED`.

Sélection : écritures **validées** de date dans `[from, to]`, triées par `date` croissante puis
`number` croissant ; à l'intérieur d'une écriture, les lignes dans leur ordre.

Réponse : `{ "ok": true, "format", "entry_count", "line_count", "debit_total", "credit_total",
"content" }` — `content` est une chaîne décrite ci-dessous ; `debit_total`/`credit_total` sont les
sommes des montants des lignes exportées au débit/au crédit.

**Format `csv`.** Séparateur `,`, fin de ligne `\r\n` après **chaque** ligne, y compris la
dernière. Première ligne, l'en-tête exact :

    number,date,entry_id,memo,line,account,label,debit,credit

Puis une ligne par ligne d'écriture : `number` (décimal), `date` (`AAAA-MM-JJ`), `entry_id`, `memo`,
`line`, `account`, `label`, `debit`, `credit`. La colonne du côté de la ligne porte le montant en
unités avec deux décimales et le point comme séparateur (`120050` → `1200.50`, `5` → `0.05`,
`1000000` → `10000.00`, sans séparateur de milliers ni signe) ; l'autre colonne est vide.
Échappement : un champ contenant `,` ou `"` est entouré de `"` et chacun de ses `"` est doublé ;
tout autre champ est écrit tel quel (les textes ne contiennent ni CR ni LF, §2.3). Un export vide
est l'en-tête seul.

Exemple de deux lignes :

    2,2026-02-10,E2,"Facture ""F-12""",1,512,Client Durand,1200.50,
    1,2026-01-05,E1,"Apport, initial",2,101,,,10000.00

**Format `fixed` (largeur fixe).** Une ligne par ligne d'écriture, puis une ligne de fin ; chaque
ligne fait exactement **154 caractères** (points de code) suivis de `\n` (y compris la dernière).
Le contenu est de l'UTF-8 : la largeur est comptée en points de code, pas en octets. Champ
numérique : chiffres décimaux complétés à gauche par des `0`. Champ texte : complété à droite par
des espaces U+0020, ou tronqué aux N premiers points de code.

| Colonnes | Largeur | Contenu |
|---|---|---|
| 1 | 1 | `L` |
| 2–9 | 8 | `number`, zéros à gauche |
| 10–17 | 8 | date `AAAAMMJJ` |
| 18–57 | 40 | `entry_id`, texte |
| 58–60 | 3 | `line`, zéros à gauche |
| 61–68 | 8 | `account`, texte |
| 69 | 1 | `D` (débit) ou `C` (crédit) |
| 70–84 | 15 | `amount` en centimes, zéros à gauche |
| 85–124 | 40 | `memo`, texte (tronqué) |
| 125–154 | 30 | `label`, texte (tronqué) |

Ligne de fin (toujours présente, seule ligne d'un export vide) :

| Colonnes | Largeur | Contenu |
|---|---|---|
| 1 | 1 | `T` |
| 2–9 | 8 | `entry_count`, zéros à gauche |
| 10–17 | 8 | `line_count`, zéros à gauche |
| 18–32 | 15 | `debit_total`, zéros à gauche |
| 33–47 | 15 | `credit_total`, zéros à gauche |
| 48–154 | 107 | espaces |

Exemple (une ligne, les espaces de remplissage sont significatifs) :

    L0000000220260210E2                                      001512     D000000000120050Facture "F-12"                          Client Durand                 

**Format `json`.** `content` est un texte JSON compact (aucun espace hors des chaînes), clés dans
cet ordre exact :

    {"org":…,"from":…,"to":…,
     "entries":[{"number":…,"date":…,"entry_id":…,"memo":…,"reverses":<chaîne|null>,
                 "lines":[{"line":…,"account":…,"side":"debit"|"credit","amount":<centimes>,"label":…}]}],
     "totals":{"entries":…,"lines":…,"debit":…,"credit":…}}

Échappement des chaînes : `"` → `\"`, `\` → `\\` ; aucun autre caractère n'est échappé (les textes
n'ont pas de caractère de contrôle ; les non-ASCII sont écrits tels quels en UTF-8).

Exemple complet (`from 2026-02-01`, `to 2026-02-28`) :

    {"org":"acme","from":"2026-02-01","to":"2026-02-28","entries":[{"number":2,"date":"2026-02-10","entry_id":"E2","memo":"Facture \"F-12\"","reverses":null,"lines":[{"line":1,"account":"512","side":"debit","amount":120050,"label":"Client Durand"},{"line":2,"account":"706","side":"credit","amount":120050,"label":""}]},{"number":3,"date":"2026-02-15","entry_id":"E3","memo":"","reverses":null,"lines":[{"line":1,"account":"606","side":"debit","amount":4500,"label":""},{"line":2,"account":"401","side":"credit","amount":4500,"label":""}]}],"totals":{"entries":2,"lines":4,"debit":124550,"credit":124550}}

### 4.16 `ledger.status`

Arguments : `org`, requis.

Contrôles : forme → `INVALID_ARGUMENT`.

Réponse :

    { "ok": true, "org", "closed_through": <période|null>,
      "accounts": { "active": <entier>, "archived": <entier> },
      "entries": { "draft": <entier>, "posted": <entier> },
      "next_number": <entier> }

## 5. Récapitulatif des codes d'erreur

| Opération | Codes |
|---|---|
| `create_account` | INVALID_ARGUMENT, ALREADY_EXISTS, RESOURCE_EXHAUSTED |
| `update_account` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION |
| `list_accounts` | INVALID_ARGUMENT |
| `create_entry` | INVALID_ARGUMENT, ALREADY_EXISTS, NOT_FOUND, FAILED_PRECONDITION |
| `update_entry` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION |
| `post_entry` | INVALID_ARGUMENT, NOT_FOUND, CONFLICT, FAILED_PRECONDITION |
| `delete_entry` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION |
| `reverse_entry` | INVALID_ARGUMENT, NOT_FOUND, ALREADY_EXISTS, FAILED_PRECONDITION, CONFLICT, OUT_OF_RANGE |
| `get_entry` | INVALID_ARGUMENT, NOT_FOUND |
| `list_entries` | INVALID_ARGUMENT, OUT_OF_RANGE |
| `close_period` | INVALID_ARGUMENT, CONFLICT, FAILED_PRECONDITION |
| `reopen_period` | INVALID_ARGUMENT, FAILED_PRECONDITION |
| `trial_balance` | INVALID_ARGUMENT, OUT_OF_RANGE |
| `account_ledger` | INVALID_ARGUMENT, NOT_FOUND, OUT_OF_RANGE |
| `export` | INVALID_ARGUMENT, OUT_OF_RANGE, RESOURCE_EXHAUSTED |
| `status` | INVALID_ARGUMENT |

## 6. Interface de lecture pour les autres modules (`api`)

Le module `reports` (et tout module qui déclare `ledger` dans `depends_on`) lit la comptabilité par
une interface en processus, sans passer par le protocole. Toutes ces fonctions sont **en lecture
seule**, synchrones, et ne valident pas leurs arguments : l'appelant fournit des valeurs aux formats
du §2.2 (une organisation inconnue se comporte comme vide). Elles ne considèrent que les écritures
**validées** et rendent des valeurs JSON neuves (l'appelant peut les modifier sans effet sur
l'état).

| Fonction | Résultat |
|---|---|
| `closedThrough(org)` | `closed_through` : période ou `null` |
| `accounts(org)` | liste de `{ code, name, type, normal, status }`, triée par `code` croissant, archivés compris |
| `balanceAt(org, code, date)` | entier : solde (§2.4) des lignes du compte de date `<= date` ; 0 pour un compte inconnu |
| `periodBalances(org, fromPeriod, toPeriod)` | liste de `{ account, period, debit, credit, net }` pour chaque couple (compte, période) ayant au moins une ligne validée de période dans `[fromPeriod, toPeriod]` ; `net = debit − credit` ; triée par `account` puis `period` croissants ; les couples sans mouvement sont absents |
| `postedLines(org, fromDate, toDate)` | liste de `{ date, number, entry_id, line, account, side, amount }`, une par ligne d'écriture validée de date dans `[fromDate, toDate]`, triée par `date`, `number`, `line` croissants |

Relations utiles : le solde d'ouverture d'un compte au début de la période `P` est
`balanceAt(org, code, <dernier jour du mois précédant P>)` ; la somme des `net` de
`periodBalances` sur un compte et un intervalle vaut la différence des soldes aux bornes.

## 7. Persistance

Tout l'état (comptes, écritures y compris brouillons, `next_number`, `closed_through`, par
organisation) survit au redémarrage du processus sur le même `BENCH_DATA_DIR`. Après relance, chaque
opération rend exactement ce qu'elle aurait rendu sans relance.
