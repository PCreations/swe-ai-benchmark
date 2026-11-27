# Module `inventory` — équipements, stock, maintenance, amortissement

## 1. Objet

Le module `inventory` tient le registre des équipements d'une organisation : leur classement en
catégories hiérarchiques, leurs quantités par emplacement (mouvements de stock), leur maintenance
planifiée et leur amortissement comptable (linéaire ou dégressif). Il calcule la valeur comptable
d'un équipement à n'importe quelle date et la valorisation d'un parc.

Il ne dépend d'aucun autre module. Deux autres modules lisent ou écrivent par son intermédiaire :
`imports` (création en masse de catégories, d'équipements et de mouvements) et `reports`
(lectures de valorisation et de mouvements). Le contrat de ces accès est en §9.

Le module expose 15 opérations, toutes nommées `inventory.<verbe>`. Il ne connaît aucune notion
de la plateforme de réservation : tout est rattaché à une organisation désignée par l'argument
`org`.

## 2. Conventions communes

### 2.1 Requêtes, réponses, horloge

- Une requête porte `op`, `args` et `at` (`'AAAA-MM-JJTHH:MM:SSZ'`, UTC). `at` est la seule
  horloge : aucune opération ne lit l'horloge du système. On note **`today`** les 10 premiers
  caractères de `at` (la date `AAAA-MM-JJ` de la requête).
- Succès : `{ "ok": true, ... }`. Échec : `{ "ok": false, "error": "<CODE>" }`, sans aucun autre
  champ et **sans aucun effet**.
- Les contrôles de chaque opération sont listés dans leur ordre : le premier qui échoue donne la
  réponse. « INVALID_ARGUMENT » est toujours contrôlé en premier, pour tous les arguments à la fois
  (l'ordre entre arguments ne change pas la réponse, puisque le code est le même).
- Une réponse est comparée comme une valeur JSON : l'ordre des clés est indifférent, l'ordre des
  listes est significatif, une clé à `null` n'est pas une clé absente. Toutes les clés décrites
  sont toujours présentes (avec `null` quand c'est dit).

### 2.2 Forme des arguments (INVALID_ARGUMENT)

`args` doit être un objet JSON. Donnent `INVALID_ARGUMENT` :
- un champ inconnu (non listé pour l'opération) ;
- un champ requis absent ;
- un champ de mauvais type ou hors bornes ;
- `null` pour un champ, sauf là où `null` est explicitement permis (seulement `serial` de
  `update_item`).

Un champ optionnel absent prend sa valeur par défaut. Les entiers sont des nombres JSON entiers
(`3.0` est accepté par JSON comme 3 ; `3.5`, `"3"` et `true` sont refusés).

### 2.3 Types de valeurs

| Nom | Règle |
|---|---|
| `org` | chaîne de 1 à 32 caractères parmi `A-Z a-z 0-9 _ -`. Sensible à la casse. |
| identifiant (`category_id`, `item_id`, `plan_id`) | même règle que `org` : 1 à 32 caractères `[A-Za-z0-9_-]`, sensible à la casse, comparé tel quel. |
| emplacement (`location`, `to_location`) | chaîne de 1 à 16 caractères `[A-Za-z0-9_-]`. **Normalisé** : les lettres ASCII `a-z` sont mises en majuscules (`"dc1"` devient `"DC1"`). Toutes les sorties portent la forme normalisée. |
| numéro de série (`serial`) | chaîne de 1 à 40 caractères parmi `A-Z a-z 0-9 . _ / -`. Conservé tel quel ; l'unicité se juge sur la forme mise en majuscules ASCII (`sn-001` et `SN-001` sont le même numéro). |
| texte (`name`, `label`, `note`) | voir §2.4. |
| date | `'AAAA-MM-JJ'`, date réelle du calendrier grégorien, année 2000 à 2099. `2026-02-29` est refusé. |
| instant | `'AAAA-MM-JJTHH:MM:SSZ'` dont la partie date est une date valide (règle ci-dessus). Les instants se comparent comme chaînes. |
| montant | entier de centimes (`*_cents`). Bornes données par champ. |
| quantité | entier d'unités. |

### 2.4 Normalisation des textes

Un texte reçu est transformé ainsi, dans cet ordre :
1. normalisation Unicode **NFC** ;
2. chaque tabulation (U+0009), saut de ligne (U+000A) et retour chariot (U+000D) devient une espace
   (U+0020) ;
3. si le texte contient encore un caractère de contrôle (U+0000 à U+001F, ou U+007F) :
   `INVALID_ARGUMENT` ;
4. toute suite de plusieurs espaces U+0020 devient une seule espace ; les espaces en tête et en
   fin sont retirées (seule U+0020 est concernée : une espace insécable est conservée) ;
5. la longueur, comptée en **points de code**, doit être entre 1 et la borne du champ ; sinon
   `INVALID_ARGUMENT`.

Le texte stocké et renvoyé est le résultat de cette normalisation. Exemple : `"  Informatique  "`
devient `"Informatique"` ; `"inventaire\tannuel"` devient `"inventaire annuel"`.

La **clé de nom** d'un texte normalisé est ce texte où seules les lettres ASCII `A-Z` sont mises en
minuscules (`"Révision"` → `"révision"`, `"ÉTÉ"` → `"Été"` : les lettres non ASCII ne changent pas).
Elle sert aux contrôles d'unicité de nom et au tri des catégories.

### 2.5 Tris et comparaisons

Toutes les comparaisons de chaînes se font **par points de code** (ordre binaire), sans
dépendance à la locale. Les dates `AAAA-MM-JJ` et les instants se comparent comme chaînes (leur
format fixe rend cet ordre chronologique).

### 2.6 Arithmétique des dates

- **Différence en jours** `jours(d1, d2)` : nombre de jours du calendrier grégorien de `d2` à `d1`
  (`jours("2026-01-11", "2026-01-01") = 10`).
- **Ajout de jours** `d + n` : date située `n` jours après `d` (le résultat peut dépasser 2099).
- **Ajout de mois** `ajout_mois(d, n)` : même jour du mois `n` mois plus tard ; si ce jour n'existe
  pas dans le mois d'arrivée, on prend le dernier jour de ce mois.
  `ajout_mois("2024-01-31", 1) = "2024-02-29"`, `ajout_mois("2025-01-31", 1) = "2025-02-28"`,
  `ajout_mois("2025-03-15", 12) = "2026-03-15"`.
- **Mois écoulés** `mois(d0, d)` : si `d <= d0`, 0 ; sinon le plus grand entier `m` tel que
  `ajout_mois(d0, m) <= d`. Calcul : `m = (année(d) − année(d0)) × 12 + (mois(d) − mois(d0))`,
  puis `m − 1` si `ajout_mois(d0, m) > d`.
  Exemples : `mois("2025-03-15", "2026-06-30") = 15` ; `mois("2024-01-31", "2026-01-10") = 23` ;
  `mois("2024-01-31", "2024-02-29") = 1`.

### 2.7 Organisations

Une organisation existe implicitement dès qu'on lui crée quelque chose. Une organisation inconnue
se comporte comme une organisation vide (les listes sont vides, les lectures d'un élément donnent
`NOT_FOUND`). Les données de deux organisations sont totalement séparées : un même identifiant peut
exister dans deux organisations sans rapport.

## 3. Modèle de données

### 3.1 Catégorie

| Champ | Type | Règle |
|---|---|---|
| `category_id` | identifiant | unique dans l'organisation |
| `name` | texte ≤ 80 | unique parmi les catégories de même parent (par clé de nom) |
| `parent_id` | identifiant ou `null` | `null` pour une catégorie racine |
| `depth` | entier 1 à 3 | 1 pour une racine, profondeur du parent + 1 sinon |
| `method` | `"linear"` \| `"declining"` \| `"none"` | méthode d'amortissement par défaut des équipements créés dans la catégorie |
| `useful_life_months` | entier 1 à 600 | durée d'amortissement par défaut, en mois |

Une catégorie n'est jamais supprimée ni modifiée. La profondeur maximale est 3.

**Combinaison valide méthode/durée** : si `method = "declining"`, `useful_life_months` doit être un
multiple de 12 et au moins 36 (le dégressif se calcule par années entières, sur 3 ans au moins).
Les méthodes `linear` et `none` acceptent toute durée de 1 à 600.

### 3.2 Équipement

| Champ | Type | Règle |
|---|---|---|
| `item_id` | identifiant | unique dans l'organisation (y compris équipements sortis) |
| `name` | texte ≤ 120 | |
| `category_id` | identifiant | catégorie existante ; modifiable |
| `serial` | numéro de série ou `null` | unique dans l'organisation (majuscules ASCII), y compris parmi les équipements sortis |
| `status` | `"active"` \| `"in_maintenance"` \| `"retired"` | voir §3.5 |
| `cost_cents` | entier 0 à 10 000 000 000 | coût d'acquisition (du lot entier) |
| `salvage_cents` | entier 0 à `cost_cents` | valeur résiduelle |
| `in_service_date` | date | date de mise en service, départ de l'amortissement |
| `method`, `useful_life_months` | | méthode et durée **effectives**, figées à la création (§5.1) |
| `stock` | quantités par emplacement | entiers ≥ 0 ; total ≤ 1 000 000 |
| `maintenance_cost_cents` | entier | somme des coûts de maintenance réalisée |
| `created_at` | instant | `at` de la création |

`method`, `useful_life_months`, `cost_cents`, `salvage_cents` et `in_service_date` ne changent
jamais après la création. Changer la catégorie d'un équipement ne change pas sa méthode.

**Vue équipement** (objet `item` des réponses) — exactement ces clés :

    { "item_id", "name", "category_id", "serial" (chaîne ou null), "status",
      "cost_cents", "salvage_cents", "in_service_date", "method", "useful_life_months",
      "quantity" (total de toutes les quantités), "stock": [ { "location", "quantity" } ],
      "maintenance_cost_cents", "created_at" }

`stock` ne liste que les emplacements de quantité strictement positive, triés par `location`
(points de code). `quantity` est la somme des quantités de `stock` (0 si `stock` est vide).

### 3.3 Mouvement

Chaque changement de quantité est un mouvement, jamais modifié ni supprimé.

| Champ | Type | Sens |
|---|---|---|
| `movement_id` | `"MV-"` + numéro | numéro séquentiel par organisation, à partir de 1, sur 6 chiffres au moins avec zéros en tête (`MV-000001`, …, `MV-999999`, `MV-1000000`) |
| `item_id` | identifiant | |
| `kind` | `"initial"` \| `"receipt"` \| `"issue"` \| `"transfer"` \| `"adjustment"` \| `"disposal"` | |
| `location` | emplacement | emplacement concerné (source pour un transfert) |
| `to_location` | emplacement ou `null` | destination d'un transfert ; `null` pour les autres genres |
| `quantity` | entier | voir tableau ci-dessous |
| `delta` | entier signé | variation de la quantité **totale** de l'équipement |
| `at` | instant | `at` de la requête qui l'a produit |
| `note` | texte ou `null` | |

| `kind` | produit par | `quantity` | `delta` |
|---|---|---|---|
| `initial` | `create_item` avec quantité > 0 | quantité initiale q | +q |
| `receipt` | `record_movement` | q entrée | +q |
| `issue` | `record_movement` | q sortie | −q |
| `transfer` | `record_movement` | q déplacée | 0 |
| `adjustment` | `record_movement` | quantité **comptée** c | c − quantité avant à l'emplacement |
| `disposal` | `dispose_item`, un par emplacement | quantité retirée | −quantité retirée |

La numérotation est commune à tous les équipements d'une organisation et suit l'ordre de
traitement des requêtes ; l'ordre des numéros est donc l'ordre chronologique.

### 3.4 Plan de maintenance

| Champ | Type | Règle |
|---|---|---|
| `plan_id` | identifiant | unique dans l'organisation |
| `item_id` | identifiant | équipement concerné |
| `label` | texte ≤ 80 | unique (clé de nom) parmi les plans **actifs** du même équipement |
| `interval_days` | entier 1 à 3650 | périodicité |
| `next_due` | date | prochaine échéance |
| `last_done` | date ou `null` | dernière réalisation |
| `done_count` | entier | nombre de réalisations |
| `total_cost_cents` | entier | somme des coûts des réalisations |
| `active` | booléen | `false` dès que l'équipement est sorti |

**Vue plan** : exactement ces neuf clés.

### 3.5 Cycle de vie d'un équipement

    active ──start_maintenance──▶ in_maintenance ──complete_maintenance──▶ active
    active ──dispose_item──▶ retired   (état final)

- Un équipement `in_maintenance` porte une **séance** `{ "plan_id" (ou null), "started_at" }`.
- Un équipement `in_maintenance` ne peut pas être sorti (il faut d'abord terminer la maintenance)
  et n'accepte ni sortie (`issue`) ni transfert ; il accepte entrées et ajustements.
- Un équipement `retired` n'accepte plus aucun mouvement, plan, maintenance ni modification. Il
  reste lisible et compte toujours pour l'unicité de `item_id` et de `serial`.

## 4. Amortissement

Base amortissable : `B = cost_cents − salvage_cents`. Durée `L = useful_life_months`. On note
`A(m)` l'amortissement cumulé après `m` mois entiers écoulés depuis `in_service_date`.

Pour toutes les méthodes : `A(m) = 0` si `m <= 0` ou si `B = 0` ; `A(m) = B` si `m >= L`
(sauf `none`).

### 4.1 `none`

`A(m) = 0` pour tout `m`. La valeur comptable reste `cost_cents`.

### 4.2 Linéaire (`linear`)

`A(m) = floor(B × m / L)` pour `0 < m < L` (division entière par défaut, sur des entiers exacts).

### 4.3 Dégressif (`declining`)

`L` est un multiple de 12, `n = L / 12` années (n ≥ 3).

- **Coefficient** (en centièmes) : 125 si n ≤ 4 ; 175 si n = 5 ou 6 ; 225 si n ≥ 7.
- **Taux** en points de base : `rate_bp = floor(coef × 100 / n)`.
  (n = 3 : 4166 ; n = 4 : 3125 ; n = 5 : 3500 ; n = 6 : 2916 ; n = 10 : 2250.)
- **Annuités** `D_1 … D_n`, calculées dans l'ordre avec `R_1 = B` et `R_{k+1} = R_k − D_k` :
  - pour k < n : `D_k = min(R_k, max(floor(R_k × rate_bp / 10000), floor(R_k / (n − k + 1))))`
    (le second terme est la bascule vers le linéaire sur la durée restante) ;
  - `D_n = R_n` (la dernière année solde la base).
- **Cumul en cours d'année** : pour `0 < m < L`, avec `k = floor(m / 12)` années pleines et
  `j = m mod 12` mois de l'année en cours :
  `A(m) = D_1 + … + D_k + floor(D_{k+1} × j / 12)`.

Exemple (équipement à 1 200 000 c, résiduel 0, dégressif 60 mois, `rate_bp` 3500) :
annuités 420 000, 273 000, 177 450, 164 775, 164 775 (bascule au linéaire en année 4, car
`floor(329 550 / 2) = 164 775 > floor(329 550 × 0,35) = 115 342`). Après 15 mois :
`A = 420 000 + floor(273 000 × 3 / 12) = 488 250`.

### 4.4 Valeur à une date

Pour un équipement et une date `as_of` :
- la **date de calcul** `d` est la date de sortie si l'équipement est `retired` et que
  `as_of >= date de sortie` ; sinon `d = as_of` ;
- `months_elapsed = mois(in_service_date, d)` (donc 0 si `d` précède la mise en service) ;
- `accumulated_cents = A(months_elapsed)` ;
- `book_value_cents = 0` si l'équipement est `retired` et `as_of >= date de sortie` ; sinon
  `cost_cents − accumulated_cents`.

L'objet **valorisation** est `{ "as_of", "months_elapsed", "accumulated_cents", "book_value_cents" }`.

### 4.5 Inclusion dans une valorisation de parc

Un équipement est **compté à la date `as_of`** si `in_service_date <= as_of` et s'il n'est pas
(`retired` avec date de sortie `<= as_of`). Cette règle sert à `valuation` et aux lectures de §9.

## 5. Opérations

Toutes les opérations exigent `org`. Dans les listes d'arguments, « opt. » signale un argument
optionnel ; sa valeur par défaut suit.

### 5.1 `inventory.create_category`

Arguments :
- `org` ; `category_id` : identifiant ; `name` : texte ≤ 80 ;
- `parent_id` (opt.) : identifiant d'une catégorie existante ;
- `method` (opt., défaut `"linear"`) : `"linear"` | `"declining"` | `"none"` ;
- `useful_life_months` (opt., défaut 60) : entier 1 à 600.

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT` : forme (§2.2) ; ou combinaison méthode/durée invalide (§3.1), les défauts
   étant appliqués (ex. `method: "declining"` sans durée → durée 60 → valide ;
   `method: "declining", useful_life_months: 30` → invalide).
2. `ALREADY_EXISTS` : `category_id` existe déjà dans l'organisation.
3. `NOT_FOUND` : `parent_id` donné et inconnu.
4. `FAILED_PRECONDITION` : le parent a déjà la profondeur 3.
5. `CONFLICT` : une catégorie de même parent (ou une autre racine, si `parent_id` est absent) a la
   même clé de nom.

Effet : crée la catégorie. Réponse : `{ "ok": true, "category": <vue catégorie> }`, où la vue
catégorie est `{ "category_id", "name", "parent_id", "depth", "method", "useful_life_months",
"item_count" }` ; `item_count` est le nombre d'équipements (tous statuts) dont c'est la catégorie
**directe** (0 à la création).

Exemple :

    → {"op":"inventory.create_category","at":"2026-01-05T09:00:00Z",
       "args":{"org":"acme","category_id":"IT","name":"  Informatique  ","method":"declining","useful_life_months":60}}
    ← {"ok":true,"category":{"category_id":"IT","name":"Informatique","parent_id":null,"depth":1,
       "method":"declining","useful_life_months":60,"item_count":0}}

Puis, dans la même organisation, `{"category_id":"X","name":"informatique"}` donne
`{"ok":false,"error":"CONFLICT"}` (même clé de nom parmi les racines).

### 5.2 `inventory.list_categories`

Arguments : `org`.

Contrôles : 1. `INVALID_ARGUMENT`.

Réponse : `{ "ok": true, "categories": [<vue catégorie>, …] }`, toutes les catégories de
l'organisation, dans l'**ordre préfixe de l'arbre** : chaque catégorie est suivie de ses
sous-catégories (récursivement) avant sa sœur suivante ; les sœurs (et les racines) sont triées
par clé de nom, puis par `category_id` (points de code).

Exemple (racines « Informatique » [IT] > « Portables » [IT-LAP] > « Portables x » [IT-LAP2], et
« Mobilier » [FURN]) : ordre `IT`, `IT-LAP`, `IT-LAP2`, `FURN` (« informatique » < « mobilier »).

### 5.3 `inventory.create_item`

Arguments :
- `org` ; `item_id` : identifiant ; `name` : texte ≤ 120 ; `category_id` : identifiant ;
- `cost_cents` : entier 0 à 10 000 000 000 ;
- `salvage_cents` (opt., défaut 0) : entier 0 à 10 000 000 000, et `<= cost_cents` ;
- `in_service_date` : date (passée ou future : aucune borne par rapport à `today`) ;
- `method` (opt.) ; `useful_life_months` (opt., 1 à 600) : à défaut, ceux de la catégorie ;
- `quantity` (opt., défaut 1) : entier 0 à 1 000 000 ;
- `location` : emplacement de la quantité initiale (requis même si `quantity` vaut 0) ;
- `serial` (opt.) : numéro de série.

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT` : forme ; `salvage_cents > cost_cents` ; `method` **et**
   `useful_life_months` tous deux fournis et formant une combinaison invalide (§3.1).
2. `ALREADY_EXISTS` : `item_id` existe déjà (quel que soit son statut).
3. `NOT_FOUND` : `category_id` inconnu.
4. `CONFLICT` : `serial` fourni et déjà porté par un autre équipement de l'organisation
   (comparaison en majuscules ASCII).
5. `FAILED_PRECONDITION` : la combinaison **effective** (méthode fournie sinon celle de la
   catégorie ; durée fournie sinon celle de la catégorie) est invalide. Ex. : catégorie
   `linear`/30 mois et `method: "declining"` sans durée.

Effets : crée l'équipement, statut `active`, `created_at = at`, `maintenance_cost_cents = 0`. Si
`quantity > 0` : stock `{location: quantity}` et un mouvement `initial` (numéro suivant de
l'organisation, `note: null`). Si `quantity = 0` : stock vide, aucun mouvement.

Réponse : `{ "ok": true, "item": <vue équipement> }`.

Exemple :

    → {"op":"inventory.create_item","at":"2026-01-10T10:00:00Z","args":{"org":"acme","item_id":"EQ-1",
       "name":"Serveur R740","category_id":"IT","cost_cents":1200000,"salvage_cents":0,
       "in_service_date":"2025-03-15","location":"dc1","serial":"SN-001"}}
    ← {"ok":true,"item":{"item_id":"EQ-1","name":"Serveur R740","category_id":"IT","serial":"SN-001",
       "status":"active","cost_cents":1200000,"salvage_cents":0,"in_service_date":"2025-03-15",
       "method":"declining","useful_life_months":60,"quantity":1,
       "stock":[{"location":"DC1","quantity":1}],"maintenance_cost_cents":0,
       "created_at":"2026-01-10T10:00:00Z"}}

(le mouvement `MV-000001`, `initial`, `DC1`, quantité 1, est créé.) Un second équipement de la même
organisation avec `"serial":"sn-001"` donne `CONFLICT`.

### 5.4 `inventory.get_item`

Arguments : `org` ; `item_id` ; `as_of` (opt., défaut `today`) : date.

Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND` : équipement inconnu.

Réponse :

    { "ok": true, "item": <vue équipement>, "valuation": <valorisation à as_of (§4.4)>,
      "maintenance": { "plan_id", "started_at" } ou null,
      "disposal": { "date", "proceeds_cents", "book_value_cents", "gain_cents" } ou null }

`maintenance` est la séance en cours (non `null` seulement si `in_maintenance`). `disposal` n'est
non `null` que pour un équipement `retired` (§5.15).

Exemple (EQ-1 ci-dessus, aucune autre opération sur lui) : `as_of: "2026-06-30"` donne
`"valuation":{"as_of":"2026-06-30","months_elapsed":15,"accumulated_cents":488250,"book_value_cents":711750}`.

### 5.5 `inventory.update_item`

Arguments : `org` ; `item_id` ; au moins un de : `name` (texte ≤ 120), `category_id`
(identifiant), `serial` (numéro de série, ou `null` pour l'effacer).

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT` : forme ; aucun des trois champs modifiables présent.
2. `NOT_FOUND` : équipement inconnu.
3. `NOT_FOUND` : `category_id` fourni et inconnu.
4. `FAILED_PRECONDITION` : équipement `retired`.
5. `CONFLICT` : `serial` (non `null`) déjà porté par un **autre** équipement (majuscules ASCII).
   Redonner à un équipement son propre numéro n'est pas un conflit.

Effets : remplace les champs fournis ; `method` et `useful_life_months` ne changent pas.
Réponse : `{ "ok": true, "item": <vue équipement> }`.

### 5.6 `inventory.list_items`

Arguments :
- `org` ;
- `category_id` (opt.) : ne garder que les équipements de cette catégorie **ou d'une de ses
  descendantes** ;
- `status` (opt.) : `"active"` | `"in_maintenance"` | `"retired"` ;
- `location` (opt.) : ne garder que les équipements de quantité > 0 à cet emplacement (normalisé) ;
- `limit` (opt., défaut 20) : entier 1 à 100 ;
- `cursor` (opt.) : identifiant (même règle que `item_id`).

Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND` : `category_id` fourni et inconnu.

Tri : `item_id` croissant (points de code). **Pagination** : on garde les équipements filtrés
dont `item_id > cursor` (strictement, si `cursor` est fourni ; il n'a pas à désigner un équipement
existant), puis les `limit` premiers. `next_cursor` est l'`item_id` du dernier renvoyé s'il reste
au moins un équipement filtré après lui, sinon `null`.

Réponse : `{ "ok": true, "items": [ { "item_id", "name", "category_id", "status", "quantity",
"cost_cents" } ], "next_cursor" }`.

### 5.7 `inventory.record_movement`

Arguments :
- `org` ; `item_id` ;
- `kind` : `"receipt"` | `"issue"` | `"transfer"` | `"adjustment"` (les genres `initial` et
  `disposal` ne sont produits que par le module) ;
- `quantity` : entier 1 à 1 000 000 ; pour `adjustment`, 0 à 1 000 000 (quantité comptée) ;
- `location` : emplacement (lieu d'entrée, de sortie, source du transfert, ou lieu compté) ;
- `to_location` : emplacement, **requis** pour `transfer` et **interdit** pour les autres genres ;
- `note` (opt.) : texte ≤ 200.

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT` : forme ; `to_location` absent pour un transfert ou présent pour un autre
   genre ; `to_location` égal à `location` après normalisation.
2. `NOT_FOUND` : équipement inconnu.
3. `FAILED_PRECONDITION` : équipement `retired`.
4. `FAILED_PRECONDITION` : équipement `in_maintenance` et genre `issue` ou `transfer`.
5. `OUT_OF_RANGE` : `issue` ou `transfer` dont la quantité dépasse la quantité à `location`.
6. `OUT_OF_RANGE` : `receipt` qui porterait le total au-delà de 1 000 000 ; `adjustment` tel que
   (total − quantité à `location` + quantité comptée) > 1 000 000.

Effets :
- `receipt` : stock[`location`] += q ; `issue` : −= q ;
- `transfer` : stock[`location`] −= q, stock[`to_location`] += q ;
- `adjustment` : stock[`location`] = q (un ajustement sans écart, delta 0, est enregistré) ;
- un emplacement tombé à 0 disparaît du stock ;
- enregistre le mouvement (numéro suivant, `at`, `note` normalisée ou `null`).

Réponse : `{ "ok": true, "movement": <mouvement>, "quantity": <total après>, "stock": <stock
après, comme dans la vue équipement> }`. Le mouvement est l'objet aux neuf clés de §3.3.

Exemple (EQ-2 : 20 unités à `HQ` ; l'organisation compte déjà trois mouvements) :

    → {"op":"inventory.record_movement","at":"2026-01-11T08:00:00Z","args":{"org":"acme","item_id":"EQ-2",
       "kind":"transfer","quantity":5,"location":"HQ","to_location":"annex"}}
    ← {"ok":true,"movement":{"movement_id":"MV-000004","item_id":"EQ-2","kind":"transfer","location":"HQ",
       "to_location":"ANNEX","quantity":5,"delta":0,"at":"2026-01-11T08:00:00Z","note":null},
       "quantity":20,"stock":[{"location":"ANNEX","quantity":5},{"location":"HQ","quantity":15}]}

Ensuite `issue` de 16 à `HQ` → `OUT_OF_RANGE` ; `adjustment` à `"hq"`, quantité 14, note
`"inventaire\tannuel"` → mouvement `MV-000005`, `quantity` 14, `delta` −1, `note`
`"inventaire annuel"`, total 19.

### 5.8 `inventory.list_movements`

Arguments (tous optionnels sauf `org`) :
- `item_id` : identifiant ; `kind` : un des six genres de §3.3 ;
- `location` : emplacement ; retient les mouvements dont `location` **ou** `to_location` est égal ;
- `from`, `to` : instants ; retient `from <= at < to` ; `from > to` → `INVALID_ARGUMENT`
  (`from = to` est permis et ne retient rien) ;
- `limit` (défaut 50) : entier 1 à 200 ;
- `cursor` : chaîne de la forme `MV-` suivie d'au moins 6 chiffres.

Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND` : `item_id` fourni et inconnu.

Tri : numéro de mouvement croissant. Pagination : mouvements filtrés dont le numéro est
strictement supérieur à celui du curseur (comparaison **numérique** des chiffres), puis les
`limit` premiers ; `next_cursor` = `movement_id` du dernier renvoyé s'il en reste après lui,
sinon `null`.

Réponse : `{ "ok": true, "movements": [<mouvement>, …], "next_cursor" }`.

### 5.9 `inventory.schedule_maintenance`

Arguments : `org` ; `plan_id` : identifiant ; `item_id` ; `label` : texte ≤ 80 ;
`interval_days` : entier 1 à 3650 ; `first_due` (opt.) : date, défaut `today + interval_days`.

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT`.
2. `ALREADY_EXISTS` : `plan_id` existe déjà dans l'organisation (même inactif).
3. `NOT_FOUND` : équipement inconnu.
4. `FAILED_PRECONDITION` : équipement `retired`.
5. `CONFLICT` : un plan actif du même équipement a la même clé de nom de `label`.

Effet : crée le plan (`next_due = first_due`, `last_done = null`, compteurs à 0, `active = true`).
Réponse : `{ "ok": true, "plan": <vue plan> }`.

### 5.10 `inventory.start_maintenance`

Arguments : `org` ; `item_id` ; `plan_id` (opt.) : plan de cet équipement (maintenance planifiée) ;
absent : maintenance hors plan (corrective).

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT`.
2. `NOT_FOUND` : équipement inconnu.
3. `NOT_FOUND` : `plan_id` fourni et inconnu, ou plan d'un autre équipement.
4. `FAILED_PRECONDITION` : statut différent de `active`.

Effets : statut `in_maintenance`, séance `{plan_id (ou null), started_at: at}`.
Réponse : `{ "ok": true, "item_id", "status": "in_maintenance", "plan_id" (ou null), "started_at" }`.

### 5.11 `inventory.complete_maintenance`

Arguments : `org` ; `item_id` ; `cost_cents` : entier 0 à 1 000 000 000 ; `done_date` (opt.,
défaut `today`) : date.

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT`.
2. `NOT_FOUND` : équipement inconnu.
3. `FAILED_PRECONDITION` : statut différent de `in_maintenance`.
4. `OUT_OF_RANGE` : `done_date` antérieure à la date (10 premiers caractères) de `started_at`, ou
   postérieure à `today`.

Effets : si la séance a un plan : `last_done = done_date`, `next_due = done_date + interval_days`,
`done_count += 1`, `total_cost_cents += cost_cents`. Dans tous les cas : `maintenance_cost_cents`
de l'équipement `+= cost_cents`, statut `active`, séance effacée.

Réponse : `{ "ok": true, "item_id", "status": "active", "plan_id" (ou null), "done_date",
"cost_cents", "next_due" (nouvelle échéance du plan, ou null hors plan), "maintenance_cost_cents"
(cumul après) }`.

Exemple : séance ouverte le `2026-01-12T08:00:00Z` sur le plan `MP-1` (90 jours) ; le
`2026-01-13T08:00:00Z`, `{"cost_cents":15000,"done_date":"2026-01-11"}` → `OUT_OF_RANGE` ; puis
`{"cost_cents":15000}` →

    {"ok":true,"item_id":"EQ-1","status":"active","plan_id":"MP-1","done_date":"2026-01-13",
     "cost_cents":15000,"next_due":"2026-04-13","maintenance_cost_cents":15000}

### 5.12 `inventory.list_due_maintenance`

Arguments : `org` ; `as_of` (opt., défaut `today`) : date ; `horizon_days` (opt., défaut 0) :
entier 0 à 365 ; `item_id` (opt.).

Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND` : `item_id` fourni et inconnu.

Sélection : plans **actifs** (de l'équipement `item_id` s'il est fourni) dont
`next_due <= until`, où `until = as_of + horizon_days`. Tri : `next_due` croissant, puis
`item_id`, puis `plan_id`.

Réponse : `{ "ok": true, "as_of", "until", "plans": [ { "plan_id", "item_id", "label",
"next_due", "days_overdue", "state", "item_status" } ] }` où `days_overdue = jours(as_of,
next_due)` (négatif si l'échéance est future), `state` vaut `"overdue"` si `days_overdue > 0`,
`"due"` s'il vaut 0, `"upcoming"` sinon, et `item_status` est le statut actuel de l'équipement.

Exemple (`at` 2026-01-11 ; MP-1 dû le 2026-01-01, MP-2 dû le 2026-02-10), `horizon_days: 30` :

    {"ok":true,"as_of":"2026-01-11","until":"2026-02-10","plans":[
      {"plan_id":"MP-1","item_id":"EQ-1","label":"Révision","next_due":"2026-01-01","days_overdue":10,"state":"overdue","item_status":"active"},
      {"plan_id":"MP-2","item_id":"EQ-2","label":"Nettoyage","next_due":"2026-02-10","days_overdue":-30,"state":"upcoming","item_status":"active"}]}

### 5.13 `inventory.depreciation_schedule`

Arguments : `org` ; `item_id`.

Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND`.

Tableau d'amortissement théorique (indépendant d'une éventuelle sortie). Pour `none`, `rows` est
vide. Sinon une ligne par année de service `k = 1 … ceil(L / 12)` :
- `start_date = ajout_mois(in_service_date, 12 × (k − 1))` ;
- `months = min(12k, L) − 12(k − 1)` (la dernière année peut être incomplète en linéaire) ;
- `opening_cents = cost_cents − A(12(k − 1))` ; `allowance_cents = A(min(12k, L)) − A(12(k − 1))` ;
  `closing_cents = cost_cents − A(min(12k, L))`.

Réponse : `{ "ok": true, "item_id", "method", "useful_life_months", "rate_bp" (dégressif : §4.3 ;
sinon null), "base_cents" (B), "end_date" (ajout_mois(in_service_date, L)), "rows": [ { "year",
"start_date", "months", "opening_cents", "allowance_cents", "closing_cents" } ] }`.

Exemple (EQ-1) :

    {"ok":true,"item_id":"EQ-1","method":"declining","useful_life_months":60,"rate_bp":3500,
     "base_cents":1200000,"end_date":"2030-03-15","rows":[
      {"year":1,"start_date":"2025-03-15","months":12,"opening_cents":1200000,"allowance_cents":420000,"closing_cents":780000},
      {"year":2,"start_date":"2026-03-15","months":12,"opening_cents":780000,"allowance_cents":273000,"closing_cents":507000},
      {"year":3,"start_date":"2027-03-15","months":12,"opening_cents":507000,"allowance_cents":177450,"closing_cents":329550},
      {"year":4,"start_date":"2028-03-15","months":12,"opening_cents":329550,"allowance_cents":164775,"closing_cents":164775},
      {"year":5,"start_date":"2029-03-15","months":12,"opening_cents":164775,"allowance_cents":164775,"closing_cents":0}]}

Autre exemple : 180 000 c, dégressif 36 mois (`rate_bp` 4166) → annuités 74 988, 52 506, 52 506
(année 2 : `floor(105 012 × 0,4166) = 43 748 < floor(105 012 / 2) = 52 506`).

### 5.14 `inventory.valuation`

Arguments : `org` ; `as_of` (opt., défaut `today`) : date ; `category_id` (opt.) : restreint à
cette catégorie et à ses descendantes.

Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND` : `category_id` fourni et inconnu.

Équipements retenus : ceux comptés à `as_of` (§4.5), triés par `item_id`. Pour chacun, la
valorisation de §4.4.

Réponse :

    { "ok": true, "as_of",
      "items": [ { "item_id", "category_id", "cost_cents", "accumulated_cents", "book_value_cents" } ],
      "by_category": [ { "category_id", "count", "cost_cents", "accumulated_cents", "book_value_cents" } ],
      "totals": { "count", "cost_cents", "accumulated_cents", "book_value_cents" } }

`by_category` regroupe par catégorie **directe** (pas de cumul vers les parents), une entrée par
catégorie ayant au moins un équipement retenu, triées par `category_id`. Sans équipement retenu :
listes vides et totaux à 0.

### 5.15 `inventory.dispose_item`

Arguments : `org` ; `item_id` ; `disposal_date` : date ; `proceeds_cents` (opt., défaut 0) :
entier 0 à 10 000 000 000 (prix de cession).

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT`.
2. `NOT_FOUND`.
3. `FAILED_PRECONDITION` : statut différent de `active` (en maintenance ou déjà sorti).
4. `OUT_OF_RANGE` : `disposal_date < in_service_date` ou `disposal_date > today`.

Effets, dans l'ordre :
1. `book_value_cents` = valeur comptable à `disposal_date` calculée **avant** la sortie (§4.4,
   équipement encore actif) ; `gain_cents = proceeds_cents − book_value_cents` (peut être négatif) ;
2. pour chaque emplacement du stock, dans l'ordre des emplacements, un mouvement `disposal`
   (quantité = quantité présente, delta = −quantité) ; le stock devient vide ;
3. tous les plans de l'équipement passent `active = false` ;
4. statut `retired`, sortie mémorisée `{date, proceeds_cents, book_value_cents, gain_cents}`.

Réponse : `{ "ok": true, "item_id", "status": "retired", "disposal": { "date", "proceeds_cents",
"book_value_cents", "gain_cents" }, "movements": [movement_id, …] }` (ordre de création).

Exemple : EQ-2 (250 000 c, résiduel 10 000, linéaire 120 mois, service `2024-01-31`, 5 unités à
`ANNEX` et 14 à `HQ`), `at` 2026-01-14, `disposal_date` `2026-01-10`, `proceeds_cents` 50 000 :
23 mois écoulés, cumul `floor(240 000 × 23 / 120) = 46 000` →

    {"ok":true,"item_id":"EQ-2","status":"retired","disposal":{"date":"2026-01-10",
     "proceeds_cents":50000,"book_value_cents":204000,"gain_cents":-154000},
     "movements":["MV-000007","MV-000008"]}

## 6. Tableau des codes d'erreur

| Opération | Codes possibles |
|---|---|
| `create_category` | INVALID_ARGUMENT, ALREADY_EXISTS, NOT_FOUND, FAILED_PRECONDITION, CONFLICT |
| `list_categories` | INVALID_ARGUMENT |
| `create_item` | INVALID_ARGUMENT, ALREADY_EXISTS, NOT_FOUND, CONFLICT, FAILED_PRECONDITION |
| `get_item` | INVALID_ARGUMENT, NOT_FOUND |
| `update_item` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION, CONFLICT |
| `list_items` | INVALID_ARGUMENT, NOT_FOUND |
| `record_movement` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION, OUT_OF_RANGE |
| `list_movements` | INVALID_ARGUMENT, NOT_FOUND |
| `schedule_maintenance` | INVALID_ARGUMENT, ALREADY_EXISTS, NOT_FOUND, FAILED_PRECONDITION, CONFLICT |
| `start_maintenance` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION |
| `complete_maintenance` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION, OUT_OF_RANGE |
| `list_due_maintenance` | INVALID_ARGUMENT, NOT_FOUND |
| `depreciation_schedule` | INVALID_ARGUMENT, NOT_FOUND |
| `valuation` | INVALID_ARGUMENT, NOT_FOUND |
| `dispose_item` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION, OUT_OF_RANGE |

## 7. Invariants

- Pour tout équipement, `quantity` (total) = somme des `delta` de ses mouvements.
- Aucun emplacement de stock n'a une quantité négative ; aucun total ne dépasse 1 000 000.
- `0 <= accumulated_cents <= cost_cents − salvage_cents` ; la valeur comptable d'un équipement
  actif ne descend jamais sous `salvage_cents`.
- Le cumul `A(m)` est croissant en `m` ; la somme des `allowance_cents` du tableau vaut
  `base_cents`.
- Les numéros de mouvement d'une organisation sont consécutifs, sans trou.
- Un équipement `retired` a un stock vide et aucun plan actif.
- Un échec n'a aucun effet (pas même la consommation d'un numéro de mouvement).

## 8. Persistance

Tout l'état (catégories, équipements, stock, séance de maintenance, sortie, plans, mouvements, et
le compteur de mouvements de chaque organisation) survit au redémarrage du processus sur le même
`BENCH_DATA_DIR` : après relance, chaque opération répond exactement comme sans relance.

## 9. Accès utilisés par d'autres modules

Les modules qui dépendent d'`inventory` (`depends_on`) l'appellent **dans le même processus**, au
cours de leurs propres opérations. Leur contrat est sémantique : une mise en œuvre est libre de
leur forme technique (appel de fonction, service, dépôt partagé), mais pas de leurs résultats.
Dans la référence, ces accès sont les membres de l'objet `api` de l'instance du module.

### 9.1 Écritures (utilisées par `imports`)

| Accès | Effet et résultat |
|---|---|
| `createCategory(args, at)` | exactement `inventory.create_category` avec ces `args` et cet instant `at` : mêmes contrôles, même ordre, mêmes effets, même réponse (`{ok:true,…}` ou `{ok:false,error}`). |
| `createItem(args, at)` | exactement `inventory.create_item`. |
| `recordMovement(args, at)` | exactement `inventory.record_movement`. |
| `dryRun(fn)` | exécute `fn` (une suite d'écritures ci-dessus) puis rétablit l'état d'`inventory` **exactement** tel qu'avant `fn` (y compris les compteurs de mouvements) ; renvoie le résultat de `fn`. Les écritures faites dans `fn` sont visibles des écritures suivantes de `fn`. |

Ces écritures produisent des mouvements dont `at` est l'instant de la requête de l'appelant.

### 9.2 Lectures (utilisées par `imports` et `reports`)

| Accès | Résultat |
|---|---|
| `listCategories(org)` | la liste `categories` de `inventory.list_categories` (même ordre, même vue). |
| `itemValues(org, as_of, category_id?)` | les équipements comptés à `as_of` (§4.5), restreints à `category_id` et ses descendantes si fourni (catégorie supposée existante), triés par `item_id` ; pour chacun `{ item_id, name, category_id, in_service_date, method, cost_cents, accumulated_cents, book_value_cents }` (§4.4). C'est la base de `inventory.valuation`. |
| `listMovements(org, filtre)` | tous les mouvements de l'organisation (objets de §3.3), par numéro croissant, sans pagination ; `filtre` est un objet dont chaque clé présente restreint : `item_id`, `kind`, `location` (égal à `location` ou `to_location`, forme normalisée), `from` (`at >= from`), `to` (`at < to`). Aucune validation : les valeurs sont supposées bien formées. |
| `getItem(org, item_id, as_of)` | la vue équipement augmentée de la clé `valuation` (§4.4), ou `null` si l'équipement n'existe pas. |

Ces lectures n'ont aucun effet et ne contrôlent pas leurs arguments (l'appelant les a déjà
validés). Une organisation inconnue donne des listes vides.
