# Module `support` — tickets de support et SLA en temps ouvré

## 1. Objet

Le module `support` gère les tickets de support d'organisations indépendantes : ouverture, affectation,
cycle de vie en machine à états, commentaires publics et internes, priorités, escalade manuelle et
automatique, et le suivi de deux engagements de service (SLA) mesurés en **temps ouvré** : le délai de
première réponse et le délai de résolution. Le temps ouvré se calcule sur le calendrier propre à chaque
organisation (décalage horaire fixe, plages ouvrées par jour de semaine, jours fériés). Le module
fournit aussi des indicateurs agrégés et des lectures destinées à un module de rapports (§9).

Le module n'a **aucune dépendance** vers un autre module. Il ne lit ni n'écrit aucun autre état.

Toutes les opérations sont nommées `support.<verbe>`. Le module compte 16 opérations :

| opération | rôle |
|---|---|
| `support.set_calendar` | remplace le décalage et les plages ouvrées d'une organisation |
| `support.add_holiday` | ajoute un jour férié |
| `support.remove_holiday` | retire un jour férié |
| `support.set_sla_policy` | fixe les cibles SLA d'une priorité |
| `support.get_calendar` | lit calendrier, jours fériés et politiques SLA |
| `support.open_ticket` | ouvre un ticket |
| `support.get_ticket` | lit un ticket et son état SLA |
| `support.assign` | affecte ou désaffecte un ticket |
| `support.transition` | change le statut d'un ticket |
| `support.set_priority` | change la priorité d'un ticket |
| `support.comment` | ajoute un commentaire |
| `support.list_comments` | liste les commentaires d'un ticket |
| `support.escalate` | escalade manuelle |
| `support.run_escalations` | escalade automatique des tickets en dépassement |
| `support.list_tickets` | liste paginée et filtrée des tickets |
| `support.metrics` | indicateurs sur une période |

## 2. Conventions générales

### 2.1 Requêtes, réponses, horloge

- Chaque requête porte `op`, `args` et `at`. `at` est un instant `'AAAA-MM-JJTHH:MM:SSZ'` (UTC) ; c'est la
  **seule horloge** du module, notée *maintenant* dans ce document. Aucune horloge système, aucun hasard,
  aucune dépendance à la locale ou au fuseau de l'hôte, aucune API `Intl`.
- Succès : `{ "ok": true, ... }`. Échec : `{ "ok": false, "error": "<CODE>" }`, sans autre champ.
- Une opération qui échoue n'a **aucun effet**. Les contrôles d'une opération sont faits dans l'ordre
  indiqué ; le premier qui échoue donne la réponse.
- Une clé absente n'est pas une clé à `null` : les champs décrits « `null` possible » sont toujours présents.
- L'état survit au redémarrage du processus.

### 2.2 Validation des arguments (toujours le premier contrôle)

Code `INVALID_ARGUMENT` si :
- `args` n'est pas un objet JSON (tableau, `null`, scalaire) ;
- `args` contient un champ non décrit pour l'opération (champ inconnu) ;
- un champ obligatoire est absent ;
- un champ a un mauvais type, n'est pas au format, ou sort de ses bornes ;
- une contrainte croisée entre arguments, décrite comme telle, n'est pas respectée.

Un champ optionnel absent prend sa valeur par défaut. Un champ optionnel présent à `null` est un mauvais
type, sauf quand le document dit « `null` permis ». Un entier est un nombre JSON entier (`3` ; `3.5` est
refusé). Les objets imbriqués (éléments de `hours`) suivent les mêmes règles : champ inconnu, champ
manquant ou mauvais type donnent `INVALID_ARGUMENT`.

### 2.3 Types de base

| type | définition |
|---|---|
| identifiant | chaîne de 1 à 64 caractères ; expression `^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$` (ASCII). Sensible à la casse. Utilisé pour `org`, `ticket_id`, `requester`, `assignee`, `author`, `cursor`. |
| date | `'AAAA-MM-JJ'`, date réelle du calendrier grégorien (année 0001 à 9999 ; `2026-02-29` refusé). |
| instant | `'AAAA-MM-JJTHH:MM:SSZ'`, UTC, heures 00–23, minutes et secondes 00–59. |
| heure | `'HH:MM'`, HH de `00` à `23`, MM parmi `00`, `15`, `30`, `45` (granularité d'un quart d'heure). Une **fin** de plage peut aussi valoir `'24:00'`. |
| priorité | `"low"`, `"normal"`, `"high"`, `"urgent"` (ordre croissant d'urgence). |
| statut | `"new"`, `"open"`, `"pending"`, `"resolved"`, `"closed"`, `"cancelled"`. |
| étiquette (tag) | chaîne conforme à `^[a-z0-9-]{1,32}$`. |

Comparaison de chaînes : par points de code Unicode (pour des identifiants ASCII, ordre des octets).
Les instants rendus sont toujours au format instant, secondes comprises.

### 2.4 Normalisation des textes

**Ligne** (titre de ticket, libellé de jour férié, motif d'escalade) :
1. normaliser en Unicode NFC ;
2. remplacer chaque suite d'un ou plusieurs caractères parmi U+0009, U+000A, U+000D, U+0020 par une seule
   espace U+0020 ;
3. retirer l'espace initiale et l'espace finale éventuelles ;
4. si le résultat contient un caractère de U+0000 à U+001F ou U+007F : `INVALID_ARGUMENT` ;
5. la longueur se compte en **points de code** après normalisation ; hors bornes : `INVALID_ARGUMENT`.

Bornes : titre 1–200 ; motif d'escalade 1–200 ; libellé de jour férié 0–100 (défaut `""`).

**Corps de commentaire** :
1. NFC ;
2. remplacer chaque `\r\n` puis chaque `\r` restant par `\n` ;
3. retirer en tête et en fin toute suite de caractères parmi U+0009, U+000A, U+0020 (les blancs internes
   sont conservés tels quels) ;
4. refuser (`INVALID_ARGUMENT`) tout caractère de U+0000 à U+0008, de U+000B à U+001F, ou U+007F
   (tabulation et saut de ligne sont permis) ;
5. longueur 1 à 5000 points de code.

**Liste d'étiquettes** (`tags`) : tableau de 0 à 10 éléments (avant dédoublonnage), chacun étiquette
valide ; le module retire les doublons et trie par points de code croissants.

### 2.5 Arrondi « demi vers le haut »

Pour deux entiers `n ≥ 0`, `d > 0`, `arrondi(n / d) = floor((2·n + d) / (2·d))`. C'est la seule règle
d'arrondi du module ; elle s'applique au dernier moment, une seule fois, sur des entiers exacts.

## 3. Modèle de données

L'état est partitionné par `org`. Une organisation n'a pas besoin d'être créée : elle existe
implicitement, avec les valeurs par défaut, dès qu'on la nomme. Les lectures sur une organisation
jamais écrite répondent comme pour une organisation vide (jamais `NOT_FOUND` pour l'organisation).

### 3.1 Calendrier ouvré (par organisation)

| champ | type | défaut |
|---|---|---|
| `utc_offset_minutes` | entier de −720 à 840 : heure locale = UTC + décalage | `0` |
| plages hebdomadaires | pour chaque jour lundi…dimanche, liste de plages `[début, fin)` en minutes locales depuis minuit, triées par début, disjointes | lundi à vendredi `09:00–17:00`, samedi et dimanche sans plage |
| jours fériés | ensemble de dates locales, chacune avec un libellé | aucun |

Le décalage est **fixe** (pas d'heure d'été). Un jour férié neutralise toute la journée locale.
Le calendrier, les jours fériés et les politiques SLA sont **toujours appliqués rétroactivement** : les
échéances et états SLA ne sont jamais stockés, ils sont recalculés à chaque lecture à partir de l'état
courant (calendrier, jours fériés, politique de la priorité courante, historique du ticket).

### 3.2 Politique SLA (par organisation et par priorité)

Deux cibles en **minutes ouvrées** : `first_response_minutes` (première réponse) et
`resolution_minutes` (résolution). Valeurs par défaut :

| priorité | first_response_minutes | resolution_minutes |
|---|---|---|
| `low` | 1440 | 4800 |
| `normal` | 480 | 2400 |
| `high` | 240 | 960 |
| `urgent` | 60 | 240 |

### 3.3 Ticket

Clé : (`org`, `ticket_id`). Champs :

| champ | type | règle |
|---|---|---|
| `ticket_id` | identifiant | fourni par l'appelant, unique dans l'organisation |
| `title` | ligne 1–200 | |
| `requester` | identifiant | demandeur |
| `priority` | priorité | défaut `normal` |
| `status` | statut | `new` à l'ouverture |
| `assignee` | identifiant ou `null` | `null` à l'ouverture |
| `tags` | liste d'étiquettes triée, sans doublon | |
| `escalation_level` | entier 0–3 | 0 à l'ouverture |
| `reopen_count` | entier ≥ 0 | nombre de passages `resolved → open` |
| `created_at`, `updated_at` | instant | |
| `first_response_at` | instant ou `null` | premier commentaire public d'un agent |
| `resolved_at` | instant ou `null` | dernier passage à `resolved` ; remis à `null` par une réouverture |
| `closed_at`, `cancelled_at` | instant ou `null` | |
| pauses | liste d'intervalles `[début, fin)` (fin `null` si en cours) | périodes où le statut était `pending` ou `resolved` |
| commentaires | liste ordonnée | `seq` = 1, 2, 3… dans l'ordre d'ajout, au plus 200 |
| escalades | liste ordonnée de `{level, kind, reason, at}` | |
| marqueur d'escalade automatique | booléen, `false` à l'ouverture | vrai dès qu'une escalade automatique a eu lieu ; ne redevient jamais faux |

Statuts **actifs** : `new`, `open`, `pending`. Statuts **terminaux** : `closed`, `cancelled`.

### 3.4 Commentaire

`{ seq, author, author_kind, visibility, body, at }` : `author` identifiant ; `author_kind` `"agent"` ou
`"requester"` ; `visibility` `"public"` ou `"internal"` ; `body` corps normalisé ; `at` instant d'ajout.

### 3.5 Limites

| limite | valeur | code |
|---|---|---|
| tickets actifs (`new`/`open`/`pending`) par demandeur et organisation | 5 | `RESOURCE_EXHAUSTED` à l'ouverture du 6e |
| commentaires par ticket | 200 | `RESOURCE_EXHAUSTED` au 201e |
| jours fériés par organisation | 100 | `RESOURCE_EXHAUSTED` au 101e |
| niveau d'escalade | 3 | `RESOURCE_EXHAUSTED` (escalade manuelle) |

## 4. Machine à états

Transitions explicites (opération `support.transition`) :

| depuis | vers autorisés |
|---|---|
| `new` | `open`, `pending`, `resolved`, `cancelled` |
| `open` | `pending`, `resolved`, `cancelled` |
| `pending` | `open`, `resolved`, `cancelled` |
| `resolved` | `open`, `closed` |
| `closed` | — |
| `cancelled` | — |

Conditions supplémentaires : passer à `open` exige un `assignee` non `null` ; passer à `resolved` exige
`first_response_at` non `null`.

Transitions **implicites** (sans ces conditions) :
- `support.assign` avec un agent non `null` sur un ticket `new` → `open` ;
- commentaire d'un demandeur (`author_kind = "requester"`) sur un ticket `pending` → `open` (le client a
  répondu) ; sur un ticket `resolved` → `open` (réouverture). Ces passages à `open` n'exigent pas
  d'`assignee`.

Effets d'un changement de statut de `S` vers `T` à l'instant *maintenant*, dans cet ordre :
1. si `S` est `pending` ou `resolved` : la pause en cours se ferme à *maintenant* ;
2. si `T` est `pending` ou `resolved` : une nouvelle pause `[maintenant, null)` s'ouvre ;
3. si `T = resolved` : `resolved_at = maintenant` ;
4. si `T = open` et `S = resolved` : `resolved_at = null`, `reopen_count += 1` ;
5. si `T = closed` : `closed_at = maintenant` ; si `T = cancelled` : `cancelled_at = maintenant` ;
6. `status = T`.

## 5. Temps ouvré et SLA

### 5.1 Plages ouvrées

On travaille en secondes UTC. Soit `off = utc_offset_minutes × 60`. Le jour local d'un instant `t` est
`floor((t + off) / 86400)` (jours depuis 1970-01-01). Pour un jour local `d` qui n'est **pas** férié, et
pour chaque plage `[a, b)` (minutes) du jour de semaine de `d`, la plage ouvrée UTC est
`[d·86400 + a·60 − off, d·86400 + b·60 − off)`. Le 1970-01-01 est un jeudi.

`plages(t)` : la suite, dans l'ordre chronologique, des plages ouvrées qui finissent après `t`, la première
étant rognée pour commencer à `t` au plus tôt.

### 5.2 Temps écoulé et échéance

Soit `P` une liste de pauses `[p, q)` disjointes et triées.

- **Temps ouvré écoulé** `E(début, fin, P)` : nombre de secondes ouvrées dans `[début, fin)` qui ne
  tombent dans aucune pause de `P`. Vaut 0 si `fin ≤ début`.
- **Échéance** `due(début, cible, P)` : le **plus petit** instant `u` tel que `E(début, u, P) = cible`
  (cible en secondes). Algorithme : parcourir `plages(début)`, retirer de chaque plage les parties couvertes
  par `P`, cumuler la durée des morceaux restants ; le morceau `[x, y)` qui porte le cumul `acc` jusqu'à
  `acc + (y − x) ≥ cible` donne `u = x + (cible − acc)`. Si la cible est atteinte exactement à la fin
  d'une plage, l'échéance est cette fin (pas le début de la plage suivante).

Exemple (calendrier de l'organisation `acme` en §10) : un ticket `high` (cible 120 min) ouvert le mardi
2026-11-10 à 14:30Z (15:30 local, décalage +60) : 90 minutes le mardi jusqu'à 17:00 local, le mercredi 11
est férié, puis 30 minutes le jeudi : échéance 09:30 local, soit `2026-11-12T08:30:00Z`.

### 5.3 SLA de première réponse

Cible `F = first_response_minutes × 60` de la priorité **courante**. Pas de pause : `due_F = due(created_at, F, [])`.

État (`state`) :
- `first_response_at` non `null` : `"met"` si `first_response_at ≤ due_F`, sinon `"breached"` ;
- sinon, si `status = cancelled` : `"breached"` si `cancelled_at > due_F`, sinon `"cancelled"` ;
- sinon : `"breached"` si *maintenant* `> due_F`, sinon `"running"`.

### 5.4 SLA de résolution

Cible `R = resolution_minutes × 60` de la priorité courante. Le compteur de résolution est **suspendu**
pendant les pauses (statut `pending` ou `resolved`).

- Si `status` est `resolved` ou `closed` : `ref = resolved_at`, et `P` = les pauses dont le début est
  **strictement antérieur** à `resolved_at` (la pause ouverte par la résolution elle-même est exclue).
- Si `status = cancelled` : `ref = cancelled_at`, `P` = toutes les pauses.
- Sinon : `ref = maintenant`, `P` = toutes les pauses, une pause en cours étant fermée à *maintenant*.

Écoulé `e = E(created_at, ref, P)` ; `elapsed_minutes = floor(e / 60)`.

État : `resolved`/`closed` → `"met"` si `e ≤ R`, sinon `"breached"` ; `cancelled` → `"breached"` si
`e > R`, sinon `"cancelled"` ; `pending` → `"breached"` si `e > R`, sinon `"paused"` ; `new`/`open` →
`"breached"` si `e > R`, sinon `"running"`.

Échéance : `null` si `status = pending` ; sinon `due(created_at, R, P)` avec le même `P`.

Un ticket est dit **en dépassement** si l'un au moins des deux états vaut `"breached"`.

### 5.5 Bloc `sla` rendu

    "sla": {
      "first_response": { "target_minutes": <entier>, "due": <instant>, "state": <état> },
      "resolution": { "target_minutes": <entier>, "due": <instant | null>, "state": <état>, "elapsed_minutes": <entier> }
    }

## 6. Vue d'un ticket

Rendue par `open_ticket` et `get_ticket` (après `"ok": true`), tous les champs toujours présents :

| champ | type |
|---|---|
| `ticket_id`, `title`, `requester` | chaîne |
| `priority`, `status` | chaîne |
| `assignee` | chaîne ou `null` |
| `tags` | tableau de chaînes, trié |
| `escalation_level`, `reopen_count`, `comment_count` | entier |
| `created_at`, `updated_at` | instant |
| `first_response_at`, `resolved_at`, `closed_at`, `cancelled_at` | instant ou `null` |
| `sla` | bloc §5.5, calculé à *maintenant* |
| `escalations` | tableau de `{ "level", "kind", "reason", "at" }` dans l'ordre chronologique ; `kind` vaut `"manual"` ou `"auto"` |

`updated_at` prend la valeur *maintenant* à chaque opération réussie qui modifie le ticket (`assign`,
`transition`, `set_priority`, `comment`, `escalate`, escalade par `run_escalations`).

## 7. Opérations — configuration

### 7.1 `support.set_calendar`

Remplace le décalage et **toutes** les plages ouvrées de l'organisation. Jours fériés et politiques SLA
sont conservés.

Arguments :
- `org` : identifiant, obligatoire ;
- `utc_offset_minutes` : entier de −720 à 840, obligatoire ;
- `hours` : tableau de 0 à 28 objets `{ "day", "start", "end" }`, obligatoire ; `day` parmi `"mon"`,
  `"tue"`, `"wed"`, `"thu"`, `"fri"`, `"sat"`, `"sun"` ; `start` heure (sans `24:00`) ; `end` heure ou
  `'24:00'` ; contrainte croisée `start < end`.

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT` (§2.2, y compris chaque élément de `hours` et `start < end`) ;
2. `CONFLICT` : deux plages d'un même jour se chevauchent (après tri par début, une plage commence
   strictement avant la fin de la précédente). Des plages contiguës (`09:00–12:00` et `12:00–13:00`) sont
   permises et restent distinctes ; deux plages identiques se chevauchent ;
3. `FAILED_PRECONDITION` : `hours` est vide (un calendrier sans aucune plage est interdit).

Effet : le calendrier est remplacé. Réponse : la même que `support.get_calendar` (§7.5).

Erreurs : `INVALID_ARGUMENT`, `CONFLICT`, `FAILED_PRECONDITION`.

### 7.2 `support.add_holiday`

Arguments : `org` identifiant ; `date` date (date **locale** de l'organisation) ; `label` ligne 0–100,
optionnel, défaut `""`.

Contrôles : 1. `INVALID_ARGUMENT` ; 2. `ALREADY_EXISTS` : la date est déjà fériée ; 3. `RESOURCE_EXHAUSTED` :
l'organisation compte déjà 100 jours fériés.

Réponse : `{ "ok": true, "date": <date>, "label": <libellé normalisé>, "holiday_count": <entier, après ajout> }`.

Erreurs : `INVALID_ARGUMENT`, `ALREADY_EXISTS`, `RESOURCE_EXHAUSTED`.

### 7.3 `support.remove_holiday`

Arguments : `org`, `date`. Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND` : la date n'est pas fériée.

Réponse : `{ "ok": true, "date": <date>, "holiday_count": <entier, après retrait> }`.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`.

### 7.4 `support.set_sla_policy`

Arguments : `org` ; `priority` priorité ; `first_response_minutes` entier 15–60000 ;
`resolution_minutes` entier 15–60000 ; contrainte croisée `first_response_minutes ≤ resolution_minutes`.
Tous obligatoires.

Contrôles : 1. `INVALID_ARGUMENT` (y compris la contrainte croisée). Aucun autre.

Effet : remplace la politique de cette priorité (rétroactif pour tous les tickets de cette priorité).

Réponse : `{ "ok": true, "priority", "first_response_minutes", "resolution_minutes" }`.

Erreurs : `INVALID_ARGUMENT`.

### 7.5 `support.get_calendar`

Arguments : `org`. Contrôles : `INVALID_ARGUMENT`. Lecture sans effet.

Réponse :

    { "ok": true, "org": <org>, "utc_offset_minutes": <entier>,
      "hours": [ { "day": "mon", "start": "09:00", "end": "17:00" }, ... ],
      "weekly_minutes": <entier>,
      "holidays": [ { "date": <date>, "label": <chaîne> }, ... ],
      "policies": [ { "priority": "low", "first_response_minutes": <entier>, "resolution_minutes": <entier> }, ... ] }

- `hours` : trié par jour (lundi → dimanche) puis par début croissant ; heures au format `HH:MM`, une fin
  de minuit rendue `"24:00"` ;
- `weekly_minutes` : somme des durées des plages, en minutes ;
- `holidays` : triés par date croissante ;
- `policies` : exactement 4 éléments, dans l'ordre `low`, `normal`, `high`, `urgent`, valeurs par défaut
  comprises.

Erreurs : `INVALID_ARGUMENT`.

## 8. Opérations — tickets

### 8.1 `support.open_ticket`

Arguments : `org` ; `ticket_id` identifiant ; `title` ligne 1–200 ; `requester` identifiant ;
`priority` optionnel, défaut `"normal"` ; `tags` optionnel, défaut `[]`.

Contrôles :
1. `INVALID_ARGUMENT` ;
2. `ALREADY_EXISTS` : `ticket_id` existe déjà dans l'organisation (quel que soit son statut) ;
3. `RESOURCE_EXHAUSTED` : le demandeur a déjà 5 tickets actifs dans l'organisation.

Effet : crée le ticket (`status = "new"`, `created_at = updated_at = maintenant`, §3.3).

Réponse : `{ "ok": true, <vue du ticket §6> }`.

Erreurs : `INVALID_ARGUMENT`, `ALREADY_EXISTS`, `RESOURCE_EXHAUSTED`.

### 8.2 `support.get_ticket`

Arguments : `org`, `ticket_id`. Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND`.

Réponse : `{ "ok": true, <vue du ticket §6> }`, SLA calculé à *maintenant*. Sans effet.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`.

### 8.3 `support.assign`

Arguments : `org`, `ticket_id`, `assignee` (identifiant, **`null` permis** pour désaffecter ; obligatoire).

Contrôles :
1. `INVALID_ARGUMENT` ;
2. `NOT_FOUND` : ticket inconnu ;
3. `FAILED_PRECONDITION` : statut `closed` ou `cancelled` ;
4. `CONFLICT` : `assignee` égale l'affectation courante (y compris `null` sur un ticket non affecté).

Effets : `assignee` remplacé ; si le statut est `new` et `assignee` non `null`, passage implicite à `open`
(§4) ; `updated_at = maintenant`. Désaffecter ne change pas le statut.

Réponse : `{ "ok": true, "ticket_id", "assignee": <chaîne | null>, "status": <statut après effet> }`.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`, `FAILED_PRECONDITION`, `CONFLICT`.

### 8.4 `support.transition`

Arguments : `org`, `ticket_id`, `to` (statut).

Contrôles :
1. `INVALID_ARGUMENT` ;
2. `NOT_FOUND` ;
3. `CONFLICT` : `to` égale le statut courant ;
4. `FAILED_PRECONDITION` : transition absente du tableau §4 ;
5. `FAILED_PRECONDITION` : `to = "open"` et `assignee = null` ;
6. `FAILED_PRECONDITION` : `to = "resolved"` et `first_response_at = null`.

Effets : changement de statut §4 ; `updated_at = maintenant`.

Réponse : `{ "ok": true, "ticket_id", "from": <statut avant>, "status": <statut après>, "sla": <bloc §5.5 après effet> }`.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`, `CONFLICT`, `FAILED_PRECONDITION`.

### 8.5 `support.set_priority`

Arguments : `org`, `ticket_id`, `priority`.

Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND` ; 3. `FAILED_PRECONDITION` : statut non actif
(`resolved`, `closed`, `cancelled`) ; 4. `CONFLICT` : même priorité que l'actuelle.

Effets : priorité remplacée ; les deux SLA sont recalculés avec la politique de la nouvelle priorité,
depuis `created_at` (le temps déjà écoulé compte) ; `updated_at = maintenant`.

Réponse : `{ "ok": true, "ticket_id", "priority", "sla": <bloc §5.5> }`.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`, `FAILED_PRECONDITION`, `CONFLICT`.

### 8.6 `support.comment`

Arguments : `org` ; `ticket_id` ; `author` identifiant ; `author_kind` `"agent"` | `"requester"` ;
`visibility` `"public"` | `"internal"`, optionnel, défaut `"public"` ; `body` corps (§2.4). Contrainte
croisée : `author_kind = "requester"` avec `visibility = "internal"` est refusé (`INVALID_ARGUMENT`).

Contrôles :
1. `INVALID_ARGUMENT` ;
2. `NOT_FOUND` ;
3. `FAILED_PRECONDITION` : statut `closed` ou `cancelled` ;
4. `RESOURCE_EXHAUSTED` : le ticket a déjà 200 commentaires.

Effets, dans l'ordre :
1. ajout du commentaire, `seq` = nombre de commentaires avant ajout + 1, `at = maintenant` ;
2. si `author_kind = "agent"`, `visibility = "public"` et `first_response_at = null` :
   `first_response_at = maintenant` (un commentaire interne ne compte jamais comme réponse) ;
3. si `author_kind = "requester"` et statut `pending` ou `resolved` : passage implicite à `open` (§4) ;
4. `updated_at = maintenant`.

Réponse : `{ "ok": true, "ticket_id", "seq": <entier>, "status": <statut après effet>, "first_response_at": <instant | null> }`.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`, `FAILED_PRECONDITION`, `RESOURCE_EXHAUSTED`.

### 8.7 `support.list_comments`

Arguments : `org`, `ticket_id`, `visibility` optionnel (`"public"` | `"internal"`) : filtre ; absent, tous
les commentaires.

Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND`.

Réponse : `{ "ok": true, "ticket_id", "comments": [ { "seq", "author", "author_kind", "visibility", "body", "at" }, ... ] }`,
par `seq` croissant. Le corps est rendu normalisé (sauts de ligne `\n`).

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`.

### 8.8 `support.escalate`

Arguments : `org`, `ticket_id`, `reason` (ligne 1–200).

Contrôles : 1. `INVALID_ARGUMENT` ; 2. `NOT_FOUND` ; 3. `FAILED_PRECONDITION` : statut non actif ;
4. `RESOURCE_EXHAUSTED` : `escalation_level` vaut déjà 3.

Effets : `escalation_level += 1` ; la priorité monte d'un cran (`low → normal → high → urgent`, `urgent`
reste `urgent`) ; ajout de `{ level: <nouveau niveau>, kind: "manual", reason, at: maintenant }` ;
`updated_at = maintenant`. Le statut ne change pas.

Réponse : `{ "ok": true, "ticket_id", "escalation_level", "priority", "sla": <bloc §5.5 après effet> }`.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`, `FAILED_PRECONDITION`, `RESOURCE_EXHAUSTED`.

### 8.9 `support.run_escalations`

Arguments : `org`. Contrôles : `INVALID_ARGUMENT` seulement.

Effet : on parcourt les tickets de l'organisation par `ticket_id` croissant. Un ticket est escaladé
automatiquement si, au moment où on l'examine : son statut est actif, son marqueur d'escalade automatique
est faux, `escalation_level < 3`, et il est en dépassement (§5.4) à *maintenant*. L'escalade automatique
a les effets de §8.8 avec `kind = "auto"` et `reason = "sla_breach"`, puis met le marqueur à vrai. Un
ticket ne subit donc qu'une escalade automatique dans toute sa vie ; un ticket au niveau 3 est ignoré
(et son marqueur reste faux).

Réponse : `{ "ok": true, "escalated": [ { "ticket_id", "escalation_level", "priority" }, ... ] }`, par
`ticket_id` croissant, valeurs après escalade ; tableau vide si rien n'a été escaladé.

Erreurs : `INVALID_ARGUMENT`.

### 8.10 `support.list_tickets`

Arguments (seul `org` est obligatoire) :
- `status` : statut ; `priority` : priorité ; `assignee` : identifiant — filtres d'égalité ;
- `breached` : booléen — `true` ne garde que les tickets en dépassement, `false` que ceux qui ne le sont pas ;
- `limit` : entier 1–100, défaut 20 ;
- `cursor` : identifiant.

Contrôles : `INVALID_ARGUMENT` seulement.

Tri : `ticket_id` croissant (points de code). Pagination par clé : avec `cursor`, seuls les tickets dont
`ticket_id` est **strictement supérieur** à `cursor` sont considérés (le curseur n'a pas besoin d'exister).
Les filtres sont appliqués ; les `limit` premiers tickets retenus sont rendus. `next_cursor` vaut le
`ticket_id` du dernier ticket rendu s'il existe **au moins un autre** ticket retenu après lui, sinon `null`.

Réponse :

    { "ok": true, "tickets": [ { "ticket_id", "title", "status", "priority", "assignee",
        "created_at", "first_response_state", "resolution_state", "resolution_due" }, ... ],
      "next_cursor": <chaîne | null> }

Les trois derniers champs sont ceux du bloc SLA (§5.3, §5.4) calculé à *maintenant*.

Erreurs : `INVALID_ARGUMENT`.

### 8.11 `support.metrics`

Arguments : `org`, `from` (date), `to` (date), tous obligatoires ; contrainte croisée `from ≤ to`.

Contrôles : 1. `INVALID_ARGUMENT` (y compris `from > to`) ; 2. `OUT_OF_RANGE` : la période compte plus de
366 jours (`to − from + 1 > 366`).

Population : les tickets dont la **date locale de création** (`created_at` + décalage de l'organisation)
est comprise entre `from` et `to` inclus. Les états SLA sont calculés à *maintenant*.

Réponse :

    { "ok": true, "from", "to", "created": <entier>,
      "by_status": { "new", "open", "pending", "resolved", "closed", "cancelled" },
      "by_priority": { "low", "normal", "high", "urgent" },
      "first_response": { "met", "breached", "running", "cancelled", "compliance_bp" },
      "resolution": { "met", "breached", "running", "paused", "cancelled", "compliance_bp" },
      "avg_first_response_minutes": <entier | null>, "escalated": <entier>, "reopened": <entier> }

- `by_status`, `by_priority` : effectifs par statut et priorité **courants**, toutes les clés présentes
  (0 compris) ;
- `first_response`, `resolution` : effectifs par état SLA ;
  `compliance_bp = arrondi(met × 10000 / (met + breached))` (§2.5), en points de base, `null` si
  `met + breached = 0` ;
- `avg_first_response_minutes` : sur les tickets ayant `first_response_at`, somme des
  `E(created_at, first_response_at, [])` en secondes, notée `S`, et nombre `n` :
  `arrondi(S / (n × 60))` ; `null` si `n = 0` ;
- `escalated` : tickets avec `escalation_level > 0` ; `reopened` : tickets avec `reopen_count > 0`.

Erreurs : `INVALID_ARGUMENT`, `OUT_OF_RANGE`.

## 9. Lectures exposées aux autres modules (`api`)

L'instance du module expose, en plus des opérations, un objet `api` en lecture seule, destiné au futur
module `reports`. Ces fonctions ne modifient rien et ne passent pas par le protocole ; elles prennent
l'instant de calcul en argument (l'appelant passe le `at` de sa propre requête).

- `api.orgs()` → tableau des `org` ayant un état (au moins une écriture réussie), trié par points de code.
- `api.tickets(org, at)` → tableau, trié par `ticket_id` croissant, d'un objet par ticket de `org`
  (tableau vide si l'organisation est inconnue) :

      { "ticket_id", "requester", "status", "priority", "assignee",
        "escalation_level", "created_at", "first_response_at", "resolved_at",
        "first_response": { "due", "state" },
        "resolution": { "due", "state", "elapsed_minutes" },
        "sla_met": <booléen> }

  Les valeurs sont exactement celles que rendrait `support.get_ticket` à l'instant `at` ; `sla_met` vaut
  `true` si et seulement si aucun des deux états n'est `"breached"` (un ticket en cours, en pause ou annulé
  sans dépassement compte comme respectant le SLA).

## 10. Exemples (calculés par la référence)

Les requêtes suivantes se suivent dans un même état, initialement vide.

**Calendrier** — `at = 2026-11-02T08:00:00Z` :

    → support.set_calendar {"org":"acme","utc_offset_minutes":60,"hours":[
        {"day":"mon","start":"09:00","end":"12:00"},{"day":"mon","start":"13:00","end":"17:00"},
        {"day":"tue","start":"09:00","end":"17:00"},{"day":"wed","start":"09:00","end":"17:00"},
        {"day":"thu","start":"09:00","end":"17:00"},{"day":"fri","start":"09:00","end":"16:00"}]}
    ← {"ok":true,"org":"acme","utc_offset_minutes":60,"hours":[{"day":"mon","start":"09:00","end":"12:00"},
       {"day":"mon","start":"13:00","end":"17:00"},{"day":"tue","start":"09:00","end":"17:00"},
       {"day":"wed","start":"09:00","end":"17:00"},{"day":"thu","start":"09:00","end":"17:00"},
       {"day":"fri","start":"09:00","end":"16:00"}],"weekly_minutes":2280,"holidays":[],
       "policies":[{"priority":"low","first_response_minutes":1440,"resolution_minutes":4800},
       {"priority":"normal","first_response_minutes":480,"resolution_minutes":2400},
       {"priority":"high","first_response_minutes":240,"resolution_minutes":960},
       {"priority":"urgent","first_response_minutes":60,"resolution_minutes":240}]}

    → support.set_calendar {"org":"acme","utc_offset_minutes":60,"hours":[
        {"day":"mon","start":"09:00","end":"12:00"},{"day":"mon","start":"11:00","end":"17:00"}]}
    ← {"ok":false,"error":"CONFLICT"}
    → support.set_calendar {"org":"acme","utc_offset_minutes":60,"hours":[]}
    ← {"ok":false,"error":"FAILED_PRECONDITION"}
    → support.add_holiday {"org":"acme","date":"2026-11-11","label":"  Armistice   1918 "}
    ← {"ok":true,"date":"2026-11-11","label":"Armistice 1918","holiday_count":1}
    → support.add_holiday {"org":"acme","date":"2026-11-11"}
    ← {"ok":false,"error":"ALREADY_EXISTS"}
    → support.set_sla_policy {"org":"acme","priority":"high","first_response_minutes":120,"resolution_minutes":600}
    ← {"ok":true,"priority":"high","first_response_minutes":120,"resolution_minutes":600}
    → support.set_sla_policy {"org":"acme","priority":"high","first_response_minutes":700,"resolution_minutes":600}
    ← {"ok":false,"error":"INVALID_ARGUMENT"}

**Ouverture** — `at = 2026-11-10T14:30:00Z` (mardi 15:30 local) :

    → support.open_ticket {"org":"acme","ticket_id":"T-1","title":"Imprimante   bloquée","requester":"u1",
        "priority":"high","tags":["printer","hw","printer"]}
    ← {"ok":true,"ticket_id":"T-1","title":"Imprimante bloquée","requester":"u1","priority":"high",
       "status":"new","assignee":null,"tags":["hw","printer"],"escalation_level":0,"reopen_count":0,
       "created_at":"2026-11-10T14:30:00Z","updated_at":"2026-11-10T14:30:00Z","first_response_at":null,
       "resolved_at":null,"closed_at":null,"cancelled_at":null,"comment_count":0,
       "sla":{"first_response":{"target_minutes":120,"due":"2026-11-12T08:30:00Z","state":"running"},
              "resolution":{"target_minutes":600,"due":"2026-11-13T08:30:00Z","state":"running","elapsed_minutes":0}},
       "escalations":[]}

(Résolution : 90 min le mardi, mercredi férié, 480 min le jeudi, 30 min le vendredi → vendredi 09:30 local.)

**Cycle de vie** (les heures abrégées `14:40Z` sont celles du 2026-11-10) :

    at 14:40Z  → support.transition {"org":"acme","ticket_id":"T-1","to":"open"}
               ← {"ok":false,"error":"FAILED_PRECONDITION"}          (pas d'assignee)
    at 14:41Z  → support.transition {"org":"acme","ticket_id":"T-1","to":"resolved"}
               ← {"ok":false,"error":"FAILED_PRECONDITION"}          (new → resolved permis, mais pas de première réponse)
    at 14:45Z  → support.assign {"org":"acme","ticket_id":"T-1","assignee":"agent7"}
               ← {"ok":true,"ticket_id":"T-1","assignee":"agent7","status":"open"}
    at 14:46Z  → support.assign {"org":"acme","ticket_id":"T-1","assignee":"agent7"}
               ← {"ok":false,"error":"CONFLICT"}
    at 15:00Z  → support.comment {"org":"acme","ticket_id":"T-1","author":"agent7","author_kind":"agent",
                   "visibility":"internal","body":"regarder le tiroir"}
               ← {"ok":true,"ticket_id":"T-1","seq":1,"status":"open","first_response_at":null}
    at 15:10Z  → support.comment {"org":"acme","ticket_id":"T-1","author":"agent7","author_kind":"agent",
                   "body":"Bonjour,\r\nPouvez-vous redémarrer ?  "}
               ← {"ok":true,"ticket_id":"T-1","seq":2,"status":"open","first_response_at":"2026-11-10T15:10:00Z"}
    at 15:11Z  → support.transition {"org":"acme","ticket_id":"T-1","to":"pending"}
               ← {"ok":true,"ticket_id":"T-1","from":"open","status":"pending",
                  "sla":{"first_response":{"target_minutes":120,"due":"2026-11-12T08:30:00Z","state":"met"},
                         "resolution":{"target_minutes":600,"due":null,"state":"paused","elapsed_minutes":41}}}

Le jeudi 2026-11-12 à 10:00Z (11:00 local), le demandeur répond ; le ticket repart et l'échéance de
résolution est repoussée de la durée ouvrée de la pause : il restait 600 − 41 = 559 minutes, soit 360 le
jeudi (11:00–17:00) et 199 le vendredi → vendredi 12:19 local.

    at 2026-11-12T10:00:00Z → support.comment {"org":"acme","ticket_id":"T-1","author":"u1",
                                "author_kind":"requester","body":"Toujours bloquée."}
                            ← {"ok":true,"ticket_id":"T-1","seq":3,"status":"open","first_response_at":"2026-11-10T15:10:00Z"}
    at 2026-11-12T10:00:00Z → support.get_ticket {"org":"acme","ticket_id":"T-1"}
                            ← {... "status":"open", "updated_at":"2026-11-12T10:00:00Z", "comment_count":3,
                               "sla":{"first_response":{"target_minutes":120,"due":"2026-11-12T08:30:00Z","state":"met"},
                                      "resolution":{"target_minutes":600,"due":"2026-11-13T11:19:00Z","state":"running","elapsed_minutes":41}} ...}
    at 2026-11-12T10:05:00Z → support.escalate {"org":"acme","ticket_id":"T-1","reason":"client VIP"}
                            ← {"ok":true,"ticket_id":"T-1","escalation_level":1,"priority":"urgent",
                               "sla":{"first_response":{"target_minutes":60,"due":"2026-11-10T15:30:00Z","state":"met"},
                                      "resolution":{"target_minutes":240,"due":"2026-11-12T13:19:00Z","state":"running","elapsed_minutes":46}}}
    at 2026-11-12T10:06:00Z → support.transition {..."to":"resolved"}
                            ← {"ok":true,"ticket_id":"T-1","from":"open","status":"resolved",
                               "sla":{"first_response":{...,"state":"met"},
                                      "resolution":{"target_minutes":240,"due":"2026-11-12T13:19:00Z","state":"met","elapsed_minutes":47}}}
    at 2026-11-12T10:07:00Z → support.comment {..."author":"u1","author_kind":"requester","body":"merci"}
                            ← {"ok":true,"ticket_id":"T-1","seq":4,"status":"open","first_response_at":"2026-11-10T15:10:00Z"}
    at 2026-11-12T10:08:00Z → support.transition {..."to":"resolved"}
                            ← {"ok":true,"ticket_id":"T-1","from":"open","status":"resolved",
                               "sla":{"first_response":{"target_minutes":60,"due":"2026-11-10T15:30:00Z","state":"met"},
                                      "resolution":{"target_minutes":240,"due":"2026-11-12T13:20:00Z","state":"met","elapsed_minutes":48}}}
    at 2026-11-12T10:09:00Z → support.transition {..."to":"closed"}
                            ← {"ok":true,"ticket_id":"T-1","from":"resolved","status":"closed","sla":{...même bloc...}}
    at 2026-11-12T10:10:00Z → support.comment {..."author":"u1","author_kind":"requester","body":"encore"}
                            ← {"ok":false,"error":"FAILED_PRECONDITION"}
    at 2026-11-12T10:10:00Z → support.list_comments {"org":"acme","ticket_id":"T-1","visibility":"public"}
                            ← {"ok":true,"ticket_id":"T-1","comments":[
                                 {"seq":2,"author":"agent7","author_kind":"agent","visibility":"public","body":"Bonjour,\nPouvez-vous redémarrer ?","at":"2026-11-10T15:10:00Z"},
                                 {"seq":3,"author":"u1","author_kind":"requester","visibility":"public","body":"Toujours bloquée.","at":"2026-11-12T10:00:00Z"},
                                 {"seq":4,"author":"u1","author_kind":"requester","visibility":"public","body":"merci","at":"2026-11-12T10:07:00Z"}]}

La minute passée en `resolved` (10:06 → 10:07) est une pause : l'échéance recule d'une minute (13:20Z) et
`elapsed_minutes` vaut 48 et non 49.

**Escalade automatique, liste, indicateurs** :

    at 2026-11-12T11:00:00Z → support.open_ticket {"org":"acme","ticket_id":"T-2","title":"Accès VPN","requester":"u2","priority":"low"}
                            ← {... "sla":{"first_response":{"target_minutes":1440,"due":"2026-11-17T13:00:00Z","state":"running"},
                                      "resolution":{"target_minutes":4800,"due":"2026-11-26T15:00:00Z","state":"running","elapsed_minutes":0}} ...}
    at 2026-11-12T11:00:00Z → support.open_ticket {"org":"acme","ticket_id":"T-3","title":"Écran","requester":"u2","priority":"urgent"}
    at 2026-11-13T15:00:00Z → support.run_escalations {"org":"acme"}
                            ← {"ok":true,"escalated":[{"ticket_id":"T-3","escalation_level":1,"priority":"urgent"}]}
    at 2026-11-13T15:00:00Z → support.run_escalations {"org":"acme"}
                            ← {"ok":true,"escalated":[]}
    at 2026-11-13T15:00:00Z → support.list_tickets {"org":"acme","limit":2}
                            ← {"ok":true,"tickets":[
                                 {"ticket_id":"T-1","title":"Imprimante bloquée","status":"closed","priority":"urgent","assignee":"agent7",
                                  "created_at":"2026-11-10T14:30:00Z","first_response_state":"met","resolution_state":"met","resolution_due":"2026-11-12T13:20:00Z"},
                                 {"ticket_id":"T-2","title":"Accès VPN","status":"new","priority":"low","assignee":null,
                                  "created_at":"2026-11-12T11:00:00Z","first_response_state":"running","resolution_state":"running","resolution_due":"2026-11-26T15:00:00Z"}],
                               "next_cursor":"T-2"}
    at 2026-11-13T15:00:00Z → support.list_tickets {"org":"acme","breached":true}
                            ← {"ok":true,"tickets":[{"ticket_id":"T-3","title":"Écran","status":"new","priority":"urgent","assignee":null,
                                  "created_at":"2026-11-12T11:00:00Z","first_response_state":"breached","resolution_state":"breached",
                                  "resolution_due":"2026-11-12T15:00:00Z"}],"next_cursor":null}
    at 2026-11-13T15:00:00Z → support.metrics {"org":"acme","from":"2026-11-01","to":"2026-11-30"}
                            ← {"ok":true,"from":"2026-11-01","to":"2026-11-30","created":3,
                               "by_status":{"new":2,"open":0,"pending":0,"resolved":0,"closed":1,"cancelled":0},
                               "by_priority":{"low":1,"normal":0,"high":0,"urgent":2},
                               "first_response":{"met":1,"breached":1,"running":1,"cancelled":0,"compliance_bp":5000},
                               "resolution":{"met":1,"breached":1,"running":1,"paused":0,"cancelled":0,"compliance_bp":5000},
                               "avg_first_response_minutes":40,"escalated":2,"reopened":1}
    at 2026-11-13T15:00:00Z → support.metrics {"org":"acme","from":"2026-01-01","to":"2027-01-02"}
                            ← {"ok":false,"error":"OUT_OF_RANGE"}
    at 2026-11-13T15:00:00Z → support.get_ticket {"org":"acme","ticket_id":"T-3","extra":1}
                            ← {"ok":false,"error":"INVALID_ARGUMENT"}
    at 2026-11-13T15:00:00Z → support.remove_holiday {"org":"acme","date":"2026-11-12"}
                            ← {"ok":false,"error":"NOT_FOUND"}

(`T-1` a été créé à 15:30 local et a reçu sa première réponse à 16:10 local : 40 minutes ouvrées.)

## 11. Récapitulatif des codes d'erreur

| opération | codes possibles |
|---|---|
| `set_calendar` | INVALID_ARGUMENT, CONFLICT, FAILED_PRECONDITION |
| `add_holiday` | INVALID_ARGUMENT, ALREADY_EXISTS, RESOURCE_EXHAUSTED |
| `remove_holiday` | INVALID_ARGUMENT, NOT_FOUND |
| `set_sla_policy` | INVALID_ARGUMENT |
| `get_calendar` | INVALID_ARGUMENT |
| `open_ticket` | INVALID_ARGUMENT, ALREADY_EXISTS, RESOURCE_EXHAUSTED |
| `get_ticket` | INVALID_ARGUMENT, NOT_FOUND |
| `assign` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION, CONFLICT |
| `transition` | INVALID_ARGUMENT, NOT_FOUND, CONFLICT, FAILED_PRECONDITION |
| `set_priority` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION, CONFLICT |
| `comment` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION, RESOURCE_EXHAUSTED |
| `list_comments` | INVALID_ARGUMENT, NOT_FOUND |
| `escalate` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION, RESOURCE_EXHAUSTED |
| `run_escalations` | INVALID_ARGUMENT |
| `list_tickets` | INVALID_ARGUMENT |
| `metrics` | INVALID_ARGUMENT, OUT_OF_RANGE |
