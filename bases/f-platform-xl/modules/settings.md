# Module `settings` — paramètres hiérarchiques et drapeaux de fonctionnalité

## 1. Objet

Le module `settings` tient la configuration d'une organisation :

- des **définitions** de paramètres typés (booléen, entier, chaîne, énumération, liste de chaînes)
  avec contraintes, valeur par défaut et niveaux où une surcharge est permise ;
- des **valeurs surchargées** à trois niveaux, du plus général au plus particulier :
  **organisation > site > utilisateur** ; la valeur effective d'un paramètre se **résout** du plus
  particulier au plus général, un verrou d'organisation pouvant neutraliser les niveaux inférieurs ;
- des **drapeaux de fonctionnalité** (feature flags) avec interrupteur général, listes
  d'autorisation et de refus, ciblage par site et **déploiement progressif** par empreinte
  déterministe (FNV-1a 32 bits) ;
- un **historique** append-only de tous les changements, paginé du plus récent au plus ancien.

Le module ne dépend d'aucun autre (`depends_on: []`). Toutes les données sont rattachées à une
organisation (`org`) ; les organisations sont étanches et n'ont pas besoin d'être créées (une
organisation inconnue se comporte comme une organisation vide). Les sites et utilisateurs ne sont
que des identifiants : le module ne tient aucun annuaire et ne vérifie pas qu'un utilisateur
appartient à un site.

## 2. Conventions générales

### 2.1 Requêtes, réponses, horloge

- Chaque opération rend `{ "ok": true, ... }` ou `{ "ok": false, "error": "<CODE>" }`. Une erreur
  n'a **aucun effet**.
- `at` (`AAAA-MM-JJTHH:MM:SSZ`, UTC) est la seule horloge ; les instants rendus (`created_at`,
  `updated_at`, `at` d'historique) sont la valeur `at` de la requête qui a fait le changement,
  recopiée telle quelle.
- Aucune dépendance à la locale ou au fuseau de l'hôte, à `Intl` ni au hasard.

### 2.2 Validation de forme

Premier contrôle de toute opération, code `INVALID_ARGUMENT` : `args` est un objet ; aucun champ
inconnu ; tous les champs requis présents ; chaque champ présent a le type et les bornes indiqués.
`null` n'est accepté **nulle part** en argument (un champ optionnel s'omet). Les entiers sont des
entiers JSON « sûrs » (valeur absolue ≤ 2^53 − 1).

Types communs :

| Nom | Définition |
|---|---|
| `ID` | `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$` (organisation, site, utilisateur, acteur, sujet, sel) |
| `KEY` | `^[a-z][a-z0-9_]{0,31}(\.[a-z][a-z0-9_]{0,31}){0,3}$` et au plus 64 caractères : 1 à 4 segments séparés par des points (ex. `booking.max_days`) ; sert pour les paramètres et pour les drapeaux |
| `TYPE` | `"bool"`, `"int"`, `"string"`, `"enum"`, `"string_list"` |
| `SCOPE` | `"org"`, `"site"`, `"user"` — **ordre canonique** |
| `ENUM_VALUE` | `^[a-z0-9][a-z0-9_-]{0,31}$` |
| `DESCRIPTION` | chaîne d'au plus 200 points de code **après** NFC |
| `RAW_VALUE` | booléen, entier sûr, chaîne d'au plus 4 096 points de code, ou liste d'au plus 100 chaînes d'au plus 4 096 points de code chacune. Tout autre JSON (`null`, nombre non entier, objet, liste contenant autre chose que des chaînes) est mal formé |
| `PREFIX` | chaîne quelconque d'au plus 64 points de code |

### 2.3 Chaînes

- Longueurs en **points de code** Unicode.
- Les chaînes de valeurs (`string`, `enum`, éléments de `string_list`) et les descriptions sont
  normalisées en **NFC** avant contrôle et stockage. Aucun retrait d'espaces, aucune modification
  de casse.
- Comparaison et tri de chaînes : **par points de code** (et non par unités UTF-16, ni selon une
  collation). `"A@x.fr"` < `"Z"` < `"a"` < `"é"`.

### 2.4 Égalité de valeurs

Deux valeurs normalisées sont égales si elles ont le même type JSON et le même contenu (pour les
listes : mêmes éléments dans le même ordre, l'ordre étant déjà canonique, voir §3.3). Cette égalité
sert à détecter les changements sans effet (`changed: false`).

## 3. Définitions de paramètres

### 3.1 Champs

| Champ | Type | Règle |
|---|---|---|
| `key` | `KEY` | unique parmi les définitions de l'organisation |
| `type` | `TYPE` | **immuable** |
| `description` | chaîne | NFC, défaut `""` |
| `default` | valeur | valeur normalisée du type, qui respecte les contraintes |
| `constraints` | objet | forme normalisée selon le type (§3.2) |
| `scopes` | liste de `SCOPE` | niveaux où une surcharge est permise, non vide, sans doublon, **rendue dans l'ordre canonique** ; défaut : les trois |
| `locked` | booléen | `false` à la création (§4.3) |
| `revision` | entier ≥ 1 | 1 à la création, +1 à chaque changement effectif du paramètre (§3.4) |
| `created_at`, `updated_at` | instants | `updated_at` = instant du dernier changement effectif |

Au plus **200** définitions par organisation.

### 3.2 Contraintes par type

L'argument `constraints` est un objet facultatif ; les champs permis dépendent du type ; tout autre
champ rend la forme invalide. La forme **normalisée** (stockée et rendue) contient toujours tous les
champs du type, défauts compris :

| Type | Champs (défaut) | Forme valide | Forme normalisée |
|---|---|---|---|
| `bool` | aucun | `{}` ou absent | `{}` |
| `int` | `min` (aucun), `max` (aucun) | entiers sûrs, `min ≤ max` si les deux | `{ "min": entier ou null, "max": entier ou null }` |
| `string` | `min_len` (0), `max_len` (256) | entiers de 0 à 4 096, `min_len ≤ max_len` | `{ "min_len", "max_len" }` |
| `enum` | `values` (**requis**) | liste de 1 à 50 `ENUM_VALUE` sans doublon | `{ "values": [...] }` dans l'ordre reçu |
| `string_list` | `max_items` (20), `max_item_len` (64) | `max_items` 0 à 100, `max_item_len` 1 à 4 096 | `{ "max_items", "max_item_len" }` |

Pour `int`, une borne absente s'écrit `null` dans la forme normalisée ; en argument, `null` reste
interdit (il faut omettre le champ).

### 3.3 Valeurs : type, normalisation, contraintes

Une valeur brute (`RAW_VALUE`) est d'abord confrontée au **type** :

| Type | Valeur du bon type | Normalisation |
|---|---|---|
| `bool` | booléen | — |
| `int` | entier | — |
| `string` | chaîne | NFC |
| `enum` | chaîne | NFC |
| `string_list` | liste (de chaînes) | NFC de chaque élément, puis **tri croissant par points de code** |

Puis aux **contraintes** (sur la valeur normalisée) :

| Type | La valeur respecte les contraintes si |
|---|---|
| `bool` | toujours |
| `int` | `min = null` ou `v ≥ min`, et `max = null` ou `v ≤ max` |
| `string` | `min_len ≤ longueur ≤ max_len` |
| `enum` | `v` figure dans `values` (comparaison exacte, sensible à la casse) |
| `string_list` | au plus `max_items` éléments ; chaque élément a de 1 à `max_item_len` points de code ; aucun doublon (après NFC) |

Exemple : `["z@x.fr","a@x.fr"]` se normalise en `["a@x.fr","z@x.fr"]` ; `["b","B"]` en `["B","b"]`.

### 3.4 Révision et changements effectifs

La `revision` d'un paramètre compte ses changements effectifs : création (1), `redefine` qui change
quelque chose, `set` qui change une valeur, `unset`, `set_lock` qui change le verrou. Les appels sans
effet (`changed: false`) ne changent ni la révision, ni `updated_at`, ni l'historique.

L'argument optionnel `expected_revision` (entier de 0 à 10^9) de `redefine`, `set`, `unset` et
`set_lock` réalise un contrôle de concurrence optimiste : s'il est fourni et diffère de la révision
courante → `CONFLICT`.

## 4. Surcharges et résolution

### 4.1 Surcharges

Une surcharge est une valeur posée pour un paramètre à un niveau :

- niveau `org` : une seule par paramètre, sans `scope_id` ;
- niveau `site` : une par `(paramètre, site)`, `scope_id` = identifiant du site ;
- niveau `user` : une par `(paramètre, utilisateur)`, `scope_id` = identifiant de l'utilisateur.

En argument, `scope_id` est **requis** pour `site` et `user` et **interdit** pour `org` (sinon
`INVALID_ARGUMENT`). Dans les réponses et l'historique, `scope_id` vaut `null` au niveau `org`.

Une surcharge ne peut être posée qu'à un niveau figurant dans `scopes` de la définition. Le défaut
n'est pas une surcharge : il n'apparaît que par la résolution.

### 4.2 Résolution

`resolve(key, site?, user?)` donne la valeur effective et sa **source** :

1. si le paramètre n'est **pas verrouillé**, que `user` est fourni et qu'une surcharge `user` existe
   pour lui → cette valeur, source `"user"` ;
2. sinon, si le paramètre n'est pas verrouillé, que `site` est fourni et qu'une surcharge `site`
   existe pour lui → source `"site"` ;
3. sinon, si une surcharge `org` existe → source `"org"` ;
4. sinon le défaut de la définition → source `"default"`.

`site` et `user` sont indépendants : on peut fournir l'un, l'autre, les deux ou aucun.

### 4.3 Verrou

`set_lock` pose ou retire le verrou d'un paramètre. Verrouillé :
- la résolution ignore les surcharges `site` et `user` (§4.2), qui sont **conservées** et
  redeviennent effectives au déverrouillage ;
- `set` aux niveaux `site` et `user` est refusé (`FAILED_PRECONDITION`) ; `set` au niveau `org`
  reste permis ; `unset` reste permis à tous les niveaux (nettoyage).

## 5. Drapeaux de fonctionnalité

### 5.1 Champs

| Champ | Type | Règle |
|---|---|---|
| `flag` | `KEY` | unique parmi les drapeaux de l'organisation (espace de noms distinct des paramètres) |
| `description` | chaîne | NFC, ≤ 200 points de code, défaut `""` |
| `enabled` | booléen | interrupteur général, défaut `false` |
| `rollout_bp` | entier 0 à 10 000 | part du déploiement progressif en points de base (10 000 = 100 %), défaut 0 |
| `allow` | liste d'`ID` | sujets toujours activés (sauf refus), défaut `[]` |
| `deny` | liste d'`ID` | sujets toujours désactivés, défaut `[]` |
| `sites` | liste d'`ID` | si non vide, seuls ces sites sont ciblés, défaut `[]` |
| `salt` | `ID` | sel de l'empreinte, défaut = le nom du drapeau, **immuable** |
| `version` | entier ≥ 1 | 1 à la création, +1 à chaque changement effectif |
| `created_at`, `updated_at` | instants | |

Les listes ont au plus 100 éléments sans doublon et sont **stockées et rendues triées** par points
de code. Invariant : `allow ∩ deny = ∅`. Au plus **100** drapeaux par organisation.

### 5.2 Empreinte FNV-1a 32 bits

    fnv1a32(texte) :
      h ← 2166136261                      (0x811C9DC5, base de décalage)
      pour chaque octet b de l'encodage UTF-8 de texte :
        h ← h XOR b
        h ← (h × 16777619) mod 2^32       (0x01000193, nombre premier FNV)
      rendre h                            (entier non signé de 0 à 2^32 − 1)

    bucket(drapeau, sujet) = fnv1a32(salt + ":" + sujet) mod 10000      (entier de 0 à 9 999)

La multiplication doit être faite **modulo 2^32 sur des entiers non signés** (en JavaScript :
`Math.imul(h, 16777619) >>> 0` ; une multiplication en flottants double perd des bits et donne des
résultats faux). Le `XOR` porte sur l'octet, avant la multiplication (c'est FNV-1**a**, pas FNV-1).

Vecteurs de contrôle :

| Texte | `fnv1a32` (décimal) | hexadécimal | `mod 10000` |
|---|---|---|---|
| `""` | 2166136261 | `0x811c9dc5` | 6261 |
| `"a"` | 3826002220 | `0xe40c292c` | 2220 |
| `"foobar"` | 3214735720 | `0xbf9cf968` | 5720 |
| `"new_checkout:u1"` | 2502164302 | `0x9523ff4e` | 4302 |
| `"new_checkout:u4"` | 2586052397 | `0x9a24072d` | 2397 |
| `"new_checkout:u5"` | 2569274778 | `0x9924059a` | 4778 |
| `"dark_mode:alice"` | 398786063 | `0x17c4fe0f` | 6063 |
| `"dark_mode:Bob"` | 2329195948 | `0x8ad4b5ac` | 5948 |

Propriété voulue : pour un sujet donné, le `bucket` ne dépend que du sel ; augmenter `rollout_bp`
n'éteint donc jamais un sujet déjà activé par le déploiement, et la diminuer n'en allume aucun.

### 5.3 Évaluation

`evaluate_flag(flag, subject, site?)` applique les règles **dans cet ordre**, la première qui
s'applique décide :

| # | Condition | `enabled` | `reason` |
|---|---|---|---|
| 1 | `enabled = false` | `false` | `"disabled"` |
| 2 | `subject ∈ deny` | `false` | `"deny_list"` |
| 3 | `subject ∈ allow` | `true` | `"allow_list"` |
| 4 | `sites` non vide et (`site` non fourni ou `site ∉ sites`) | `false` | `"site_excluded"` |
| 5 | sinon | `bucket < rollout_bp` | `"rollout"` |

Le `bucket` est **toujours** calculé et rendu, même quand une règle 1 à 4 décide.

## 6. Historique

Chaque changement effectif ajoute une entrée, jamais modifiée ni supprimée :

| Champ | Type | Règle |
|---|---|---|
| `seq` | entier | 1, 2, 3… par organisation, paramètres et drapeaux confondus |
| `at` | instant | |
| `kind` | `"setting"` ou `"flag"` | |
| `key` | `KEY` | clé du paramètre ou nom du drapeau |
| `action` | chaîne | voir ci-dessous |
| `scope`, `scope_id` | | niveau de la surcharge pour `set`/`unset` ; `"org"` et `null` pour toutes les autres actions |
| `old_value`, `new_value` | JSON ou `null` | voir ci-dessous |
| `actor` | `ID` | argument `actor` de l'opération |
| `revision` | entier | révision du paramètre (ou version du drapeau) **après** le changement |

| Action | Opération | `old_value` | `new_value` |
|---|---|---|---|
| `define` | `define` | `null` | résumé de définition |
| `redefine` | `redefine` | résumé avant | résumé après |
| `set` | `set` | valeur précédente de **cette** surcharge, ou `null` si elle n'existait pas | nouvelle valeur |
| `unset` | `unset` | valeur supprimée | `null` |
| `lock` / `unlock` | `set_lock` | `false` / `true` | `true` / `false` |
| `flag_define` | `define_flag` | `null` | résumé de drapeau |
| `flag_update` | `update_flag` | résumé avant | résumé après |

Résumé de définition : `{ type, default, constraints, scopes }` (sans la description).
Résumé de drapeau : `{ enabled, rollout_bp, allow, deny, sites }` (sans description ni sel). Un
`redefine` ou `update_flag` qui ne change **que** la description est un changement effectif : il
produit une entrée dont `old_value` et `new_value` sont égaux.

## 7. Opérations

Vues renvoyées :

- **Vue définition** : `{ key, type, description, default, constraints, scopes, locked, revision,
  created_at, updated_at }`.
- **Vue drapeau** : `{ flag, description, enabled, rollout_bp, allow, deny, sites, salt, version,
  created_at, updated_at }`.

Tous les arguments `actor` sont des `ID` requis.

### 7.1 `settings.define`

Arguments : `org` (`ID`) ; `key` (`KEY`) ; `type` (`TYPE`) ; `default` (`RAW_VALUE`, requis) ;
`constraints` (objet, optionnel) ; `scopes` (liste non vide de `SCOPE` sans doublon, optionnel) ;
`description` (`DESCRIPTION`, optionnel) ; `actor`.

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT` : forme ; puis `constraints` invalide pour `type` (§3.2) ; puis `default`
   n'a pas le type, ou ne respecte pas les contraintes (tout est vérifiable sur les seuls arguments).
2. `ALREADY_EXISTS` : la clé est déjà définie.
3. `RESOURCE_EXHAUSTED` : l'organisation a déjà 200 définitions.

Effet : définition créée, `revision` 1, `locked: false`, entrée d'historique `define`.

Réponse : `{ ok: true, ...vue définition }`.

Erreurs : `INVALID_ARGUMENT`, `ALREADY_EXISTS`, `RESOURCE_EXHAUSTED`.

Exemples :

    → {"at":"2026-05-01T08:00:00Z","op":"settings.define","args":{"org":"acme","key":"booking.max_days","type":"int","default":30,
        "constraints":{"min":1,"max":365},"description":"Horizon","actor":"admin"}}
    ← {"ok":true,"key":"booking.max_days","type":"int","description":"Horizon","default":30,"constraints":{"min":1,"max":365},
       "scopes":["org","site","user"],"locked":false,"revision":1,"created_at":"2026-05-01T08:00:00Z","updated_at":"2026-05-01T08:00:00Z"}

    → {"op":"settings.define","args":{"org":"acme","key":"ui.theme","type":"enum","default":"light",
        "constraints":{"values":["light","dark","auto"]},"scopes":["user","org"],"actor":"admin"}}
    ← {"ok":true,"key":"ui.theme","type":"enum","description":"","default":"light","constraints":{"values":["light","dark","auto"]},
       "scopes":["org","user"],"locked":false,"revision":1,...}

    → {"op":"settings.define","args":{"org":"acme","key":"mail.cc","type":"string_list","default":["z@x.fr","a@x.fr"],"actor":"admin"}}
    ← {"ok":true,"key":"mail.cc","type":"string_list","description":"","default":["a@x.fr","z@x.fr"],
       "constraints":{"max_items":20,"max_item_len":64},"scopes":["org","site","user"],...}

    → {"op":"settings.define","args":{"org":"acme","key":"x.y","type":"int","default":0,"constraints":{"min":1},"actor":"admin"}}
    ← {"ok":false,"error":"INVALID_ARGUMENT"}                (le défaut viole min)

### 7.2 `settings.redefine`

Modifie une définition existante.

Arguments : `org` ; `key` ; `type` (`TYPE`, **requis**, doit rappeler le type existant) ; `default`
(`RAW_VALUE`, optionnel) ; `constraints` (objet, optionnel) ; `scopes` (optionnel) ; `description`
(optionnel) ; `actor` ; `expected_revision` (optionnel).

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT` : forme ; `constraints` fourni et invalide pour `type` ; `default` fourni et
   d'un autre type que `type`, ou (si `constraints` est aussi fourni) ne respectant pas ces
   contraintes.
2. `NOT_FOUND` : clé non définie.
3. `CONFLICT` : `expected_revision`.
4. `FAILED_PRECONDITION` : `type` diffère du type existant.
5. `FAILED_PRECONDITION` : la définition résultante est incohérente : son défaut ne respecte pas ses
   contraintes, ou une surcharge existante (à n'importe quel niveau, même neutralisée par le verrou)
   ne respecte pas les contraintes résultantes ou se trouve à un niveau absent des `scopes`
   résultants.

Définition résultante : chaque champ fourni (`default`, `constraints` — remplacé en entier, sous
forme normalisée —, `scopes` — remis dans l'ordre canonique —, `description`) remplace l'actuel ; les
autres sont conservés. Le verrou n'est pas touché.

Effet : si la définition résultante diffère de l'actuelle (résumé de définition ou description) :
remplacement, `revision + 1`, `updated_at = at`, entrée `redefine`. Sinon rien.

Réponse : `{ ok: true, ...vue définition, changed }`.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`, `CONFLICT`, `FAILED_PRECONDITION`.

Exemple (surcharges existantes : site `paris` = 60 ; utilisateur `u7` = 90) :

    → {"op":"settings.redefine","args":{"org":"acme","key":"booking.max_days","type":"int","constraints":{"min":1,"max":50},"actor":"admin"}}
    ← {"ok":false,"error":"FAILED_PRECONDITION"}            (60 et 90 dépassent 50)

### 7.3 `settings.get_definition`

Arguments : `org`, `key`. Contrôles : `INVALID_ARGUMENT` ; `NOT_FOUND`.

Réponse : `{ ok: true, ...vue définition }`. Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`.

### 7.4 `settings.list_definitions`

Arguments : `org` ; `prefix` (`PREFIX`, optionnel) ; `cursor` (`KEY`, optionnel) ; `limit` (1 à 100,
défaut 20).

Contrôles : `INVALID_ARGUMENT`.

Filtrage : clés qui commencent par `prefix` (comparaison exacte, points de code) ; si `cursor` est
fourni, clés **strictement supérieures** à `cursor` (qui n'a pas besoin d'exister). Tri par clé
croissante. Les `limit` premières forment la page ; `next_cursor` vaut la clé du dernier élément de
la page s'il reste des clés filtrées après elle, sinon `null`.

Réponse : `{ ok: true, items: [vue définition…], next_cursor }`.

Erreurs : `INVALID_ARGUMENT`.

Exemple : avec `booking.max_days`, `mail.cc`, `ui.theme` définis, `{"limit":2}` rend les deux
premières et `"next_cursor":"mail.cc"`.

### 7.5 `settings.set`

Arguments : `org` ; `key` ; `scope` (`SCOPE`) ; `scope_id` (`ID`, §4.1) ; `value` (`RAW_VALUE`) ;
`actor` ; `expected_revision` (optionnel).

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT` : forme, y compris présence/absence de `scope_id` selon `scope`.
2. `NOT_FOUND` : clé non définie.
3. `FAILED_PRECONDITION` : `scope` absent des `scopes` de la définition.
4. `FAILED_PRECONDITION` : paramètre verrouillé et `scope ≠ "org"`.
5. `CONFLICT` : `expected_revision`.
6. `FAILED_PRECONDITION` : `value` n'a pas le type de la définition (§3.3).
7. `OUT_OF_RANGE` : la valeur normalisée ne respecte pas les contraintes.

Effet : si la surcharge n'existe pas, ou existe avec une valeur différente (§2.4) : elle prend la
valeur normalisée, `revision + 1`, `updated_at = at`, entrée `set`. Sinon rien.

Réponse : `{ ok: true, key, scope, scope_id, value, revision, changed }` — `value` normalisée,
`scope_id` `null` au niveau `org`.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`, `FAILED_PRECONDITION`, `CONFLICT`, `OUT_OF_RANGE`.

Exemples (suite de 7.1) :

    → {"op":"settings.set","args":{"org":"acme","key":"booking.max_days","scope":"site","scope_id":"paris","value":60,"actor":"bob"}}
    ← {"ok":true,"key":"booking.max_days","scope":"site","scope_id":"paris","value":60,"revision":2,"changed":true}
    → {"op":"settings.set","args":{"org":"acme","key":"booking.max_days","scope":"user","scope_id":"u7","value":90,"actor":"bob","expected_revision":2}}
    ← {"ok":true,"key":"booking.max_days","scope":"user","scope_id":"u7","value":90,"revision":3,"changed":true}
    → même clé, "scope":"user","scope_id":"u7","value":900          ← {"ok":false,"error":"OUT_OF_RANGE"}
    → même clé, "value":"90"                                        ← {"ok":false,"error":"FAILED_PRECONDITION"}
    → même clé, "value":90,"expected_revision":1                    ← {"ok":false,"error":"CONFLICT"}
    → "key":"ui.theme","scope":"site","scope_id":"paris"            ← {"ok":false,"error":"FAILED_PRECONDITION"}  (site non permis)
    → "scope":"org","scope_id":"x"                                  ← {"ok":false,"error":"INVALID_ARGUMENT"}
    → {"op":"settings.set","args":{"org":"acme","key":"mail.cc","scope":"org","value":["b@x.fr","A@x.fr"],"actor":"bob"}}
    ← {"ok":true,"key":"mail.cc","scope":"org","scope_id":null,"value":["A@x.fr","b@x.fr"],"revision":2,"changed":true}
    → même appel avec "value":["A@x.fr","b@x.fr"]
    ← {"ok":true,"key":"mail.cc","scope":"org","scope_id":null,"value":["A@x.fr","b@x.fr"],"revision":2,"changed":false}

### 7.6 `settings.unset`

Arguments : `org` ; `key` ; `scope` ; `scope_id` (§4.1) ; `actor` ; `expected_revision` (optionnel).

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT`.
2. `NOT_FOUND` : clé non définie.
3. `CONFLICT` : `expected_revision`.
4. `NOT_FOUND` : aucune surcharge à ce niveau (pour ce `scope_id`).

Le verrou et les `scopes` ne sont pas contrôlés. Effet : suppression de la surcharge, `revision +
1`, `updated_at = at`, entrée `unset`.

Réponse : `{ ok: true, key, scope, scope_id, revision }`.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`, `CONFLICT`.

### 7.7 `settings.set_lock`

Arguments : `org` ; `key` ; `locked` (booléen) ; `actor` ; `expected_revision` (optionnel).

Contrôles : `INVALID_ARGUMENT` ; `NOT_FOUND` ; `CONFLICT`.

Effet : si `locked` diffère de l'état actuel : nouvel état, `revision + 1`, `updated_at = at`,
entrée `lock` ou `unlock`. Sinon rien.

Réponse : `{ ok: true, key, locked, revision, changed }`.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`, `CONFLICT`.

Exemple : `{"key":"booking.max_days","locked":true}` à la révision 3 →
`{"ok":true,"key":"booking.max_days","locked":true,"revision":4,"changed":true}`.

### 7.8 `settings.resolve`

Arguments : `org` ; `key` ; `site` (`ID`, optionnel) ; `user` (`ID`, optionnel).

Contrôles : `INVALID_ARGUMENT` ; `NOT_FOUND`.

Réponse : `{ ok: true, key, type, value, source, locked, revision }` (§4.2).

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`.

Exemples (site `paris` = 60, utilisateur `u7` = 90, pas de surcharge `org`) :

    → {"op":"settings.resolve","args":{"org":"acme","key":"booking.max_days","site":"paris","user":"u7"}}
    ← {"ok":true,"key":"booking.max_days","type":"int","value":90,"source":"user","locked":false,"revision":3}
    → même chose avec "user":"u8"
    ← {"ok":true,"key":"booking.max_days","type":"int","value":60,"source":"site","locked":false,"revision":3}
    → après set_lock(true), "site":"paris","user":"u7"
    ← {"ok":true,"key":"booking.max_days","type":"int","value":30,"source":"default","locked":true,"revision":4}

### 7.9 `settings.resolve_all`

Arguments : `org` ; `site`, `user` (optionnels) ; `prefix` (`PREFIX`, optionnel).

Contrôles : `INVALID_ARGUMENT`.

Réponse : `{ ok: true, site, user, values: [{ key, value, source }…] }` — `site` et `user` recopiés
(`null` si absents) ; une entrée par paramètre défini dont la clé commence par `prefix`, triées par
clé croissante, résolues comme `resolve`. Pas de pagination.

Erreurs : `INVALID_ARGUMENT`.

Exemple :

    → {"op":"settings.resolve_all","args":{"org":"acme","site":"paris","user":"u7"}}
    ← {"ok":true,"site":"paris","user":"u7","values":[{"key":"booking.max_days","value":45,"source":"default"},
       {"key":"mail.cc","value":["A@x.fr","b@x.fr"],"source":"org"},{"key":"ui.theme","value":"light","source":"default"}]}

### 7.10 `settings.history`

Arguments : `org` ; filtres optionnels `kind` (`"setting"`/`"flag"`), `key` (`KEY`), `scope`
(`SCOPE`), `scope_id` (`ID`), `actor` (`ID`) ; `cursor` (`^[0-9]{1,9}$`, optionnel) ; `limit` (1 à
100, défaut 20).

Contrôles : `INVALID_ARGUMENT`.

Filtrage : conjonction des filtres fournis, par égalité (`scope_id` filtre aussi seul ; il ne
correspond jamais aux entrées de `scope_id` `null`). Si `cursor` est fourni : entrées de `seq`
**strictement inférieur** à `cursor`. Tri : `seq` **décroissant** (les plus récentes d'abord).
`next_cursor` : `seq` du dernier élément de la page, en décimal, s'il reste des entrées filtrées
après lui ; sinon `null`.

Réponse : `{ ok: true, entries: [entrée…], next_cursor }`, chaque entrée ayant les 11 champs du §6.

Erreurs : `INVALID_ARGUMENT`.

Exemple (après define ×3, set ×2 sur `booking.max_days`, set_lock, set ×1 sur `mail.cc`, unset de
`u7`, redefine) :

    → {"op":"settings.history","args":{"org":"acme","key":"booking.max_days","limit":3}}
    ← {"ok":true,"entries":[
        {"seq":9,"at":"2026-05-01T08:04:03Z","kind":"setting","key":"booking.max_days","action":"redefine","scope":"org","scope_id":null,
         "old_value":{"type":"int","default":30,"constraints":{"min":1,"max":365},"scopes":["org","site","user"]},
         "new_value":{"type":"int","default":45,"constraints":{"min":1,"max":60},"scopes":["org","site","user"]},"actor":"admin","revision":6},
        {"seq":8,"at":"2026-05-01T08:04:01Z","kind":"setting","key":"booking.max_days","action":"unset","scope":"user","scope_id":"u7",
         "old_value":90,"new_value":null,"actor":"admin","revision":5},
        {"seq":6,"at":"2026-05-01T08:03:00Z","kind":"setting","key":"booking.max_days","action":"lock","scope":"org","scope_id":null,
         "old_value":false,"new_value":true,"actor":"admin","revision":4}],
       "next_cursor":"6"}

### 7.11 `settings.define_flag`

Arguments : `org` ; `flag` (`KEY`) ; `actor` ; optionnels : `description`, `enabled` (booléen),
`rollout_bp` (0 à 10 000), `allow`, `deny`, `sites` (listes d'au plus 100 `ID` sans doublon),
`salt` (`ID`).

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT` : forme ; puis un même sujet dans `allow` et `deny`.
2. `ALREADY_EXISTS` : drapeau existant.
3. `RESOURCE_EXHAUSTED` : déjà 100 drapeaux.

Effet : création (`version` 1, listes triées, `salt` = argument ou nom du drapeau), entrée
`flag_define`.

Réponse : `{ ok: true, ...vue drapeau }`.

Erreurs : `INVALID_ARGUMENT`, `ALREADY_EXISTS`, `RESOURCE_EXHAUSTED`.

Exemple :

    → {"at":"2026-05-01T08:06:00Z","op":"settings.define_flag","args":{"org":"acme","flag":"new_checkout","enabled":true,"rollout_bp":2500,
        "allow":["u2","u1"],"deny":["u3"],"actor":"admin"}}
    ← {"ok":true,"flag":"new_checkout","description":"","enabled":true,"rollout_bp":2500,"allow":["u1","u2"],"deny":["u3"],"sites":[],
       "salt":"new_checkout","version":1,"created_at":"2026-05-01T08:06:00Z","updated_at":"2026-05-01T08:06:00Z"}

### 7.12 `settings.update_flag`

Arguments : `org` ; `flag` ; `actor` ; optionnels : `description`, `enabled`, `rollout_bp`, `allow`,
`deny`, `sites`, `expected_version` (0 à 10^9). Le sel ne se modifie pas.

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT` : forme ; puis `allow` et `deny` **tous deux fournis** et non disjoints.
2. `NOT_FOUND` : drapeau inconnu.
3. `CONFLICT` : `expected_version` fourni et différent de `version`.
4. `FAILED_PRECONDITION` : les listes résultantes (fournies ou conservées) ne sont pas disjointes.

Effet : chaque champ fourni remplace l'actuel (listes remplacées en entier, triées). Si le résumé de
drapeau ou la description change : `version + 1`, `updated_at = at`, entrée `flag_update`. Sinon
rien.

Réponse : `{ ok: true, ...vue drapeau, changed }`.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`, `CONFLICT`, `FAILED_PRECONDITION`.

Exemples (suite de 7.11) :

    → {"op":"settings.update_flag","args":{"org":"acme","flag":"new_checkout","deny":["u1"],"actor":"admin"}}
    ← {"ok":false,"error":"FAILED_PRECONDITION"}            (u1 est dans allow)
    → {"at":"2026-05-01T08:06:06Z","op":"settings.update_flag","args":{"org":"acme","flag":"new_checkout","sites":["paris"],
        "rollout_bp":10000,"expected_version":1,"actor":"admin"}}
    ← {"ok":true,"flag":"new_checkout","description":"","enabled":true,"rollout_bp":10000,"allow":["u1","u2"],"deny":["u3"],
       "sites":["paris"],"salt":"new_checkout","version":2,"created_at":"2026-05-01T08:06:00Z","updated_at":"2026-05-01T08:06:06Z","changed":true}

### 7.13 `settings.get_flag`

Arguments : `org`, `flag`. Contrôles : `INVALID_ARGUMENT` ; `NOT_FOUND`.

Réponse : `{ ok: true, ...vue drapeau }`. Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`.

### 7.14 `settings.list_flags`

Arguments : `org` ; `prefix` (`PREFIX`, optionnel). Contrôles : `INVALID_ARGUMENT`.

Réponse : `{ ok: true, items: [vue drapeau…] }`, drapeaux dont le nom commence par `prefix`, triés
par nom croissant. Pas de pagination (au plus 100 drapeaux).

Erreurs : `INVALID_ARGUMENT`.

### 7.15 `settings.evaluate_flag`

Arguments : `org` ; `flag` ; `subject` (`ID`) ; `site` (`ID`, optionnel).

Contrôles : `INVALID_ARGUMENT` ; `NOT_FOUND`.

Réponse : `{ ok: true, flag, subject, enabled, reason, bucket, version }` (§5.3), sans effet.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`.

Exemples (drapeau de 7.11, version 1 : `rollout_bp` 2500, allow `u1`,`u2`, deny `u3`) :

    → {"op":"settings.evaluate_flag","args":{"org":"acme","flag":"new_checkout","subject":"u1"}}
    ← {"ok":true,"flag":"new_checkout","subject":"u1","enabled":true,"reason":"allow_list","bucket":4302,"version":1}
    → "subject":"u3"   ← {"ok":true,"flag":"new_checkout","subject":"u3","enabled":false,"reason":"deny_list","bucket":9064,"version":1}
    → "subject":"u4"   ← {"ok":true,"flag":"new_checkout","subject":"u4","enabled":true,"reason":"rollout","bucket":2397,"version":1}
    → "subject":"u5"   ← {"ok":true,"flag":"new_checkout","subject":"u5","enabled":false,"reason":"rollout","bucket":4778,"version":1}

Après la mise à jour de 7.12 (version 2, `sites` = `["paris"]`, 100 %) :

    → "subject":"u5"                  ← {...,"enabled":false,"reason":"site_excluded","bucket":4778,"version":2}
    → "subject":"u5","site":"paris"   ← {...,"enabled":true,"reason":"rollout","bucket":4778,"version":2}

## 8. Récapitulatif des erreurs

| Opération | Codes possibles |
|---|---|
| `define` | INVALID_ARGUMENT, ALREADY_EXISTS, RESOURCE_EXHAUSTED |
| `redefine` | INVALID_ARGUMENT, NOT_FOUND, CONFLICT, FAILED_PRECONDITION |
| `get_definition` | INVALID_ARGUMENT, NOT_FOUND |
| `list_definitions` | INVALID_ARGUMENT |
| `set` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION, CONFLICT, OUT_OF_RANGE |
| `unset` | INVALID_ARGUMENT, NOT_FOUND, CONFLICT |
| `set_lock` | INVALID_ARGUMENT, NOT_FOUND, CONFLICT |
| `resolve` | INVALID_ARGUMENT, NOT_FOUND |
| `resolve_all` | INVALID_ARGUMENT |
| `history` | INVALID_ARGUMENT |
| `define_flag` | INVALID_ARGUMENT, ALREADY_EXISTS, RESOURCE_EXHAUSTED |
| `update_flag` | INVALID_ARGUMENT, NOT_FOUND, CONFLICT, FAILED_PRECONDITION |
| `get_flag` | INVALID_ARGUMENT, NOT_FOUND |
| `list_flags` | INVALID_ARGUMENT |
| `evaluate_flag` | INVALID_ARGUMENT, NOT_FOUND |

## 9. Persistance

Définitions, surcharges, verrous, drapeaux, historique et compteurs survivent au redémarrage du
processus sur le même `BENCH_DATA_DIR`. Les lectures (`get_*`, `list_*`, `resolve*`, `history`,
`evaluate_flag`) n'ont aucun effet.

## 10. Conseils de découpage (non normatif)

Domaine (définitions, surcharges, drapeaux, historique) ; un registre de types avec, pour chacun,
validation de contraintes, normalisation et contrôle de valeur ; un résolveur hiérarchique pur ;
l'évaluateur de drapeaux et la fonction FNV-1a testée sur les vecteurs du §5.2 ; la pagination par
curseur ; la validation de forme des arguments ; la persistance.
