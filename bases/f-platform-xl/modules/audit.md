# Module `audit` — journal d'audit chaîné

## 1. Objet

Le module `audit` tient, pour chaque organisation, un **journal d'audit append-only** : chaque
événement (« qui a fait quoi, sur quoi, quand ») reçoit un numéro de séquence et une **empreinte
SHA-256** calculée sur une sérialisation canonique qui inclut l'empreinte de l'événement précédent.
Toute altération d'un événement passé casse la chaîne et se détecte.

Le module offre : l'ajout unitaire ou par lot (idempotent par identifiant d'événement), la lecture
d'un événement, des requêtes filtrées paginées à tri stable, des comptages groupés, des exports
JSONL et CSV, la vérification d'intégrité de la chaîne stockée ou d'une chaîne fournie par
l'appelant, une politique de rétention avec purge par le début de la chaîne, et des gels juridiques
(« legal holds ») qui bloquent la purge.

Le module ne dépend d'aucun autre module (`depends_on: []`). Tout est rattaché à une organisation
(argument `org`) ; chaque organisation a sa propre chaîne, sa propre séquence, sa rétention et ses
gels. Une organisation jamais vue se comporte comme une organisation vide.

Ce document est la seule source : tout comportement observable est fixé ici.

## 2. Conventions générales

### 2.1 Requêtes, réponses, erreurs

Chaque opération reçoit un objet `args` et rend `{ "ok": true, ... }` ou
`{ "ok": false, "error": "<CODE>" }`. Une erreur n'a **aucun effet**. Les contrôles se font dans
l'ordre documenté ; le premier qui échoue donne la réponse.

**Contrôle de forme (toujours en premier, `INVALID_ARGUMENT`)** : `args` est un objet ; champs
requis présents ; aucun champ hors de la liste documentée ; chaque valeur au type, format et bornes
documentés, y compris dans les listes et sous-objets. Un champ optionnel présent à `null` est mal
formé, sauf mention contraire explicite. Toutes les règles dites « forme » ci-dessous appartiennent
à ce premier contrôle.

L'horloge est le champ `at` de la requête (`AAAA-MM-JJTHH:MM:SSZ`, UTC), seule horloge du module.

### 2.2 Formats

| Nom | Règle (forme) |
|---|---|
| `org` | `^[a-z0-9][a-z0-9_-]{0,63}$` |
| `actor` | `^[A-Za-z0-9][A-Za-z0-9._@:-]{0,63}$` (ex. `alice`, `svc:batch`, `a.b@x`) |
| `action` | `^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){0,3}$`, 64 caractères au plus : 1 à 4 **segments** séparés par `.` (ex. `user.login`, `invoice`) |
| `target_type` | `^[a-z][a-z0-9_]{0,31}$` |
| `target_id` | `^[A-Za-z0-9._:/-]{1,64}$` |
| `event_id` | `^[A-Za-z0-9_-]{1,64}$` |
| `hold_id` | `^[A-Za-z0-9_-]{1,40}$` |
| `severity` | `info`, `notice`, `warning`, `critical` (ordre croissant de gravité) |
| instant | `AAAA-MM-JJTHH:MM:SSZ`, date grégorienne valide, année 2000 à 2099, heure 00–23, minutes et secondes 00–59 |
| empreinte | 64 caractères `[0-9a-f]` (minuscules) |
| `seq` | entier 1 à 1 000 000 000 |

Les instants, dans ce format fixe, se comparent comme des chaînes. Toute comparaison de chaînes se
fait par **points de code Unicode**.

### 2.3 `data` : charge utile d'un événement

`data` est un objet **plat** :
- au plus 20 clés, chacune `^[a-z][a-z0-9_]{0,31}$` ;
- chaque valeur est l'une de : `null`, booléen, entier (nombre JSON de valeur entière, dans
  `[-(2^53−1), 2^53−1]`), chaîne ;
- une chaîne doit être bien formée (aucune demi-paire de substitution isolée) ; elle est
  normalisée en **NFC** (aucun autre traitement : ni retrait d'espaces, ni refus des caractères de
  contrôle) puis doit compter au plus 200 points de code ;
- un nombre non entier, un objet ou une liste en valeur → `INVALID_ARGUMENT` (forme) ;
- `-0` est stocké `0`.

`data` est absente → `{}`.

### 2.4 Textes libres

Le seul texte libre est `reason` (gel). Normalisation : chaîne bien formée ; retrait en tête et en
fin de U+0020, U+0009, U+000A, U+000D ; NFC ; refus de tout caractère U+0000–U+001F ou U+007F ;
longueur 0 à 140 points de code. Tout échec → `INVALID_ARGUMENT`.

## 3. Modèle de données

### 3.1 Événement

| Champ | Type | Règle |
|---|---|---|
| `seq` | entier | numéro dans la chaîne de l'organisation : 1, 2, 3… sans trou ni réemploi |
| `at` | instant | `at` de la requête d'ajout |
| `actor`, `action`, `target_type`, `target_id` | chaînes | formats du §2.2 |
| `severity` | chaîne | défaut `info` |
| `event_id` | chaîne ou `null` | clé d'idempotence fournie par l'appelant, `null` si absente |
| `data` | objet | §2.3 |
| `prev_hash` | empreinte | empreinte de l'événement précédent de la chaîne (§4) |
| `hash` | empreinte | empreinte de cet événement (§4) |

Vue rendue d'un événement (« vue événement ») : exactement ces onze champs. L'organisation n'y
figure pas (elle est connue de l'appelant) mais entre dans l'empreinte.

### 3.2 Organisation

| Champ | Initial | Sens |
|---|---|---|
| événements conservés | `[]` | les événements non purgés, par `seq` croissant, contigus |
| `last_seq` | 0 | `seq` du dernier événement ajouté (purgé ou non) |
| `head_hash` | 64 × `0` | empreinte du dernier événement ajouté |
| `purged_through` | 0 | `seq` du dernier événement purgé |
| `anchor_hash` | 64 × `0` | empreinte du dernier événement purgé (« ancre ») |
| `retention_days` | `null` | durée de rétention en jours, ou `null` (pas de purge) |
| `last_at` | `null` | `at` du dernier événement ajouté |
| gels | `{}` | gels juridiques par `hold_id` |

Au plus **10 000** événements conservés par organisation, au plus **20** gels.

### 3.3 Invariants

1. Le journal est **append-only** : aucune opération ne modifie un événement ; seule la purge en
   retire, et seulement par le **début** de la chaîne (les événements conservés sont toujours
   `purged_through + 1 … last_seq`, contigus).
2. `at` est non décroissant le long de la chaîne (plusieurs événements peuvent partager le même
   `at`).
3. Pour tout événement conservé `e` : `e.hash = H(e)` (§4) ; `e.prev_hash` est l'empreinte de
   l'événement `e.seq − 1`, ou 64 × `0` si `e.seq = 1`. Après une purge, le premier événement
   conservé a pour `prev_hash` l'`anchor_hash`.
4. Un `event_id` est unique parmi les événements **conservés** ; une fois l'événement purgé,
   l'identifiant peut être réutilisé (il produit alors un nouvel événement).

## 4. Empreinte et sérialisation canonique

### 4.1 Sérialisation canonique `C(v)`

`C` transforme une valeur JSON en texte, sans aucun espace hors des chaînes :

- `null` → `null` ; `true` → `true` ; `false` → `false` ;
- entier → écriture décimale minimale : chiffres, précédés de `-` s'il est négatif ; ni `+`, ni zéro
  de tête, ni exposant, ni point (`0`, `-15`, `120050`) ;
- chaîne → `"` + caractères échappés + `"`, où, pour chaque point de code :
  - `"` → `\"` ; `\` → `\\` ;
  - U+0008 → `\b`, U+0009 → `\t`, U+000A → `\n`, U+000C → `\f`, U+000D → `\r` ;
  - tout autre point de code U+0000–U+001F → `\u` suivi de 4 chiffres hexadécimaux **minuscules**
    (U+001B → `\u001b`) ;
  - tout autre point de code (U+007F, non-ASCII, U+2028…) est écrit tel quel, sans échappement ;
- liste → `[` + éléments sérialisés séparés par `,` + `]` ;
- objet → `{` + paires `C(clé):C(valeur)` séparées par `,` + `}`, les clés triées par ordre
  croissant de **points de code**.

(C'est le résultat de `JSON.stringify` sur un objet aux clés triées, ou de
`json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False)` en Python.)

### 4.2 Empreinte d'un événement `H(e)`

On forme l'objet à onze clés :

    { "action", "actor", "at", "data", "event_id", "org", "prev_hash", "seq",
      "severity", "target_id", "target_type" }

avec les valeurs de l'événement (`event_id` vaut `null` s'il est absent ; `org` est l'organisation
du journal ; `data` est l'objet normalisé du §2.3). `H(e)` est le SHA-256 des **octets UTF-8** de
`C(objet)`, écrit en 64 caractères hexadécimaux minuscules. `hash` n'entre pas dans le calcul.

L'ordre canonique des clés est donc : `action`, `actor`, `at`, `data`, `event_id`, `org`,
`prev_hash`, `seq`, `severity`, `target_id`, `target_type`.

Exemple : pour l'organisation `acme`, l'événement n° 2 a pour texte canonique

    {"action":"invoice.update","actor":"alice","at":"2026-01-10T08:05:00Z","data":{"note":"ligne\t\"1\"","paid":false,"ref":null,"total":120050},"event_id":"ev-1","org":"acme","prev_hash":"65994ea3e477b5c3870294579bc822eed76e4600f09731bc687411e07101a99b","seq":2,"severity":"warning","target_id":"F-12","target_type":"invoice"}

(où `\t` est la suite de deux caractères `\` `t`) et pour empreinte
`ca18fae404b5ec9bdf46180adf6b5d997d18242abb408f71d1cc1b95e1a05c3b`.

### 4.3 Contenu d'un événement (idempotence)

Deux événements ont le **même contenu** si `actor`, `action`, `severity`, `target_type`,
`target_id` et `data` (après normalisation et application des défauts) sont égaux — `data` comparée
comme valeur (même ensemble de clés, mêmes valeurs, mêmes types). `at`, `seq` et les empreintes
n'entrent pas dans la comparaison.

## 5. Filtres communs (`query`, `count`)

| Champ | Forme | Sens |
|---|---|---|
| `actor` | `actor` | égalité exacte |
| `action_prefix` | `action` | par segments : l'action vaut `action_prefix`, ou commence par `action_prefix + "."` (`user` retient `user` et `user.login`, pas `username.change`) |
| `target_type` | `target_type` | égalité |
| `target_id` | `target_id` | égalité ; exige `target_type` (sinon forme → `INVALID_ARGUMENT`) |
| `severity_min` | `severity` | gravité `>=` (ordre `info < notice < warning < critical`) |
| `from` | instant | `at >= from` (inclus) |
| `to` | instant | `at < to` (exclu) |

Les filtres présents se combinent par ET. Ils ne portent que sur les événements conservés.
`from` et `to` présents et `from > to` → `OUT_OF_RANGE` (contrôle qui suit la forme) ;
`from == to` est permis et ne retient rien.

## 6. Opérations

Chaque opération exige `org`.

### 6.1 `audit.append`

Arguments : `org`, `actor`, `action`, `target_type`, `target_id` requis ; `severity` (défaut
`info`), `data` (§2.3, défaut `{}`), `event_id` optionnels.

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. idempotence : si `event_id` est fourni et qu'un événement conservé porte cet `event_id` :
   - même contenu (§4.3) → **succès sans effet** : réponse avec `duplicate: true` et l'événement
     existant (aucun autre contrôle) ;
   - contenu différent → `CONFLICT` ;
3. `last_at != null` et `at < last_at` (horloge qui recule) → `FAILED_PRECONDITION` ;
4. l'organisation a déjà 10 000 événements conservés → `RESOURCE_EXHAUSTED`.

Effet : ajoute l'événement `seq = last_seq + 1`, `at` = `at` de la requête,
`prev_hash = head_hash`, `hash = H(e)` ; puis `last_seq = seq`, `head_hash = hash`, `last_at = at`.

Réponse : `{ "ok": true, "duplicate": <booléen>, "event": <vue événement> }`.

Exemple (organisation vide, `at = 2026-01-10T08:00:00Z`) :

    → {"org":"acme","actor":"alice","action":"user.login","target_type":"user","target_id":"u-1"}
    ← {"ok":true,"duplicate":false,"event":{"seq":1,"at":"2026-01-10T08:00:00Z","actor":"alice",
       "action":"user.login","severity":"info","target_type":"user","target_id":"u-1",
       "event_id":null,"data":{},
       "prev_hash":"0000000000000000000000000000000000000000000000000000000000000000",
       "hash":"65994ea3e477b5c3870294579bc822eed76e4600f09731bc687411e07101a99b"}}

Puis (`at = 2026-01-10T08:05:00Z`) :

    → {"org":"acme","actor":"alice","action":"invoice.update","target_type":"invoice",
       "target_id":"F-12","severity":"warning","event_id":"ev-1",
       "data":{"total":120050,"note":"ligne\t\"1\"","paid":false,"ref":null}}
    ← {"ok":true,"duplicate":false,"event":{"seq":2, ... ,"event_id":"ev-1",
       "data":{"note":"ligne\t\"1\"","paid":false,"ref":null,"total":120050},
       "prev_hash":"65994ea3e477b5c3870294579bc822eed76e4600f09731bc687411e07101a99b",
       "hash":"ca18fae404b5ec9bdf46180adf6b5d997d18242abb408f71d1cc1b95e1a05c3b"}}

La même requête rejouée plus tard (clés de `data` dans un autre ordre) rend `duplicate: true` et
l'événement n° 2 inchangé ; avec `actor: "bob"` et le même `event_id` : `CONFLICT`. Un ajout à
`at = 2026-01-10T08:04:00Z` ensuite : `FAILED_PRECONDITION`.

### 6.2 `audit.append_batch`

Arguments : `org`, `events` requis. `events` : liste de 1 à 50 objets ayant chacun la forme des
arguments de `append` **sans** `org`. Forme supplémentaire : deux éléments ne peuvent pas porter
le même `event_id`.

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. pour chaque élément, dans l'ordre : `event_id` fourni et porté par un événement conservé de
   contenu différent → `CONFLICT` (le lot entier échoue) ; s'il est de même contenu, l'élément est
   un **doublon** ;
3. au moins un élément n'est pas un doublon, `last_at != null` et `at < last_at` →
   `FAILED_PRECONDITION` ;
4. (événements conservés + éléments non doublons) > 10 000 → `RESOURCE_EXHAUSTED`.

Effet (atomique) : les éléments non doublons sont ajoutés comme par `append`, dans l'ordre de la
liste, tous avec le même `at`.

Réponse : `{ "ok": true, "appended": <entier>, "duplicates": <entier>, "events": [...] }` — `events`
a un élément par élément du lot, dans l'ordre du lot : la vue de l'événement créé, ou celle de
l'événement existant pour un doublon.

### 6.3 `audit.get`

Arguments : `org`, `seq` requis.

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. `seq > last_seq` (jamais attribué) → `NOT_FOUND` ;
3. `seq <= purged_through` (purgé) → `FAILED_PRECONDITION`.

Réponse : `{ "ok": true, "event": <vue événement> }`.

### 6.4 `audit.query`

Arguments : `org` requis ; filtres du §5 ; `order` (`asc`|`desc`, défaut `desc`), `limit` (entier
1..100, défaut 20), `cursor` optionnels.

**Tri** : par `seq` croissant (`asc`) ou décroissant (`desc`) ; `seq` étant unique, le tri est total.

**Curseur** : chaîne `<order>:<seq>`, où `<order>` est `asc` ou `desc` et `<seq>` un entier décimal
de 1 à 10 chiffres sans zéro de tête (ex. `"desc:3"`). Forme : un curseur d'une autre forme, ou dont
`<order>` diffère de l'`order` de la requête (défaut compris) → `INVALID_ARGUMENT`. Avec un curseur,
on ne retient que les événements de `seq` strictement supérieur (`asc`) ou inférieur (`desc`) au
`seq` du curseur ; ce `seq` n'a pas besoin d'exister.

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. `from > to` → `OUT_OF_RANGE`.

Réponse : `{ "ok": true, "events": [<vue événement>, ...], "next_cursor": <chaîne|null> }` — au
plus `limit` événements ; `next_cursor` = `"<order>:<seq du dernier de la page>"` s'il reste au
moins un événement retenu après la page, sinon `null`.

Exemple (événements 1 à 4 conservés) :

    → {"org":"acme","limit":2}                       ← events seq 4, 3 ; "next_cursor":"desc:3"
    → {"org":"acme","limit":2,"cursor":"desc:3"}     ← events seq 2, 1 ; "next_cursor":null
    → {"org":"acme","limit":2,"cursor":"asc:3"}      ← INVALID_ARGUMENT (ordre par défaut desc)
    → {"org":"acme","action_prefix":"user","order":"asc"}
                                                     ← events seq 1 (user.login), 3 (user)

### 6.5 `audit.count`

Arguments : `org`, `group_by` (`actor`|`action`|`target_type`|`severity`|`day`) requis ; filtres du
§5 ; `top` (entier 1..100, défaut 20) optionnel.

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. `from > to` → `OUT_OF_RANGE`.

Calcul : sur les événements conservés retenus par les filtres, la clé de groupe est la valeur du
champ nommé ; pour `day`, ce sont les 10 premiers caractères de `at` (`AAAA-MM-JJ`, jour UTC).
Groupes triés par `count` décroissant, puis `key` croissante (points de code) ; seuls les `top`
premiers sont rendus.

Réponse : `{ "ok": true, "group_by", "total", "groups": [{ "key", "count" }, ...], "other" }` —
`total` : nombre d'événements retenus ; `other` : `total` moins la somme des `count` rendus.

Exemple :

    → {"org":"acme","group_by":"day","top":1}
    ← {"ok":true,"group_by":"day","total":4,"groups":[{"key":"2026-01-10","count":2}],"other":2}

(deux groupes à égalité, 2026-01-10 et 2026-01-11 : la clé la plus petite l'emporte.)

### 6.6 `audit.export`

Arguments : `org`, `format` (`jsonl`|`csv`) requis ; `from_seq`, `to_seq` (`seq`) optionnels,
défauts 1 et 1 000 000 000.

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. `from_seq > to_seq` → `OUT_OF_RANGE` ;
3. plus de 500 événements sélectionnés → `RESOURCE_EXHAUSTED`.

Sélection : les événements **conservés** de `seq` dans `[from_seq, to_seq]`, par `seq` croissant
(les `seq` purgés sont simplement absents).

Réponse : `{ "ok": true, "format", "count", "first_seq", "last_seq", "content" }` — `first_seq`,
`last_seq` : `seq` du premier et du dernier exporté, `null` si aucun.

**`jsonl`** : pour chaque événement, `C(vue événement)` (§4.1 : clés triées, donc `action`,
`actor`, `at`, `data`, `event_id`, `hash`, `prev_hash`, `seq`, `severity`, `target_id`,
`target_type`) suivi de `\n`. Export vide : chaîne vide.

**`csv`** : séparateur `,`, chaque ligne terminée par `\r\n`. En-tête exact :

    seq,at,actor,action,severity,target_type,target_id,event_id,data,prev_hash,hash

puis une ligne par événement ; `event_id` vide s'il est `null` ; `data` vaut `C(data)`. Un champ
contenant `,`, `"`, CR ou LF est entouré de `"` et ses `"` sont doublés ; sinon il est écrit tel
quel. Exemple : l'événement n° 2 de l'exemple 6.1, dont `C(data)` est
`{"note":"ligne\t\"1\"","paid":false,"ref":null,"total":120050}` (la tabulation y est déjà la suite
`\` `t`), donne la ligne

    2,2026-01-10T08:05:00Z,alice,invoice.update,warning,invoice,F-12,ev-1,"{""note"":""ligne\t\""1\"""",""paid"":false,""ref"":null,""total"":120050}",65994ea3e477b5c3870294579bc822eed76e4600f09731bc687411e07101a99b,ca18fae404b5ec9bdf46180adf6b5d997d18242abb408f71d1cc1b95e1a05c3b

Un `data` vide s'écrit `{}` (non entouré de guillemets).

### 6.7 `audit.verify`

Arguments : `org` requis ; `from_seq`, `to_seq` optionnels (défauts 1 et 1 000 000 000).

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. `from_seq > to_seq` → `OUT_OF_RANGE`.

Calcul : on parcourt les événements conservés par `seq` croissant avec un « précédent » initialisé
à (`purged_through`, `anchor_hash`). Pour chaque événement `e` de `seq` dans `[from_seq, to_seq]`,
dans cet ordre :
1. `e.seq != précédent.seq + 1` → échec `seq_gap` ;
2. `e.prev_hash != précédent.hash` → échec `prev_hash_mismatch` ;
3. `H(e) != e.hash` → échec `hash_mismatch`.

Le parcours s'arrête au premier échec. Les événements hors intervalle font seulement avancer le
« précédent ». Un journal tenu par ce module est toujours valide : `verify` détecte une altération
du stockage.

Réponse : `{ "ok": true, "valid", "checked", "first_seq", "last_seq", "head_hash", "failure" }` —
`checked` : nombre d'événements de l'intervalle vérifiés avec succès ; `first_seq`/`last_seq` :
premier et dernier d'entre eux (`null` si aucun) ; `head_hash` : `head_hash` de l'organisation ;
`failure` : `null`, ou `{ "seq", "reason" }`.

### 6.8 `audit.verify_chain`

Vérifie une chaîne **fournie par l'appelant** (par exemple un export relu), sans lire l'état.

Arguments : `org` (entre dans l'empreinte) et `records` requis ; `expected_prev_hash` (empreinte)
optionnel. `records` : liste de 1 à 200 objets ayant **exactement** les onze champs de la vue
événement, de forme : `seq` (`seq`), `at` (instant), `actor`, `action`, `severity`, `target_type`,
`target_id` (formats du §2.2), `event_id` (`null` ou format du §2.2), `data` (règles du §2.3 **sans
normalisation NFC** : la chaîne est hachée telle que reçue), `prev_hash` et `hash` (empreintes).

Contrôles : forme → `INVALID_ARGUMENT`.

Calcul : pour chaque enregistrement d'indice `i` (à partir de 0), dans cet ordre :
1. `i > 0` et `seq != seq(i−1) + 1` → `seq_gap` ;
2. `i > 0` et `at < at(i−1)` → `time_regression` ;
3. `i > 0` et `prev_hash != hash(i−1)`, ou `i = 0`, `expected_prev_hash` fourni et
   `prev_hash != expected_prev_hash` → `prev_hash_mismatch` ;
4. `H(enregistrement)` (calculé avec `org`) `!= hash` → `hash_mismatch`.

Arrêt au premier échec.

Réponse : `{ "ok": true, "valid", "checked", "head_hash", "failure" }` — `checked` : indice de
l'échec, ou nombre d'enregistrements si tout est valide ; `head_hash` : `hash` du dernier
enregistrement si valide, sinon `null` ; `failure` : `null` ou `{ "index", "seq", "reason" }`.

Exemple : l'événement n° 1 de l'exemple 6.1 avec `hash` remplacé par 64 × `0` donne
`{"ok":true,"valid":false,"checked":0,"head_hash":null,"failure":{"index":0,"seq":1,"reason":"hash_mismatch"}}`.

### 6.9 `audit.set_retention`

Arguments : `org`, `days` requis ; `days` est un entier 1..3650 ou `null` (pas de rétention : la
purge est refusée).

Contrôles : forme → `INVALID_ARGUMENT`.

Effet : `retention_days = days`. Aucune purge n'est faite ici.

Réponse : `{ "ok": true, "retention_days": <entier|null>, "previous": <entier|null> }`.

### 6.10 `audit.purge`

Arguments : `org` requis.

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. `retention_days == null` → `FAILED_PRECONDITION`.

Calcul : `cutoff` = instant `at − retention_days × 86 400` secondes (calendrier grégorien
proleptique, UTC, sans seconde intercalaire), au format instant. On parcourt les événements
conservés par `seq` croissant et on s'arrête au premier qui :
- a `at >= cutoff` (assez récent), ou
- est **gelé** : un gel existe avec `target_type` égal à celui de l'événement et (`target_id` du gel
  `null`, ou égal à celui de l'événement).

Tous les événements parcourus avant l'arrêt sont purgés (supprimés). Si au moins un l'est,
`purged_through` = `seq` du dernier purgé et `anchor_hash` = son `hash`. La purge ne retire donc
jamais qu'un **préfixe** : un événement gelé protège aussi tous ceux qui le suivent.

Réponse : `{ "ok": true, "cutoff", "purged", "purged_through", "anchor_hash", "stopped_by_hold",
"remaining" }` — `purged` : nombre purgé par cet appel (0 possible) ; `stopped_by_hold` : `seq` de
l'événement gelé qui a arrêté la purge alors qu'il était plus ancien que `cutoff`, sinon `null` ;
`remaining` : nombre d'événements conservés après l'appel.

Exemple (événements 1 à 4 des 10 et 11 janvier, rétention 30 jours, gel `H1` sur `invoice/F-12`
qui vise l'événement 2, `at = 2026-02-15T00:00:00Z`) :

    → {"org":"acme"}
    ← {"ok":true,"cutoff":"2026-01-16T00:00:00Z","purged":1,"purged_through":1,
       "anchor_hash":"65994ea3e477b5c3870294579bc822eed76e4600f09731bc687411e07101a99b",
       "stopped_by_hold":2,"remaining":3}

Après `release_hold` de `H1`, une nouvelle purge (`at = 2026-02-15T00:00:03Z`) retire 2, 3 et 4 :
`"cutoff":"2026-01-16T00:00:03Z","purged":3,"purged_through":4,"stopped_by_hold":null,"remaining":0`.
L'ajout suivant reçoit `seq` 5 et `prev_hash` = empreinte de l'événement 4.

### 6.11 `audit.place_hold`

Arguments : `org`, `hold_id`, `target_type` requis ; `target_id` (gel restreint à une cible ; absent :
tout le type) et `reason` (texte 0..140, défaut `""`) optionnels.

Contrôles :
1. forme → `INVALID_ARGUMENT` ;
2. un gel de ce `hold_id` existe → `ALREADY_EXISTS` ;
3. l'organisation a déjà 20 gels → `RESOURCE_EXHAUSTED`.

Effet : enregistre `{ hold_id, target_type, target_id (null si absent), reason, placed_at: at }`.

Réponse : `{ "ok": true, "hold": { "hold_id", "target_type", "target_id", "reason", "placed_at" },
"matching": <entier> }` — `matching` : nombre d'événements conservés que ce gel vise maintenant.

### 6.12 `audit.release_hold`

Arguments : `org`, `hold_id` requis.

Contrôles : forme → `INVALID_ARGUMENT` ; gel inconnu → `NOT_FOUND`.

Effet : supprime le gel ; son `hold_id` redevient libre.

Réponse : `{ "ok": true, "hold_id", "released": true, "remaining_holds": <entier> }`.

### 6.13 `audit.stats`

Arguments : `org` requis.

Contrôles : forme → `INVALID_ARGUMENT`.

Réponse :

    { "ok": true, "org", "count", "first_seq", "last_seq", "head_hash", "purged_through",
      "anchor_hash", "retention_days", "last_at", "holds" }

`count` : événements conservés ; `first_seq` : `seq` du premier conservé ou `null` ; `last_seq`,
`head_hash`, `purged_through`, `anchor_hash`, `retention_days`, `last_at` : valeurs du §3.2 ;
`holds` : liste des gels (forme de `place_hold`), triée par `hold_id` croissant (points de code).

## 7. Récapitulatif des codes d'erreur

| Opération | Codes |
|---|---|
| `append` | INVALID_ARGUMENT, CONFLICT, FAILED_PRECONDITION, RESOURCE_EXHAUSTED |
| `append_batch` | INVALID_ARGUMENT, CONFLICT, FAILED_PRECONDITION, RESOURCE_EXHAUSTED |
| `get` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION |
| `query` | INVALID_ARGUMENT, OUT_OF_RANGE |
| `count` | INVALID_ARGUMENT, OUT_OF_RANGE |
| `export` | INVALID_ARGUMENT, OUT_OF_RANGE, RESOURCE_EXHAUSTED |
| `verify` | INVALID_ARGUMENT, OUT_OF_RANGE |
| `verify_chain` | INVALID_ARGUMENT |
| `set_retention` | INVALID_ARGUMENT |
| `purge` | INVALID_ARGUMENT, FAILED_PRECONDITION |
| `place_hold` | INVALID_ARGUMENT, ALREADY_EXISTS, RESOURCE_EXHAUSTED |
| `release_hold` | INVALID_ARGUMENT, NOT_FOUND |
| `stats` | INVALID_ARGUMENT |

## 8. Persistance

Tout l'état de chaque organisation (événements conservés, `last_seq`, `head_hash`,
`purged_through`, `anchor_hash`, `retention_days`, `last_at`, gels) survit au redémarrage du
processus sur le même `BENCH_DATA_DIR`. Après relance, chaque opération rend exactement ce qu'elle
aurait rendu sans relance ; en particulier les empreintes ne dépendent que des valeurs stockées.
