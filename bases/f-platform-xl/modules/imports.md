# Module `imports` — import CSV vers l'inventaire

## 1. Objet

Le module `imports` charge des fichiers CSV (texte fourni dans la requête), les découpe selon la
RFC 4180 étendue (séparateurs `,` `;` tabulation, guillemets, BOM, fins de ligne variées), fait
correspondre leurs colonnes aux champs d'une **cible** grâce à un **profil de correspondance**,
convertit les cellules (nombres, montants décimaux, dates), puis :
- en **essai à blanc** (`validate`), simule l'import ligne à ligne sans aucun effet sur
  l'inventaire et produit un rapport d'erreurs par ligne ;
- en **application** (`apply`), crée réellement les catégories, équipements ou mouvements dans le
  module `inventory`, en mode tout-ou-rien ou partiel.

**Dépendance** : `depends_on: ["inventory"]`. Toutes les écritures passent par les accès
d'écriture d'`inventory` décrits dans `docs/modules/inventory.md` §9.1 : `createCategory`,
`createItem`, `recordMovement` (qui se comportent exactement comme les opérations
`inventory.create_category`, `inventory.create_item`, `inventory.record_movement`) et `dryRun`.
Les règles de ces opérations (validation, normalisation, codes d'erreur) s'appliquent donc
telles quelles à chaque ligne importée.

Le module expose 12 opérations nommées `imports.<verbe>`. Tout est rattaché à une organisation
(`org`) ; l'import d'une organisation n'écrit que dans la même organisation d'`inventory`.

## 2. Conventions communes

Les conventions d'`inventory` §2.1, §2.2, §2.5 et §2.7 s'appliquent à l'identique : une requête
porte `op`, `args`, `at` ; `at` est la seule horloge ; un échec `{ok:false, error}` n'a aucun effet ;
`INVALID_ARGUMENT` (champ inconnu, requis absent, mauvais type, hors bornes, `null`) est contrôlé
en premier ; les chaînes se comparent par points de code ; les clés décrites sont toujours
présentes.

Types :

| Nom | Règle |
|---|---|
| `org`, `mapping_id`, `import_id`, curseurs | 1 à 32 caractères `[A-Za-z0-9_-]`, sensibles à la casse |
| `target` | `"categories"` \| `"items"` \| `"movements"` |
| `content` | chaîne (le fichier CSV entier, déjà décodé : le module ne traite pas d'octets ni d'encodages) |

**Rogner** une chaîne signifie retirer en tête et en fin les espaces U+0020 et tabulations U+0009
(et rien d'autre : l'espace insécable est conservée).

**Clé d'en-tête** d'un nom de colonne : la chaîne rognée, normalisée en NFC, dont seules les
lettres ASCII `A-Z` sont mises en minuscules. `"  Libellé "` et `"libellé"` ont la même clé ;
`"LIBELLÉ"` a la clé `"libellÉ"`, différente.

## 3. Cibles et champs importables

Chaque cible a une liste ordonnée de champs. « Requis » signifie que chaque ligne doit fournir une
valeur (par une colonne non vide ou une valeur par défaut). La colonne « vers » donne l'argument de
l'opération d'`inventory` qui reçoit la valeur (même nom quand rien n'est indiqué).

**`categories`** → `inventory.create_category`

| Champ | Type | Requis |
|---|---|---|
| `category_id` | texte | oui |
| `name` | texte | oui |
| `parent_id` | texte | non |
| `method` | énuméré `linear`, `declining`, `none` | non |
| `useful_life_months` | entier | non |

**`items`** → `inventory.create_item`

| Champ | Type | Requis | Vers |
|---|---|---|---|
| `item_id` | texte | oui | |
| `name` | texte | oui | |
| `category_id` | texte | oui | |
| `cost` | montant | oui | `cost_cents` |
| `salvage` | montant | non | `salvage_cents` |
| `in_service_date` | date | oui | |
| `method` | énuméré `linear`, `declining`, `none` | non | |
| `useful_life_months` | entier | non | |
| `quantity` | entier | non | |
| `location` | texte | oui | |
| `serial` | texte | non | |

**`movements`** → `inventory.record_movement`

| Champ | Type | Requis |
|---|---|---|
| `item_id` | texte | oui |
| `kind` | énuméré `receipt`, `issue`, `transfer`, `adjustment` | oui |
| `quantity` | entier | oui |
| `location` | texte | oui |
| `to_location` | texte | non |
| `note` | texte | non |

## 4. Conversion d'une cellule

Une cellule est d'abord **rognée**. Une cellule rognée vide signifie « pas de valeur ». Sinon, selon
le type du champ (les options `decimal_separator` et `date_format` viennent du profil) :

| Type | Règle | Code d'erreur |
|---|---|---|
| texte | la valeur rognée, telle quelle (`inventory` la valide et la normalise) | — |
| énuméré | la valeur rognée, lettres ASCII mises en minuscules (`"TRANSFER"` → `"transfer"`, `"Declining"` → `"declining"`), doit être une des valeurs listées | `invalid_enum` |
| entier | 1 à 9 chiffres ASCII `0-9`, rien d'autre (ni signe, ni espace, ni séparateur) ; zéros en tête permis | `invalid_integer` |
| date | `date_format = "iso"` : `AAAA-MM-JJ` (exactement 4, 2, 2 chiffres) ; `"dmy"` : `J/M/AAAA` avec 1 ou 2 chiffres pour le jour et le mois, 4 pour l'année ; puis date réelle, année 2000 à 2099 ; résultat écrit `AAAA-MM-JJ` | `invalid_date` |
| montant | voir ci-dessous ; résultat en centimes entiers | `invalid_money` |

**Montants.** Soit `D` le séparateur décimal du profil (`"."` par défaut, ou `","`), et l'ensemble
des séparateurs de milliers `G` = { U+0020, U+00A0, U+202F, et celui de `.`/`,` qui n'est pas `D` }.
Une valeur est acceptée si elle a l'une des deux formes :
1. partie entière de 1 à 12 chiffres sans séparateur ;
2. partie entière groupée : 1 à 3 chiffres, puis 1 à 3 groupes formés d'**un même** caractère de
   `G` suivi d'exactement 3 chiffres ;

suivie, éventuellement, de `D` et de 1 ou 2 chiffres. Valeur = partie entière × 100 + partie
décimale (un chiffre décimal compte pour des dizaines de centimes). Aucun signe, aucun symbole
monétaire. Exemples avec `D = "."` : `"12,000.00"` → 1 200 000 ; `"2 500.5"` → 250 050 ; `"49.90"`
→ 4 990 ; `"1800"` → 180 000 ; `"99.999"`, `"1,23"`, `"1 000,000"` (groupes mixtes ou décimales
de 3 chiffres), `"-5"` → `invalid_money`. Avec `D = ","` : `"1.234,5"` → 123 450 ; `"12,50"` →
1 250.

Les bornes (montant maximal, quantité, durée…) ne sont pas contrôlées par `imports` : elles le
sont par `inventory`, dont le refus donne une erreur `inventory:<CODE>` (§6.3).

## 5. Lecture du CSV

### 5.1 Prétraitement

1. Si `content` commence par U+FEFF (BOM), ce caractère est retiré (une seule fois, seulement en
   tête).
2. **Séparateur** : celui de l'argument `delimiter`, ou, s'il vaut `"auto"` (défaut), le
   séparateur détecté :
   - on saute les caractères CR (U+000D) et LF (U+000A) du début ;
   - on parcourt la suite jusqu'au premier CR ou LF situé hors guillemets, ou jusqu'à la fin ;
     chaque `"` bascule l'état « entre guillemets » ; on compte les `,`, `;` et tabulations
     rencontrés hors guillemets ;
   - le séparateur est celui qui a le plus grand nombre ; en cas d'égalité, le premier dans
     l'ordre `,` puis `;` puis tabulation ; si aucun n'apparaît, `,`.

### 5.2 Découpage (automate)

Le texte est lu caractère par caractère, sans aucune normalisation (seuls `"`, CR, LF et le séparateur, tous ASCII, ont un sens pour l'automate ; tout autre caractère est recopié tel quel). Une **fin de
ligne** est CRLF (comptée comme une seule), CR seul ou LF seul. Le compteur de **lignes
physiques** commence à 1 et augmente de 1 à chaque fin de ligne, y compris à l'intérieur d'un champ
entre guillemets.

Au début d'un enregistrement :
- si le caractère courant est une fin de ligne, la ligne est **vide** : elle est sautée (aucun
  enregistrement) ;
- sinon, l'enregistrement commence ; son numéro de ligne est la ligne physique courante.

Lecture d'un champ :
- **champ entre guillemets** (premier caractère `"`) : tout jusqu'au `"` fermant ; `""` donne un
  `"` littéral ; les fins de ligne et séparateurs sont conservés tels quels dans la valeur. Si le
  texte se termine avant le `"` fermant : erreur `unterminated_quote`, ligne = celle où le champ a
  commencé. Après le `"` fermant, le caractère suivant doit être le séparateur, une fin de ligne ou
  la fin du texte ; sinon erreur `invalid_quote` (ligne courante). Ex. `"x"y`.
- **champ simple** : tout jusqu'au séparateur, à une fin de ligne ou à la fin du texte. Un `"` dans
  un champ simple donne `invalid_quote` (ligne courante). Ex. `a"b`, ou ` "b"` (espace avant le
  guillemet ouvrant).
- Aucun rognage n'est fait au découpage.

Après un champ : un séparateur ouvre le champ suivant (un séparateur en fin de ligne produit donc
un dernier champ vide) ; une fin de ligne ou la fin du texte termine l'enregistrement. La dernière
fin de ligne du fichier est facultative.

### 5.3 En-tête et largeur

- Si le texte ne contient aucun enregistrement : erreur `empty_file` (ligne 1).
- `has_header = true` (défaut) : le premier enregistrement est l'en-tête. Les noms de colonnes sont
  rognés puis normalisés NFC ; un nom vide donne `empty_header`, deux noms de même clé
  d'en-tête donnent `duplicate_header` (ligne : celle de l'en-tête). La **largeur** est le nombre
  de colonnes de l'en-tête. Les enregistrements suivants sont les **enregistrements de données**,
  numérotés à partir de 1 (`record`).
- `has_header = false` : tous les enregistrements sont des données ; la largeur est le nombre de
  champs du premier.
- Un enregistrement de largeur différente n'est pas une erreur de lecture : il produit l'erreur de
  ligne `column_count` à la validation (§6.2).

Une erreur de lecture (`unterminated_quote`, `invalid_quote`, `empty_file`, `empty_header`,
`duplicate_header`) arrête la lecture : l'import est enregistré avec le statut `failed` et
`parse_error = { "reason", "line" }` (§7.5).

## 6. Profil de correspondance et traitement des lignes

### 6.1 Profil

Un profil (`mapping`) appartient à une organisation et vise une cible. Il contient :
- `columns` : liste ordonnée de 1 à 30 couples `{ source, field }` : `field` est un champ de la
  cible (au plus une fois dans la liste) ; `source` désigne une colonne du fichier :
  - `#n` (n de 1 à 999, sans zéro en tête) : la n-ième colonne (fonctionne avec ou sans en-tête) ;
  - sinon un nom de colonne, comparé par clé d'en-tête (exige un en-tête).
  Une même source peut alimenter plusieurs champs.
- `defaults` : liste de 0 à 30 couples `{ field, value }` (chaîne), au plus un par champ : valeur
  utilisée quand le champ n'a pas de valeur dans la ligne (colonne absente du profil ou cellule
  vide). La valeur est convertie comme une cellule (§4) à la création du profil.
- `decimal_separator` : `"."` (défaut) ou `","` ; `date_format` : `"iso"` (défaut) ou `"dmy"`.

**Résolution** d'un profil sur un import : chaque `source` doit désigner une colonne existante :
`#n` avec `n <= largeur` ; un nom présent dans l'en-tête (un nom est irrésoluble sans en-tête).
Si une source ne se résout pas, la validation est refusée (`FAILED_PRECONDITION`).

### 6.2 Traitement d'un enregistrement

Pour chaque enregistrement de données, dans l'ordre, on produit zéro, une ou plusieurs **entrées
d'erreur** `{ "record", "line", "column", "field", "code", "value" }` :

1. **Largeur** : si le nombre de champs diffère de la largeur, une seule erreur `{column: null,
   field: null, code: "column_count", value: "<nombre de champs, en décimal>"}` ; l'enregistrement
   est invalide, on passe au suivant.
2. **Conversion** : pour chaque couple de `columns`, dans l'ordre du profil : la cellule rognée ;
   vide → pas de valeur ; sinon conversion (§4) ; un échec donne `{column: <source du profil>,
   field, code: <code de conversion>, value: <cellule rognée>}` et le champ est marqué
   « en erreur ».
3. **Défauts** : chaque champ sans valeur et non en erreur prend la valeur par défaut du profil, s'il
   y en a une.
4. **Requis** : pour chaque champ requis de la cible, **dans l'ordre de la table de §3**, s'il n'a
   pas de valeur et n'est pas en erreur : `{column: <source du couple de ce champ, ou null s'il
   n'est pas dans columns>, field, code: "missing_value", value: null}`.
5. Si des erreurs ont été produites aux étapes 2 à 4, l'enregistrement est invalide.
6. Sinon on appelle l'écriture d'`inventory` de la cible avec `org` = l'organisation de l'import,
   les champs ayant une valeur (renommés selon la colonne « vers »), et l'instant `at` de la
   requête en cours. Les champs sans valeur sont **absents** des arguments (les défauts
   d'`inventory` s'appliquent). Si `inventory` répond `{ok:false, error: E}`, une erreur
   `{column: null, field: null, code: "inventory:E", value: null}` ; l'enregistrement est
   invalide. Sinon il est **valide** et son effet est fait.

Les enregistrements sont traités **séquentiellement** : un enregistrement voit les effets des
enregistrements valides qui le précèdent dans le même fichier (une catégorie créée ligne 2 peut être
le parent de la ligne 3 ; un doublon d'identifiant dans le fichier donne
`inventory:ALREADY_EXISTS` à sa seconde occurrence ; une sortie de stock voit les entrées
précédentes).

Le **rapport** d'un passage contient `records` (nombre d'enregistrements de données), `valid`,
`invalid` (`valid + invalid = records`) et la liste complète des entrées d'erreur, dans l'ordre
des enregistrements puis dans l'ordre de production ci-dessus.

### 6.3 Codes d'erreur de ligne

| Code | Origine |
|---|---|
| `column_count` | largeur différente |
| `invalid_integer`, `invalid_money`, `invalid_date`, `invalid_enum` | conversion (§4) |
| `missing_value` | champ requis sans valeur |
| `inventory:INVALID_ARGUMENT`, `inventory:ALREADY_EXISTS`, `inventory:NOT_FOUND`, `inventory:CONFLICT`, `inventory:FAILED_PRECONDITION`, `inventory:OUT_OF_RANGE` | refus d'`inventory` |

Ces codes ne sont **jamais** des réponses d'opération : ils n'apparaissent que dans les rapports.

### 6.4 Essai à blanc et application

- **Essai à blanc** : le passage complet (§6.2) est exécuté dans `dryRun` d'`inventory` : les
  écritures des lignes valides ont lieu et sont visibles des lignes suivantes, puis l'état
  d'`inventory` est rétabli exactement (aucun équipement, aucune catégorie, aucun numéro de
  mouvement consommé).
- **Application, mode `atomic`** : on fait d'abord un essai à blanc ; s'il compte au moins une ligne
  invalide, rien n'est appliqué et l'import passe `rejected` (le rapport est celui de l'essai) ;
  sinon on refait le passage pour de bon (même résultat) et l'import passe `applied`.
- **Application, mode `partial`** : un seul passage pour de bon ; les lignes valides sont
  appliquées, les invalides ignorées ; l'import passe `applied` (même si aucune ligne n'est valide).

## 7. Modèle de données

### 7.1 Vue profil

    { "mapping_id", "target", "columns": [ { "source", "field" } ], "defaults": [ { "field", "value" } ],
      "decimal_separator", "date_format", "created_at" }

`source` est la source rognée et normalisée NFC ; `value` d'un défaut est la chaîne **rognée**
fournie (pas la valeur convertie). Les listes gardent l'ordre de création.

### 7.2 Import

| Champ | Sens |
|---|---|
| `import_id` | identifiant fourni, unique dans l'organisation |
| `target` | cible |
| `status` | `uploaded`, `failed`, `validated`, `rejected`, `applied`, `cancelled` |
| `delimiter` | séparateur utilisé : `","`, `";"` ou `"\t"` (même en cas d'échec de lecture) |
| `has_header` | booléen |
| `columns` | noms d'en-tête (rognés, NFC, casse d'origine), ou `null` sans en-tête ou en échec |
| `column_count` | largeur ; 0 en échec de lecture |
| `records` | nombre d'enregistrements de données ; 0 en échec |
| `created_at` | `at` du dépôt |
| `mapping_id` | profil de la dernière validation, ou `null` |
| `report` | résumé du dernier rapport, ou `null` |
| `parse_error` | `{ "reason", "line" }` ou `null` |

Résumé de rapport : `{ "kind": "validate" | "apply", "mode": null | "atomic" | "partial",
"records", "valid", "invalid", "applied", "error_count" }` (`mode` est `null` pour `validate` ;
`applied` vaut 0 pour `validate` et pour un `atomic` refusé, sinon le nombre de lignes appliquées ;
`error_count` est le nombre d'entrées d'erreur).

**Vue import** : un objet avec exactement les douze clés du tableau.

### 7.3 Cycle de vie

    upload ──▶ uploaded ──validate──▶ validated ──apply──▶ applied        (final)
           └─▶ failed                       │      └─apply atomic avec erreurs──▶ rejected
    validate est permis depuis uploaded, validated, rejected (et ramène à validated)
    cancel est permis depuis uploaded, failed, validated, rejected ──▶ cancelled (final)

### 7.4 Limites

- `content` : au plus 200 000 points de code (BOM compris) ;
- au plus 5 000 enregistrements de données par import ;
- au plus 50 profils par organisation.

### 7.5 Persistance

Profils, imports (enregistrements découpés compris), statuts et rapports complets survivent au
redémarrage du processus sur le même `BENCH_DATA_DIR`.

## 8. Opérations

### 8.1 `imports.create_mapping`

Arguments : `org` ; `mapping_id` ; `target` ; `columns` : liste de 1 à 30 objets `{source,
field}` ; `defaults` (opt., défaut `[]`) : liste de 0 à 30 objets `{field, value}` ;
`decimal_separator` (opt., défaut `"."`) : `"."` | `","` ; `date_format` (opt., défaut `"iso"`) :
`"iso"` | `"dmy"`.

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT` : forme ; un élément de `columns` ou `defaults` qui n'est pas un objet aux
   deux clés exactes ; `source` non chaîne, ou rognée de longueur hors 1 à 64 points de code, ou
   commençant par `#` sans être de la forme `#n` (§6.1) ; `field` qui n'est pas un champ de la
   cible ; un champ deux fois dans `columns` ou deux fois dans `defaults` ; `value` non chaîne,
   rognée vide, ou non convertible (§4, avec les options de ce profil).
2. `ALREADY_EXISTS` : `mapping_id` existe dans l'organisation.
3. `FAILED_PRECONDITION` : un champ requis de la cible n'est couvert ni par `columns` ni par
   `defaults`.
4. `RESOURCE_EXHAUSTED` : l'organisation a déjà 50 profils.

Réponse : `{ "ok": true, "mapping": <vue profil> }`.

Exemple :

    → {"op":"imports.create_mapping","at":"2026-02-01T10:01:00Z","args":{"org":"acme","mapping_id":"M-ITEM",
       "target":"items","columns":[{"source":"item_id","field":"item_id"},{"source":"name","field":"name"},
       {"source":"category","field":"category_id"},{"source":"cost","field":"cost"},
       {"source":"acquired","field":"in_service_date"},{"source":"qty","field":"quantity"},
       {"source":"where","field":"location"},{"source":"serial","field":"serial"}],
       "defaults":[{"field":"quantity","value":"1"}],"date_format":"dmy"}}
    ← {"ok":true,"mapping":{"mapping_id":"M-ITEM","target":"items","columns":[…mêmes 8 couples…],
       "defaults":[{"field":"quantity","value":"1"}],"decimal_separator":".","date_format":"dmy",
       "created_at":"2026-02-01T10:01:00Z"}}

Un profil `items` dont `columns` ne contient que `item_id` et sans défauts → `FAILED_PRECONDITION`.

### 8.2 `imports.get_mapping`

Arguments : `org` ; `mapping_id`. Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND`.
Réponse : `{ "ok": true, "mapping": <vue profil> }`.

### 8.3 `imports.list_mappings`

Arguments : `org` ; `target` (opt.). Contrôles : 1. `INVALID_ARGUMENT`.
Réponse : `{ "ok": true, "mappings": [<vue profil>, …] }`, profils de l'organisation (de la cible
si fournie), triés par `mapping_id`.

### 8.4 `imports.delete_mapping`

Arguments : `org` ; `mapping_id`.

Contrôles, dans l'ordre : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND` ; 3. `CONFLICT` : un import de
l'organisation au statut `validated` a ce profil pour `mapping_id` (il sera utilisé par `apply`).

Effet : supprime le profil (son identifiant redevient libre). Les imports d'autres statuts qui le
citent gardent leur `mapping_id`.
Réponse : `{ "ok": true, "mapping_id", "deleted": true }`.

### 8.5 `imports.upload`

Arguments : `org` ; `import_id` ; `target` ; `content` : chaîne ; `delimiter` (opt., défaut
`"auto"`) : `"auto"` | `","` | `";"` | `"\t"` (tabulation) ; `has_header` (opt., défaut `true`) :
booléen.

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT`.
2. `ALREADY_EXISTS` : `import_id` existe dans l'organisation (quel que soit son statut).
3. `RESOURCE_EXHAUSTED` : `content` dépasse 200 000 points de code.
4. Lecture (§5). Si elle réussit et donne plus de 5 000 enregistrements de données :
   `RESOURCE_EXHAUSTED` (rien n'est enregistré).

Effets : enregistre l'import, statut `uploaded` (lecture réussie) ou `failed` (erreur de lecture,
avec `parse_error`). **Une erreur de lecture n'est pas une erreur d'opération** : la réponse est un
succès qui porte `status: "failed"`.

Réponse : `{ "ok": true, "import": <vue import> }`.

Exemple (BOM, `;` détecté, champ entre guillemets contenant `;`, CRLF) — `content` :
`"﻿code;libellé;parent;méthode;durée\r\nIT;Informatique;;Declining;60\r\nIT-LAP;\"Portables; légers\";IT;linear;36\r\nFURN;Mobilier;;;120\r\nBAD;;;linear;abc\r\nIT;Doublon;;;\r\n"` :

    ← {"ok":true,"import":{"import_id":"IMP-1","target":"categories","status":"uploaded","delimiter":";",
       "has_header":true,"columns":["code","libellé","parent","méthode","durée"],"column_count":5,
       "records":5,"created_at":"2026-02-01T10:04:00Z","mapping_id":null,"report":null,"parse_error":null}}

Autres contenus : `"a,b\n1,\"x\"y\n"` → `status "failed"`, `parse_error {"reason":"invalid_quote","line":2}` ;
`"a,A\n1,2\n"` → `duplicate_header`, ligne 1 ; `"a,b\n1,\"open\n"` → `unterminated_quote`, ligne 2 ;
`"\r\n\r\n"` → `empty_file`, ligne 1.

### 8.6 `imports.get_import`

Arguments : `org` ; `import_id`. Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND`.
Réponse : `{ "ok": true, "import": <vue import> }`.

### 8.7 `imports.list_imports`

Arguments : `org` ; `status` (opt.) : un des six statuts ; `target` (opt.) ; `limit` (opt., défaut
20) : entier 1 à 100 ; `cursor` (opt.) : identifiant.

Contrôles : 1. `INVALID_ARGUMENT`.

Tri par `import_id` ; pagination comme `inventory.list_items` : imports filtrés d'`import_id >
cursor`, les `limit` premiers, `next_cursor` = `import_id` du dernier renvoyé s'il en reste, sinon
`null`.

Réponse : `{ "ok": true, "imports": [ { "import_id", "target", "status", "records", "created_at" } ],
"next_cursor" }`.

### 8.8 `imports.preview`

Arguments : `org` ; `import_id` ; `limit` (opt., défaut 5) : entier 1 à 50.

Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND` ; 3. `FAILED_PRECONDITION` : statut `failed`.

Réponse : `{ "ok": true, "import_id", "columns" (comme la vue import), "records", "rows": [ {
"record", "line", "fields": [chaînes brutes, non rognées] } ] }` : les `limit` premiers
enregistrements de données, dans l'ordre.

Exemple (IMP-1 ci-dessus, `limit: 2`) :

    {"ok":true,"import_id":"IMP-1","columns":["code","libellé","parent","méthode","durée"],"records":5,
     "rows":[{"record":1,"line":2,"fields":["IT","Informatique","","Declining","60"]},
             {"record":2,"line":3,"fields":["IT-LAP","Portables; légers","IT","linear","36"]}]}

### 8.9 `imports.validate` (essai à blanc)

Arguments : `org` ; `import_id` ; `mapping_id`.

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT`.
2. `NOT_FOUND` : import inconnu.
3. `NOT_FOUND` : profil inconnu.
4. `FAILED_PRECONDITION` : statut autre que `uploaded`, `validated` ou `rejected`.
5. `FAILED_PRECONDITION` : cible du profil différente de celle de l'import.
6. `FAILED_PRECONDITION` : une source du profil ne se résout pas (§6.1).

Effets : passage en essai à blanc (§6.4) avec l'instant `at` ; l'import passe `validated`,
`mapping_id` = ce profil, le rapport (`kind: "validate"`) remplace le précédent. Aucun effet sur
`inventory`.

Réponse : `{ "ok": true, "import_id", "status": "validated", "mapping_id", "records", "valid",
"invalid", "first_errors": [les 10 premières entrées d'erreur au plus] }`.

Exemple (IMP-1, profil `M-CAT` : `code`→`category_id`, `Libellé`→`name`, `parent`→`parent_id`,
`méthode`→`method`, `#5`→`useful_life_months`) :

    {"ok":true,"import_id":"IMP-1","status":"validated","mapping_id":"M-CAT","records":5,"valid":3,"invalid":2,
     "first_errors":[
      {"record":4,"line":5,"column":"#5","field":"useful_life_months","code":"invalid_integer","value":"abc"},
      {"record":4,"line":5,"column":"Libellé","field":"name","code":"missing_value","value":null},
      {"record":5,"line":6,"column":null,"field":null,"code":"inventory:ALREADY_EXISTS","value":null}]}

(la ligne 5 réutilise `IT`, créé — en simulation — par l'enregistrement 1 ; après l'appel,
`inventory.list_categories` est toujours vide.)

### 8.10 `imports.apply`

Arguments : `org` ; `import_id` ; `mode` (opt., défaut `"atomic"`) : `"atomic"` | `"partial"`.

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT`.
2. `NOT_FOUND` : import inconnu.
3. `FAILED_PRECONDITION` : statut différent de `validated`.

Effets : passage(s) selon le mode (§6.4) avec le profil `mapping_id` de l'import (il existe : sa
suppression est interdite tant que l'import est `validated`) et l'instant `at` de cette requête ;
le rapport (`kind: "apply"`) remplace le précédent ; statut `applied` ou `rejected`. Les
résultats peuvent différer de la validation si `inventory` a changé entre-temps.

Réponse : `{ "ok": true, "import_id", "status", "mode", "records", "applied", "invalid",
"first_errors" }` (`applied` : nombre de lignes appliquées, 0 si `rejected`).

Exemple : IMP-1 validé ci-dessus ; `apply` (atomique) →
`{"ok":true,"import_id":"IMP-1","status":"rejected","mode":"atomic","records":5,"applied":0,"invalid":2,"first_errors":[…les 3 mêmes entrées…]}` ;
nouvelle `validate` puis `apply` avec `mode: "partial"` → `"status":"applied","applied":3,"invalid":2`
et `inventory.list_categories` donne `IT`, `IT-LAP` (nom `"Portables; légers"`, parent `IT`),
`FURN`.

Exemple d'équipements (profil `M-ITEM` de §8.1, catégories `IT`, `IT-LAP` et `FURN` existantes, aucun équipement ; séparateur `,` détecté, fins de ligne LF) — fichier :

    item_id,name,category,cost,acquired,qty,where,serial
    EQ-1,Serveur,IT,"12,000.00",15/03/2025,1,dc1,SN-1
    EQ-2,"Chaise ""confort""",FURN,2 500.5,31/01/2024,20,HQ,
    EQ-3,Portable,NOPE,1800,01/01/2026,1,HQ,
    EQ-4,Écran,IT,99.999,32/01/2026,,HQ,
    EQ-5,Clavier,IT-LAP,49.90,02/01/2026,3,HQ,sn-1
    EQ-6,Souris

`validate` → `records` 6, `valid` 2, `invalid` 4, erreurs : enr. 3 `inventory:NOT_FOUND` (catégorie
`NOPE`) ; enr. 4 `invalid_money` (`cost`, `"99.999"`) puis `invalid_date` (`acquired`,
`"32/01/2026"`) ; enr. 5 `inventory:CONFLICT` (numéro `sn-1` déjà pris par EQ-1 dans le même
passage) ; enr. 6 `column_count` (valeur `"2"`). Après `apply` partiel, EQ-1 coûte 1 200 000 c et
EQ-2 (nom `Chaise "confort"`) 250 050 c.

### 8.11 `imports.errors`

Arguments : `org` ; `import_id` ; `offset` (opt., défaut 0) : entier 0 à 1 000 000 ; `limit` (opt.,
défaut 100) : entier 1 à 500 ; `format` (opt., défaut `"json"`) : `"json"` | `"csv"`.

Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND` ; 3. `FAILED_PRECONDITION` : l'import n'a aucun
rapport (jamais validé).

Sélection : les entrées d'erreur du dernier rapport d'index `offset` à `offset + limit − 1` (vide si
`offset >= total`). `next_offset` = `offset + limit` si cette valeur est `< total`, sinon `null`.

Réponse JSON : `{ "ok": true, "import_id", "kind", "total", "offset", "next_offset", "errors":
[entrées] }`. Réponse CSV : mêmes clés, avec `"csv"` à la place de `"errors"`.

**Format CSV** : séparateur `,`, chaque ligne terminée par CRLF (y compris la dernière) ; première
ligne l'en-tête fixe `record,line,column,field,code,value` (même sans entrée) ; puis une ligne par
entrée, champs dans cet ordre ; nombres en décimal ; `null` → champ vide ; un champ contenant `,`,
`"`, CR ou LF est entouré de `"` et ses `"` sont doublés ; aucun autre champ n'est entouré.

Exemple (rapport d'application d'IMP-1, `format: "csv"`) :

    {"ok":true,"import_id":"IMP-1","kind":"apply","total":3,"offset":0,"next_offset":null,
     "csv":"record,line,column,field,code,value\r\n4,5,#5,useful_life_months,invalid_integer,abc\r\n4,5,Libellé,name,missing_value,\r\n5,6,,,inventory:ALREADY_EXISTS,\r\n"}

### 8.12 `imports.cancel`

Arguments : `org` ; `import_id`.

Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND` ; 3. `FAILED_PRECONDITION` : statut `applied`
ou `cancelled`.

Effet : statut `cancelled` (le rapport et les enregistrements restent lisibles par `get_import`,
`preview` et `errors`). Réponse : `{ "ok": true, "import_id", "status": "cancelled" }`.

## 9. Tableau des codes d'erreur

| Opération | Codes possibles |
|---|---|
| `create_mapping` | INVALID_ARGUMENT, ALREADY_EXISTS, FAILED_PRECONDITION, RESOURCE_EXHAUSTED |
| `get_mapping` | INVALID_ARGUMENT, NOT_FOUND |
| `list_mappings` | INVALID_ARGUMENT |
| `delete_mapping` | INVALID_ARGUMENT, NOT_FOUND, CONFLICT |
| `upload` | INVALID_ARGUMENT, ALREADY_EXISTS, RESOURCE_EXHAUSTED |
| `get_import` | INVALID_ARGUMENT, NOT_FOUND |
| `list_imports` | INVALID_ARGUMENT |
| `preview` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION |
| `validate` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION |
| `apply` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION |
| `errors` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION |
| `cancel` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION |

## 10. Invariants

- `validate` n'a jamais d'effet sur `inventory` ; un `apply` atomique `rejected` non plus.
- Pour un import `applied` en mode `atomic`, toutes les lignes ont été appliquées.
- Le rapport d'un passage dépend seulement de l'état d'`inventory` au début du passage, du fichier,
  du profil et de `at` : deux validations successives sans changement intermédiaire donnent le même
  rapport.
- Les mouvements créés par un import portent tous l'instant `at` de la requête `apply`, et des
  numéros consécutifs dans l'ordre des enregistrements (s'il n'y a pas d'autre écriture
  intercalée, ce qui est le cas : les opérations sont traitées une à une).
