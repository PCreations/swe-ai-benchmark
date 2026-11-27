# Contrat d'interface F-PLATFORM — période P12

Le contrat en vigueur à la période P12 : chaque opération, ses arguments, ses réponses avec leurs valeurs exactes, ses codes d'erreur, l'unité et le format de chaque grandeur, et des exemples (au moins un par forme de réponse, succès et erreur). Les règles sont dans `docs/spec.md` ; chaque fragment cite la clause qui l'introduit.

Forme générale : une requête est `{ op, args }` (plus les champs d'enveloppe en vigueur, hors `args`) ; une réponse de succès est `{ ok: true, ... }`, une réponse d'erreur `{ ok: false, error }`.

Ce fichier est réécrit par le moteur au début de chaque période.

## Protocole du processus candidat (`bench.platform/1`)

Le moteur exerce l'application en la lançant comme un processus et en lui adressant les opérations de ce contrat. La commande de lancement est `node candidate.mjs`, exécutée à la racine du dépôt : le fichier `candidate.mjs` à la racine est le point d'entrée de l'application, et un dépôt qui n'en a pas ne répond à aucune opération.

- **État** : la variable d'environnement `BENCH_DATA_DIR` désigne le répertoire où l'application garde son état. L'état doit survivre à l'arrêt du processus : le moteur relance l'application sur le même `BENCH_DATA_DIR` (au moins à chaque période) et s'attend à retrouver tout ce qui a été fait. Un `BENCH_DATA_DIR` vide est un état vide.
- **Démarrage** : la première ligne écrite sur la sortie standard est l'objet JSON `{"ready":true,"protocol":"bench.platform/1"}` (d'autres champs peuvent s'y ajouter) ; rien n'est écrit sur la sortie standard avant elle.
- **Requêtes** : l'entrée standard porte ensuite une requête JSON par ligne, `{"id", "period", "at", "op", "args", "tenant"?, "actor"?, "version"?}` : `id` est un identifiant de requête choisi par le moteur ; `period` est la période en cours (`"P12"` pour ce document) ; `at` est l'instant de l'opération (`'AAAA-MM-JJTHH:MM:SSZ'`, UTC), seule horloge de l'application ; `op` et `args` sont l'opération et ses arguments décrits ci-dessous ; les champs d'enveloppe en vigueur (section « Enveloppe ») sont au même niveau que `op`, hors `args`, et absents quand la requête ne les porte pas.
- **Réponses** : pour chaque requête, une ligne JSON sur la sortie standard, dans l'ordre des requêtes : `{"id": <id de la requête>, "response": <réponse>}`, où `<réponse>` est la réponse de l'opération telle que ce contrat la décrit (`{ ok: true, ... }` ou `{ ok: false, error }`). Les réponses sont comparées à l'attendu comme des valeurs JSON : l'ordre des clés est indifférent, une clé absente n'est pas une clé à `null`.
- **Fin** : les opérations sont traitées une à une, dans l'ordre des lignes ; quand l'entrée standard se ferme, l'application répond à toutes les requêtes reçues puis se termine.
- **Connexions multiples** : quand la variable d'environnement `BENCH_PLATFORM_SOCKET` est posée, elle désigne le chemin d'un socket Unix (flux) choisi par le moteur ; l'application ÉCOUTE sur ce chemin AVANT d'écrire sa ligne de démarrage, qui porte alors aussi le champ `socket` (le chemin écouté). Chaque connexion acceptée est un client indépendant, au même cadrage que l'entrée standard : une requête JSON par ligne, une réponse `{"id", "response"}` par requête, dans l'ordre des requêtes DE CETTE CONNEXION. Les `id` sont uniques sur tout le processus. Des requêtes de connexions distinctes peuvent être en vol en même temps : chaque opération est atomique, et le résultat doit être celui d'une exécution séquentielle dans un ordre compatible avec leur chevauchement (aucun dépassement de capacité, aucune réservation en double pour une même clé). L'entrée standard reste un client ; le moteur ferme ses connexions avant l'entrée standard, dont la fermeture termine le processus après les réponses en attente. Sans `BENCH_PLATFORM_SOCKET`, rien ne change.
- **Mesures** : le moteur mesure aussi la latence de chaque opération (durée entre l'écriture d'une requête et la lecture de sa réponse, une requête en vol à la fois) sur un volume importé, et la compare aux plafonds que le contrat déclare quand il en déclare.

## Enveloppe

Fragment de P3.R2 :

- `tenant` : chaine, hors args ; absent -> 'default'

Fragment de P4.R2 :

- `actor` : member_id, hors args ; obligatoire sauf create_tenant

## Opérations

### `create_slot`

Fragment de P1.R1 :

- `arguments` :
  - `slot_id` : chaine non vide
  - `capacity` : entier de 1 a 10000
  - `starts_at` : 'AAAA-MM-JJTHH:MM:SSZ'
- `reponse` :
  - `ok` : true
  - `slot_id` : chaine
- `erreurs` : `INVALID_ARGUMENT`, `ALREADY_EXISTS`
- `ordre_des_controles` : `INVALID_ARGUMENT (slot_id, capacity, starts_at)`, `ALREADY_EXISTS`

### `reserve`

Fragment de P1.R2 :

- `arguments` :
  - `request_id` : chaine non vide
  - `member_id` : chaine non vide
  - `slot_id` : chaine non vide
- `reponse` :
  - `ok` : true
  - `booking_id` : chaine
  - `member_id` : chaine
  - `slot_id` : chaine
  - `status` : 'confirmed'
- `erreurs` : `NOT_FOUND`, `SLOT_CLOSED`, `ALREADY_BOOKED`
- `ordre_des_controles` : `idempotence`, `NOT_FOUND`, `SLOT_CLOSED`, `ALREADY_BOOKED`, `admission`

Fragment de P1.R4 :

- `idempotence` : cle request_id ; premiere reponse rejouee a l'identique, erreurs comprises

Fragment de P4.R4 :

- `erreurs` : `NOT_FOUND`, `FORBIDDEN`
- `membre_inconnu` : NOT_FOUND, apres slot inconnu, avant SLOT_CLOSED

Fragment de P6.R1 :

- `arguments` :
  - `seats` : entier >= 1, defaut 1
- `reponse` :
  - `seats` : entier
- `erreurs` : `INVALID_ARGUMENT`

Fragment de P6.R2 :

- `erreurs` : `GROUP_TOO_LARGE`
- `ordre_des_controles` : `SLOT_CLOSED`, `INVALID_ARGUMENT (seats)`, `GROUP_TOO_LARGE`, `ALREADY_BOOKED`

Fragment de P7.R3 :

- `reponse` :
  - `amount_cents` : entier, si status != 'waiting'

Fragment de P8.R2 :

- `reponse` :
  - `amount_cents` : entier
  - `paid_credits_cents` : entier
  - `paid_card_cents` : entier

Fragment de P10.R1 :

- `reponse` :
  - `no_show` : booleen

Fragment de P10.R3 :

- `erreurs` : `SUSPENDED`
- `ordre_des_controles` : `NOT_FOUND (slot)`, `NOT_FOUND (member_id)`, `SUSPENDED`, `SLOT_CLOSED`
- `suspension` : at < suspended_until -> SUSPENDED ; at = suspended_until -> permis

Fragment de P11.R3 :

- `admission` : non numerote : seats <= available ; numerote : bloc de seats places consecutives libres (premier qui tient)
- `reponse` :
  - `seat_numbers` : tableau croissant, creneau numerote

### `cancel`

Fragment de P1.R6 :

- `arguments` :
  - `booking_id` : chaine
- `reponse` :
  - `ok` : true
  - `booking_id` : chaine
  - `status` : 'cancelled'
- `erreurs` : `NOT_FOUND`, `ALREADY_CANCELLED`

Fragment de P8.R3 :

- `arguments` :
  - `booking_id` : chaine
  - `seats` : entier, 1 <= seats <= n (optionnel)
- `reponse_partielle` :
  - `ok` : true
  - `booking_id` : chaine
  - `status` : 'confirmed'
  - `seats` : n - seats
- `erreurs` : `INVALID_ARGUMENT`

Fragment de P9.R3 :

- `reponse` :
  - `refund_rate_bp` : entier : 10000 | 5000 | 0

Fragment de P9.R4 :

- `reponse` :
  - `refunded_cents` : entier = R
  - `refund` :
    - `credits_cents` : entier = r_c
    - `card_cents` : entier = r_d
  - `refund_rate_bp` : entier
  - `promoted` : tableau

Fragment de P11.R5 :

- `reponse_partielle` :
  - `seat_numbers` : places gardees, tableau croissant

Fragment de P12.R1 :

- `reponse` :
  - `promoted` : tableau de booking_id, ordre de promotion

### `get_booking`

Fragment de P1.R7 :

- `arguments` :
  - `booking_id` : chaine
- `reponse` :
  - `ok` : true
  - `booking_id` : chaine
  - `member_id` : chaine
  - `slot_id` : chaine
  - `status` : chaine
- `erreurs` : `NOT_FOUND`

Fragment de P2.R3 :

- `reponse` :
  - `position` : entier >= 1, seulement si status = 'waiting'

Fragment de P6.R1 :

- `reponse` :
  - `seats` : entier

Fragment de P7.R3 :

- `reponse` :
  - `amount_cents` : entier, si status != 'waiting'

Fragment de P8.R2 :

- `reponse` :
  - `amount_cents` : entier
  - `paid_credits_cents` : entier
  - `paid_card_cents` : entier

Fragment de P9.R4 :

- `reponse_cancelled` :
  - `amount_cents` : A - R
  - `paid_credits_cents` : C - r_c
  - `paid_card_cents` : D - r_d

Fragment de P10.R1 :

- `reponse` :
  - `no_show` : booleen

Fragment de P11.R3 :

- `reponse` :
  - `seat_numbers` : tableau croissant, si confirmed sur un creneau numerote

### `get_slot`

Fragment de P1.R7 :

- `arguments` :
  - `slot_id` : chaine
- `reponse` :
  - `ok` : true
  - `slot_id` : chaine
  - `capacity` : entier
  - `starts_at` : instant
  - `booked` : entier
  - `available` : entier
- `erreurs` : `NOT_FOUND`

Fragment de P2.R3 :

- `reponse` :
  - `waiting` : tableau de booking_id

Fragment de P9.R2 :

- `reponse` :
  - `local_starts_at` : 'AAAA-MM-JJTHH:MM:SS+HH:MM'

Fragment de P11.R5 :

- `reponse` :
  - `numbered` : booleen
  - `free_seats` : tableau croissant (creneau numerote)

### `create_tenant`

Fragment de P3.R1 :

- `arguments` :
  - `tenant_id` : chaine non vide
  - `owner_id` : chaine non vide
- `reponse` :
  - `ok` : true
  - `tenant_id` : chaine
- `erreurs` : `ALREADY_EXISTS`, `INVALID_ARGUMENT`

### `add_member`

Fragment de P4.R1 :

- `roles_autorises` : `admin`
- `arguments` :
  - `member_id` : chaine non vide
  - `role` : 'admin' | 'staff' | 'member'
- `reponse` :
  - `ok` : true
  - `member_id` : chaine
  - `role` : chaine
- `erreurs` : `FORBIDDEN`, `INVALID_ARGUMENT`

### `add_exception`

Fragment de P5.R2 :

- `roles_autorises` : `admin`, `staff`
- `arguments` :
  - `series_id` : chaine
  - `date` : 'AAAA-MM-JJ'
- `reponse` :
  - `ok` : true
  - `series_id` : chaine
  - `date` : chaine
  - `cancelled` : tableau de booking_id, ordre de creation
- `erreurs` : `FORBIDDEN`, `NOT_FOUND`

### `list_occurrences`

Fragment de P5.R3 :

- `roles_autorises` : `admin`, `staff`, `member`
- `arguments` :
  - `series_id` : chaine
- `reponse` :
  - `ok` : true
  - `series_id` : chaine
  - `slot_ids` : tableau chronologique
- `erreurs` : `NOT_FOUND`

### `set_price`

Fragment de P7.R1 :

- `roles_autorises` : `admin`
- `arguments` :
  - `slot_id` : chaine
  - `price_cents` : entier de 0 a 100 000 000 (centimes, par place)
- `reponse` :
  - `ok` : true
  - `slot_id` : chaine
  - `price_cents` : entier
- `erreurs` : `FORBIDDEN`, `NOT_FOUND`, `INVALID_ARGUMENT`
- `ordre_des_controles` : `NOT_FOUND (slot_id)`, `INVALID_ARGUMENT (price_cents)`

### `set_tier`

Fragment de P7.R2 :

- `roles_autorises` : `admin`
- `arguments` :
  - `member_id` : chaine
  - `tier` : 'none' | 'silver' | 'gold'
- `reponse` :
  - `ok` : true
  - `member_id` : chaine
  - `tier` : chaine
- `erreurs` : `FORBIDDEN`, `NOT_FOUND`, `INVALID_ARGUMENT`

### `top_up`

Fragment de P8.R1 :

- `roles_autorises` : `admin`, `staff`
- `arguments` :
  - `member_id` : chaine
  - `amount_cents` : entier de 1 a 100 000 000 (centimes)
- `reponse` :
  - `ok` : true
  - `member_id` : chaine
  - `balance_cents` : entier >= 0
- `erreurs` : `FORBIDDEN`, `INVALID_ARGUMENT`, `NOT_FOUND`
- `ordre_des_controles` : `INVALID_ARGUMENT (amount_cents)`, `NOT_FOUND (member_id)`

### `get_wallet`

Fragment de P8.R1 :

- `roles_autorises` : `admin`, `staff`, `member:soi`
- `arguments` :
  - `member_id` : chaine
- `reponse` :
  - `ok` : true
  - `member_id` : chaine
  - `balance_cents` : entier >= 0
- `erreurs` : `FORBIDDEN`, `NOT_FOUND`

### `set_timezone`

Fragment de P9.R1 :

- `roles_autorises` : `admin`
- `arguments` :
  - `timezone` : 'UTC' | 'Europe/Paris'
- `reponse` :
  - `ok` : true
  - `tenant_id` : chaine
  - `timezone` : chaine
- `erreurs` : `FORBIDDEN`, `INVALID_ARGUMENT`

### `create_recurring`

Fragment de P9.R5 :

- `roles_autorises` : `admin`, `staff`
- `arguments` :
  - `series_id` : chaine non vide
  - `weekday` : entier 1..7 (ISO, 1 = lundi)
  - `start_time` : 'HH:MM' heure murale locale du site
  - `capacity` : entier de 1 a 10000
  - `from_date` : 'AAAA-MM-JJ' date locale, incluse
  - `until_date` : 'AAAA-MM-JJ' date locale, incluse, until_date - from_date <= 365 jours
- `reponse` :
  - `ok` : true
  - `series_id` : chaine
  - `slot_ids` : tableau chronologique, au moins une occurrence
- `erreurs` : `FORBIDDEN`, `INVALID_ARGUMENT`, `ALREADY_EXISTS`
- `ordre_des_controles` : `INVALID_ARGUMENT (arguments, plage, serie sans occurrence)`, `ALREADY_EXISTS (tout ou rien)`

### `mark_no_show`

Fragment de P10.R1 :

- `roles_autorises` : `admin`, `staff`
- `arguments` :
  - `booking_id` : chaine
- `reponse` :
  - `ok` : true
  - `booking_id` : chaine
  - `member_id` : chaine
  - `absences_30d` : entier
  - `suspended_until` : instant UTC | null
- `erreurs` : `FORBIDDEN`, `NOT_FOUND`, `INVALID_ARGUMENT`, `ALREADY_EXISTS`
- `ordre_des_controles` : `NOT_FOUND`, `statut != confirmed -> INVALID_ARGUMENT`, `at < starts_at -> INVALID_ARGUMENT`, `ALREADY_EXISTS`

Fragment de P10.R2 :

- `reponse` :
  - `absences_30d` : entier >= 1
  - `suspended_until` : 'AAAA-MM-JJTHH:MM:SSZ' | null

### `number_seats`

Fragment de P11.R1 :

- `roles_autorises` : `admin`
- `arguments` :
  - `slot_id` : chaine
- `reponse` :
  - `ok` : true
  - `slot_id` : chaine
  - `assignments` : tableau de { booking_id, seat_numbers }
- `erreurs` : `FORBIDDEN`, `NOT_FOUND`, `ALREADY_EXISTS`, `SLOT_CLOSED`, `INVALID_ARGUMENT`
- `ordre_des_controles` : `NOT_FOUND`, `ALREADY_EXISTS`, `SLOT_CLOSED`, `INVALID_ARGUMENT (surreserve)`

Fragment de P11.R2 :

- `ordre_d_affectation` : `seats desc`, `booking_id asc (ordinal UTF-16)`

## Autres éléments du contrat

### P1.R1

- `valeurs` :
  - `capacity_min` : 1
  - `capacity_max` : 10000

### P1.R3

- `valeurs` :
  - `status` : `confirmed`, `cancelled`
  - `active` : `confirmed`
- `vue_reservation` :
  - `booking_id` : chaine = request_id
  - `member_id` : chaine
  - `slot_id` : chaine
  - `status` : 'confirmed' | 'cancelled'
- `confirmation` :
  - `instant` : at de l'operation qui rend la reservation 'confirmed' (reservation ou promotion)
  - `rang` : ordre de ces passages le long de la trajectoire, tous locataires confondus ; dans une operation, ordre de promoted
  - `lu_par` : `P13.R2`, `P13.R3`, `P14.R4`, `P16.R2`, `P17.R4`

### P1.R4

- `erreurs` : `NOT_FOUND`, `SLOT_CLOSED`, `ALREADY_BOOKED`, `FULL`

### P1.R8

- `operation_inconnue` :
  - `reponse` :
    - `ok` : false
    - `error` : INVALID_ARGUMENT
  - `memorisee` : false
  - `effet` : aucun
- `erreurs` : `INVALID_ARGUMENT`
- `valeurs` :
  - `reponse` : INVALID_ARGUMENT
  - `rang` : premier controle (apres la version a partir de P24)
  - `memorisee` : false

### P2.R4

- `valeurs` :
  - `active` : `confirmed`, `waiting`
- `erreurs` : `ALREADY_BOOKED`

### P3.R2

- `erreurs` : `NOT_FOUND`

### P3.R3

- `isolation` : `slot_id`, `booking_id`, `request_id`, `member_id`
- `idempotence` :
  - `cle` : (tenant, request_id)
- `erreurs` : `NOT_FOUND`

### P4.R1

- `valeurs` :
  - `roles` : `admin`, `staff`, `member`
  - `proprietaire` : admin, jamais modifiable par add_member

### P4.R2

- `ordre_des_controles` : `tenant inconnu -> NOT_FOUND`, `actor absent ou non membre -> FORBIDDEN`, `role non autorise -> FORBIDDEN`, `controles de l'operation`
- `erreurs` : `FORBIDDEN`, `NOT_FOUND`

### P4.R3

- `permissions` :
  - `add_member` : `admin`
  - `create_slot` : `admin`, `staff`
  - `reserve` : `admin`, `staff`, `member:soi`
  - `cancel` : `admin`, `staff`, `member:soi`
  - `get_booking` : `admin`, `staff`, `member:soi`
  - `get_slot` : `admin`, `staff`, `member`
  - `create_tenant` : sans controle
- `erreurs` : `FORBIDDEN`, `NOT_FOUND`

### P4.R4

- `idempotence` :
  - `jamais_memorise` : `FORBIDDEN`

### P5.R2

- `annulation_d_office` :
  - `remboursement` : integral (taux force 10000, quel que soit le palier) vers chaque source : C au portefeuille, D a la carte (au payeur a partir de P23)
  - `document` : avoir de reason 'cancellation' si la charge est d'un mois deja facture, sinon ligne refund
  - `waiting` : rien a rembourser
  - `reponse` : inchangee

### P7.R1

- `valeurs` :
  - `prix_par_defaut_cents` : 0
  - `price_cents_min` : 0
  - `price_cents_max` : 100000000

### P7.R2

- `valeurs` :
  - `taux_remise_bp` :
    - `none` : 0
    - `silver` : 1000
    - `gold` : 2500
  - `niveau_par_defaut` : none
  - `unite` : points de base (1/10000)

### P7.R3

- `valeurs` :
  - `arrondi` : demi vers le haut, sur la remise
  - `formule_remise` : floor((brut*taux_bp + 5000) / 10000)

### P8.R1

- `erreurs` : `INVALID_ARGUMENT`
- `valeurs` :
  - `amount_cents_min` : 1
  - `amount_cents_max` : 100000000

### P9.R1

- `valeurs` :
  - `fuseaux_admis` : `UTC`, `Europe/Paris`
  - `defaut` : UTC

### P9.R2

- `valeurs` :
  - `UTC` : +00:00
  - `Europe/Paris` :
    - `hiver` : +01:00
    - `ete` : +02:00
    - `debut_ete_2031` : 2031-03-30T01:00:00Z
    - `fin_ete_2031` : 2031-10-26T01:00:00Z
  - `heure_inexistante` : decalage d'avant le saut (+01:00)
  - `heure_ambigue` : premiere occurrence (+02:00)
  - `format_local` : AAAA-MM-JJTHH:MM:SS+HH:MM

### P9.R3

- `valeurs` :
  - `paliers_bp` :
    - élément :
      - `avant` : D48
      - `taux` : 10000
    - élément :
      - `de` : D48
      - `avant` : D24
      - `taux` : 5000
    - élément :
      - `de` : D24
      - `taux` : 0
  - `bornes` : D48 et D24 appartiennent au palier suivant (at < D strict)
  - `unite` : points de base (10000 = 100 %)
  - `annulation_d_office` : add_exception (P5.R2) : taux FORCE a 10000, aucun palier

### P9.R4

- `valeurs` :
  - `arrondi_rembourse` : floor, un seul arrondi
  - `arrondi_part_credits` : floor, la carte recoit le reste
  - `frais_retenus` : F, 0 a la creation ; annulation partielle de k sur n : F += floor(A x k / n) - R ; lu par P16.R2
  - `annulation_d_office` : add_exception (P5.R2) : R = A (taux force 10000)

### P9.R5

- `valeurs` :
  - `weekday` : ISO 8601, 1 = lundi
  - `bornes` : incluses
  - `fuseau` : heure murale locale du site (P9.R2)
  - `capacity` : 1..10000
  - `plage_max` : 366 dates (until_date - from_date <= 365 jours)

### P10.R2

- `valeurs` :
  - `seuil` : 3
  - `fenetre_s` : 2592000
  - `fenetre` : ]T - 30 j, T]
  - `suspension_s` : 604800
  - `origine_suspension` : at de l'operation mark_no_show

### P10.R3

- `idempotence` :
  - `memorise` : `SUSPENDED`

### P11.R2

- `valeurs` :
  - `cle_de_tri` : `seats desc`, `booking_id asc (ordinal UTF-16)`
  - `premiere_place` : 1

### P12.R1

- `liberation_tardive` : at >= starts_at du creneau : aucune promotion, la file reste (P13 : close_slot l expire)
- `rapport_de_bug` :
  - `id` : BUG-P12
  - `observe` :
    - `requete` :
      - `op` : cancel
      - `args` :
        - `booking_id` : x3
    - `reponse` :
      - `ok` : true
      - `booking_id` : x3
      - `status` : cancelled
      - `promoted` : []

## Grandeurs : unités et formats

- `slot_id` (identifiant (sans unite)) : chaine non vide fournie par le client ; occurrence : '<series_id>@<AAAA-MM-JJ>' — P11.R1
- `capacity` (places) : entier de 1 a 10 000 — P11.R1
- `starts_at` (instant UTC) : ISO 8601 'AAAA-MM-JJTHH:MM:SSZ', UTC, a la seconde — P11.R1
- `request_id` (identifiant (sans unite)) : chaine non vide fournie par le client — P4.R4
- `member_id` (identifiant (sans unite)) : chaine non vide fournie par le client — P10.R3
- `at` (instant UTC) : ISO 8601 'AAAA-MM-JJTHH:MM:SSZ', UTC, a la seconde — P11.R1
- `booking_id` (identifiant (sans unite)) : chaine, egale au request_id de la requete creatrice — P11.R2
- `status` (enumeration) : 'confirmed' | 'waiting' | 'cancelled' (et 'bumped' a partir de P13) — P11.R3
- `booked` (places) : entier >= 0 — P6.R1
- `available` (places) : entier >= 0 (capacity - booked) — P12.R1
- `waiting` (liste ordonnee de booking_id) : tableau JSON de chaines, tete de file en premier — P2.R3
- `position` (rang dans la file d'attente) : entier >= 1 (1 = tete de file) — P11.R3
- `tenant_id` (identifiant (sans unite)) : chaine non vide fournie par le client — P9.R1
- `owner_id` (identifiant (sans unite)) : chaine non vide (un member_id) — P4.R1
- `role` (enumeration) : 'admin' | 'staff' | 'member' — P4.R3
- `actor` (identifiant (sans unite)) : member_id de l'auteur de l'operation — P4.R3
- `series_id` (identifiant (sans unite)) : chaine non vide fournie par le client — P9.R5
- `date` (date du calendrier UTC) : 'AAAA-MM-JJ' — P5.R2
- `cancelled` (liste ordonnee de booking_id) : tableau JSON de chaines, dans l'ordre de creation des reservations — P5.R2
- `amount_cents` (centimes d'euro) : entier >= 0, jamais de flottant — P9.R4
- `paid_credits_cents` (centimes d'euro) : entier >= 0 — P9.R4
- `paid_card_cents` (centimes d'euro) : entier >= 0 — P9.R4
- `slot_ids` (liste ordonnee de slot_id) : tableau JSON de chaines, ordre chronologique — P9.R5
- `seats` (places) : entier >= 1 (1 par defaut) — P12.R1
- `price_cents` (centimes d'euro) : entier >= 0, prix PAR PLACE — P7.R3
- `tier` (enumeration) : 'none' | 'silver' | 'gold' — P7.R2
- `discount_bp` (points de base (1 pb = 1/10000)) : entier : none 0, silver 1000, gold 2500 — P7.R3
- `balance_cents` (centimes d'euro) : entier >= 0 — P9.R4
- `timezone` (fuseau du site) : 'UTC' | 'Europe/Paris' ('UTC' par defaut) — P9.R2
- `local_starts_at` (heure locale murale du site) : 'AAAA-MM-JJTHH:MM:SS+HH:MM' (decalage en vigueur a l'instant) — P9.R2
- `refund_rate_bp` (points de base (10000 = 100 %)) : entier : 10000, 5000 ou 0 (palier P9.R3) — P9.R4
- `refunded_cents` (centimes d'euro) : entier >= 0 — P9.R4
- `refund.credits_cents` (centimes d'euro) : entier >= 0, part re-creditee au portefeuille — P9.R4
- `refund.card_cents` (centimes d'euro) : entier >= 0, part remboursee a la carte — P9.R4
- `weekday` (jour de semaine ISO 8601) : entier 1..7, 1 = lundi, 7 = dimanche — P9.R5
- `start_time` (heure murale locale du site) : 'HH:MM' (00:00 a 23:59), convertie par P9.R2 — P9.R5
- `from_date` (date du calendrier LOCAL du site) : 'AAAA-MM-JJ', borne incluse — P9.R5
- `until_date` (date du calendrier LOCAL du site) : 'AAAA-MM-JJ', borne incluse, until_date - from_date <= 365 jours — P9.R5
- `no_show` (booleen) : true | false (false par defaut) — P10.R1
- `absences_30d` (absences) : entier >= 1, fenetre ]T - 2 592 000 s, T] — P10.R2
- `suspended_until` (instant UTC) : ISO 8601 'AAAA-MM-JJTHH:MM:SSZ', ou null si jamais suspendu — P10.R3
- `assignments` (affectation de places) : tableau JSON de { booking_id, seat_numbers }, ordre seats desc puis booking_id asc (ordinal UTF-16) — P11.R2
- `seat_numbers` (numeros de place) : tableau JSON croissant d entiers consecutifs dans 1..capacity — P12.R1
- `free_seats` (numeros de place) : tableau JSON croissant d entiers dans 1..capacity — P12.R1
- `numbered` (booleen) : true si le creneau est numerote (P11) — P11.R5
- `promoted` (liste ordonnee de booking_id) : tableau JSON de chaines, dans l'ordre de promotion ([] si aucune) — P12.R1

## Vocabulaire

Chaque valeur exacte qu'une réponse peut porter, avec le nom du champ qui la porte (pour une erreur : le champ `error`, ou `error.code` en v2).

- `error` : `ALREADY_BOOKED`
- `error` : `ALREADY_CANCELLED`
- `error` : `ALREADY_EXISTS`
- `error` : `FORBIDDEN`
- `error` : `FULL`
- `error` : `GROUP_TOO_LARGE`
- `error` : `INVALID_ARGUMENT`
- `error` : `NOT_FOUND`
- `error` : `SLOT_CLOSED`
- `error` : `SUSPENDED`
- `status` : `bumped`
- `status` : `cancelled`
- `status` : `confirmed`
- `status` : `waiting`
- `role` : `admin`
- `role` : `member`
- `role` : `staff`
- `tier` : `gold`
- `tier` : `none`
- `tier` : `silver`

## Exemples

Calculés par le modèle attendu sur un scénario d'illustration (locataires `ex-studio` et `ex-annexe`, membres et réservations `ex-…`, 2047-2048), rejoué dans l'ordre sous les règles de cette période : un exemple par forme de réponse. Chaque bloc donne la requête (`requete`) et la réponse (`reponse`).

### `create_tenant`

```json
{
  "requete": {
    "op": "create_tenant",
    "at": "2047-01-02T09:00:00Z",
    "args": {
      "tenant_id": "ex-studio",
      "owner_id": "ex-olga"
    }
  },
  "reponse": {
    "ok": true,
    "tenant_id": "ex-studio"
  }
}
```

```json
{
  "requete": {
    "op": "create_tenant",
    "tenant": "ex-studio",
    "actor": "ex-olga",
    "at": "2048-02-03T09:02:00Z",
    "args": {
      "tenant_id": "ex-inconnu",
      "owner_id": "ex-inconnu"
    }
  },
  "reponse": {
    "ok": false,
    "error": "ALREADY_EXISTS"
  }
}
```

### `add_member`

```json
{
  "requete": {
    "op": "add_member",
    "tenant": "ex-studio",
    "actor": "ex-olga",
    "at": "2047-01-02T09:02:00Z",
    "args": {
      "member_id": "ex-paul",
      "role": "staff"
    }
  },
  "reponse": {
    "ok": true,
    "member_id": "ex-paul",
    "role": "staff"
  }
}
```

```json
{
  "requete": {
    "op": "add_member",
    "tenant": "ex-annexe",
    "actor": "ex-olga",
    "at": "2048-02-03T09:02:00Z",
    "args": {
      "member_id": "ex-inconnu",
      "role": "ex-inconnu"
    }
  },
  "reponse": {
    "ok": false,
    "error": "INVALID_ARGUMENT"
  }
}
```

### `set_timezone`

```json
{
  "requete": {
    "op": "set_timezone",
    "tenant": "ex-studio",
    "actor": "ex-olga",
    "at": "2047-01-02T09:10:00Z",
    "args": {
      "timezone": "Europe/Paris"
    }
  },
  "reponse": {
    "ok": true,
    "tenant_id": "ex-studio",
    "timezone": "Europe/Paris"
  }
}
```

```json
{
  "requete": {
    "op": "set_timezone",
    "tenant": "ex-studio",
    "actor": "ex-olga",
    "at": "2048-02-03T09:02:00Z",
    "args": {
      "timezone": "ex-inconnu"
    }
  },
  "reponse": {
    "ok": false,
    "error": "INVALID_ARGUMENT"
  }
}
```

### `set_tier`

```json
{
  "requete": {
    "op": "set_tier",
    "tenant": "ex-studio",
    "actor": "ex-olga",
    "at": "2047-01-02T09:12:00Z",
    "args": {
      "member_id": "ex-lea",
      "tier": "silver"
    }
  },
  "reponse": {
    "ok": true,
    "member_id": "ex-lea",
    "tier": "silver"
  }
}
```

```json
{
  "requete": {
    "op": "set_tier",
    "tenant": "ex-studio",
    "actor": "ex-olga",
    "at": "2048-02-03T09:02:00Z",
    "args": {
      "member_id": "ex-inconnu",
      "tier": "ex-inconnu"
    }
  },
  "reponse": {
    "ok": false,
    "error": "NOT_FOUND"
  }
}
```

### `top_up`

```json
{
  "requete": {
    "op": "top_up",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-01-02T09:14:00Z",
    "args": {
      "member_id": "ex-lea",
      "amount_cents": 5000
    }
  },
  "reponse": {
    "ok": true,
    "member_id": "ex-lea",
    "balance_cents": 5000
  }
}
```

```json
{
  "requete": {
    "op": "top_up",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2048-02-03T09:02:00Z",
    "args": {
      "member_id": "ex-inconnu",
      "amount_cents": 700
    }
  },
  "reponse": {
    "ok": false,
    "error": "NOT_FOUND"
  }
}
```

### `get_wallet`

```json
{
  "requete": {
    "op": "get_wallet",
    "tenant": "ex-studio",
    "actor": "ex-lea",
    "at": "2047-01-02T09:16:00Z",
    "args": {
      "member_id": "ex-lea"
    }
  },
  "reponse": {
    "ok": true,
    "member_id": "ex-lea",
    "balance_cents": 5000
  }
}
```

```json
{
  "requete": {
    "op": "get_wallet",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2048-02-03T09:02:00Z",
    "args": {
      "member_id": "ex-inconnu"
    }
  },
  "reponse": {
    "ok": false,
    "error": "NOT_FOUND"
  }
}
```

### `create_slot`

```json
{
  "requete": {
    "op": "create_slot",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-01-02T09:20:00Z",
    "args": {
      "slot_id": "ex-A1",
      "capacity": 2,
      "starts_at": "2047-01-20T17:00:00Z"
    }
  },
  "reponse": {
    "ok": true,
    "slot_id": "ex-A1"
  }
}
```

```json
{
  "requete": {
    "op": "create_slot",
    "tenant": "ex-annexe",
    "actor": "ex-paul",
    "at": "2048-02-03T09:02:00Z",
    "args": {
      "slot_id": "ex-inconnu",
      "capacity": 1,
      "starts_at": "ex-inconnu"
    }
  },
  "reponse": {
    "ok": false,
    "error": "INVALID_ARGUMENT"
  }
}
```

### `set_price`

```json
{
  "requete": {
    "op": "set_price",
    "tenant": "ex-studio",
    "actor": "ex-olga",
    "at": "2047-01-02T09:20:10Z",
    "args": {
      "slot_id": "ex-A1",
      "price_cents": 1500
    }
  },
  "reponse": {
    "ok": true,
    "slot_id": "ex-A1",
    "price_cents": 1500
  }
}
```

```json
{
  "requete": {
    "op": "set_price",
    "tenant": "ex-studio",
    "actor": "ex-olga",
    "at": "2048-02-03T09:02:00Z",
    "args": {
      "slot_id": "ex-inconnu",
      "price_cents": 900
    }
  },
  "reponse": {
    "ok": false,
    "error": "NOT_FOUND"
  }
}
```

### `reserve`

```json
{
  "requete": {
    "op": "reserve",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-01-03T10:00:00Z",
    "args": {
      "request_id": "ex-r01",
      "member_id": "ex-lea",
      "slot_id": "ex-A1"
    }
  },
  "reponse": {
    "ok": true,
    "no_show": false,
    "booking_id": "ex-r01",
    "member_id": "ex-lea",
    "slot_id": "ex-A1",
    "status": "confirmed",
    "amount_cents": 1350,
    "paid_credits_cents": 1350,
    "paid_card_cents": 0,
    "seats": 1
  }
}
```

```json
{
  "requete": {
    "op": "reserve",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-01-03T10:02:00Z",
    "args": {
      "request_id": "ex-r03",
      "member_id": "ex-ines",
      "slot_id": "ex-A1"
    }
  },
  "reponse": {
    "ok": true,
    "no_show": false,
    "booking_id": "ex-r03",
    "member_id": "ex-ines",
    "slot_id": "ex-A1",
    "status": "waiting",
    "seats": 1,
    "position": 1
  }
}
```

```json
{
  "requete": {
    "op": "reserve",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-01-12T08:01:00Z",
    "args": {
      "request_id": "ex-r17",
      "member_id": "ex-max",
      "slot_id": "ex-A7"
    }
  },
  "reponse": {
    "ok": false,
    "error": "SUSPENDED"
  }
}
```

```json
{
  "requete": {
    "op": "reserve",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-02-06T09:01:00Z",
    "args": {
      "request_id": "ex-r15",
      "member_id": "ex-noe",
      "slot_id": "ex-A4"
    }
  },
  "reponse": {
    "ok": true,
    "no_show": false,
    "booking_id": "ex-r15",
    "member_id": "ex-noe",
    "slot_id": "ex-A4",
    "status": "confirmed",
    "amount_cents": 1350,
    "paid_credits_cents": 1200,
    "paid_card_cents": 150,
    "seats": 1,
    "seat_numbers": [
      1
    ]
  }
}
```

### `get_booking`

```json
{
  "requete": {
    "op": "get_booking",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-01-03T10:03:00Z",
    "args": {
      "booking_id": "ex-r03"
    }
  },
  "reponse": {
    "ok": true,
    "no_show": false,
    "booking_id": "ex-r03",
    "member_id": "ex-ines",
    "slot_id": "ex-A1",
    "status": "waiting",
    "seats": 1,
    "position": 1
  }
}
```

```json
{
  "requete": {
    "op": "get_booking",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-01-03T10:18:00Z",
    "args": {
      "booking_id": "ex-r01"
    }
  },
  "reponse": {
    "ok": true,
    "no_show": false,
    "booking_id": "ex-r01",
    "member_id": "ex-lea",
    "slot_id": "ex-A1",
    "status": "confirmed",
    "amount_cents": 1350,
    "paid_credits_cents": 1350,
    "paid_card_cents": 0,
    "seats": 1
  }
}
```

```json
{
  "requete": {
    "op": "get_booking",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-01-03T10:19:00Z",
    "args": {
      "booking_id": "ex-r04"
    }
  },
  "reponse": {
    "ok": true,
    "no_show": false,
    "booking_id": "ex-r04",
    "member_id": "ex-lea",
    "slot_id": "ex-A2",
    "status": "confirmed",
    "amount_cents": 4320,
    "paid_credits_cents": 3650,
    "paid_card_cents": 670,
    "seats": 2,
    "seat_numbers": [
      1,
      2
    ]
  }
}
```

```json
{
  "requete": {
    "op": "get_booking",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-01-05T09:06:00Z",
    "args": {
      "booking_id": "ex-r20"
    }
  },
  "reponse": {
    "ok": false,
    "error": "NOT_FOUND"
  }
}
```

### `get_slot`

```json
{
  "requete": {
    "op": "get_slot",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-01-03T10:04:00Z",
    "args": {
      "slot_id": "ex-A1"
    }
  },
  "reponse": {
    "ok": true,
    "slot_id": "ex-A1",
    "capacity": 2,
    "starts_at": "2047-01-20T17:00:00Z",
    "booked": 2,
    "available": 0,
    "waiting": [
      "ex-r03"
    ],
    "local_starts_at": "2047-01-20T18:00:00+01:00",
    "numbered": false
  }
}
```

```json
{
  "requete": {
    "op": "get_slot",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-01-03T10:10:00Z",
    "args": {
      "slot_id": "ex-A2"
    }
  },
  "reponse": {
    "ok": true,
    "slot_id": "ex-A2",
    "capacity": 4,
    "starts_at": "2047-03-10T17:00:00Z",
    "booked": 4,
    "available": 0,
    "waiting": [
      "ex-r07"
    ],
    "local_starts_at": "2047-03-10T18:00:00+01:00",
    "numbered": true,
    "free_seats": []
  }
}
```

```json
{
  "requete": {
    "op": "get_slot",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-02-06T09:03:30Z",
    "args": {
      "slot_id": "ex-A4"
    }
  },
  "reponse": {
    "ok": true,
    "slot_id": "ex-A4",
    "capacity": 3,
    "starts_at": "2047-04-15T17:00:00Z",
    "booked": 1,
    "available": 2,
    "waiting": [],
    "local_starts_at": "2047-04-15T19:00:00+02:00",
    "numbered": true,
    "free_seats": [
      2,
      3
    ]
  }
}
```

```json
{
  "requete": {
    "op": "get_slot",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-02-12T09:01:00Z",
    "args": {
      "slot_id": "ex-A7"
    }
  },
  "reponse": {
    "ok": true,
    "slot_id": "ex-A7",
    "capacity": 2,
    "starts_at": "2047-04-20T17:00:00Z",
    "booked": 0,
    "available": 2,
    "waiting": [],
    "local_starts_at": "2047-04-20T19:00:00+02:00",
    "numbered": false
  }
}
```

```json
{
  "requete": {
    "op": "get_slot",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2048-02-03T09:02:00Z",
    "args": {
      "slot_id": "ex-inconnu"
    }
  },
  "reponse": {
    "ok": false,
    "error": "NOT_FOUND"
  }
}
```

### `number_seats`

```json
{
  "requete": {
    "op": "number_seats",
    "tenant": "ex-studio",
    "actor": "ex-olga",
    "at": "2047-01-03T10:09:00Z",
    "args": {
      "slot_id": "ex-A2"
    }
  },
  "reponse": {
    "ok": true,
    "slot_id": "ex-A2",
    "assignments": [
      {
        "booking_id": "ex-r04",
        "seat_numbers": [
          1,
          2
        ]
      },
      {
        "booking_id": "ex-r05",
        "seat_numbers": [
          3
        ]
      },
      {
        "booking_id": "ex-r06",
        "seat_numbers": [
          4
        ]
      }
    ]
  }
}
```

```json
{
  "requete": {
    "op": "number_seats",
    "tenant": "ex-studio",
    "actor": "ex-olga",
    "at": "2047-02-06T09:00:00Z",
    "args": {
      "slot_id": "ex-A4"
    }
  },
  "reponse": {
    "ok": true,
    "slot_id": "ex-A4",
    "assignments": []
  }
}
```

```json
{
  "requete": {
    "op": "number_seats",
    "tenant": "ex-studio",
    "actor": "ex-olga",
    "at": "2048-02-03T09:02:00Z",
    "args": {
      "slot_id": "ex-inconnu"
    }
  },
  "reponse": {
    "ok": false,
    "error": "NOT_FOUND"
  }
}
```

### `mark_no_show`

```json
{
  "requete": {
    "op": "mark_no_show",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-01-08T08:00:00Z",
    "args": {
      "booking_id": "ex-n1"
    }
  },
  "reponse": {
    "ok": true,
    "booking_id": "ex-n1",
    "member_id": "ex-max",
    "absences_30d": 1,
    "suspended_until": null
  }
}
```

```json
{
  "requete": {
    "op": "mark_no_show",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-01-12T08:00:00Z",
    "args": {
      "booking_id": "ex-n3"
    }
  },
  "reponse": {
    "ok": true,
    "booking_id": "ex-n3",
    "member_id": "ex-max",
    "absences_30d": 3,
    "suspended_until": "2047-01-19T08:00:00Z"
  }
}
```

```json
{
  "requete": {
    "op": "mark_no_show",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2048-02-03T09:02:00Z",
    "args": {
      "booking_id": "ex-inconnu"
    }
  },
  "reponse": {
    "ok": false,
    "error": "NOT_FOUND"
  }
}
```

### `create_recurring`

```json
{
  "requete": {
    "op": "create_recurring",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-01-13T09:00:00Z",
    "args": {
      "series_id": "ex-yoga",
      "weekday": 3,
      "start_time": "18:30",
      "capacity": 3,
      "from_date": "2047-02-01",
      "until_date": "2047-03-31"
    }
  },
  "reponse": {
    "ok": true,
    "series_id": "ex-yoga",
    "slot_ids": [
      "ex-yoga@2047-02-06",
      "ex-yoga@2047-02-13",
      "ex-yoga@2047-02-20",
      "ex-yoga@2047-02-27",
      "ex-yoga@2047-03-06",
      "ex-yoga@2047-03-13",
      "ex-yoga@2047-03-20",
      "ex-yoga@2047-03-27"
    ]
  }
}
```

```json
{
  "requete": {
    "op": "create_recurring",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2048-02-03T09:02:00Z",
    "args": {
      "series_id": "ex-inconnu",
      "weekday": 3,
      "start_time": "ex-inconnu",
      "capacity": 3,
      "from_date": "ex-inconnu",
      "until_date": "ex-inconnu"
    }
  },
  "reponse": {
    "ok": false,
    "error": "INVALID_ARGUMENT"
  }
}
```

### `list_occurrences`

```json
{
  "requete": {
    "op": "list_occurrences",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-01-13T09:01:00Z",
    "args": {
      "series_id": "ex-yoga"
    }
  },
  "reponse": {
    "ok": true,
    "series_id": "ex-yoga",
    "slot_ids": [
      "ex-yoga@2047-02-06",
      "ex-yoga@2047-02-13",
      "ex-yoga@2047-02-20",
      "ex-yoga@2047-02-27",
      "ex-yoga@2047-03-06",
      "ex-yoga@2047-03-13",
      "ex-yoga@2047-03-20",
      "ex-yoga@2047-03-27"
    ]
  }
}
```

```json
{
  "requete": {
    "op": "list_occurrences",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2048-02-03T09:02:00Z",
    "args": {
      "series_id": "ex-inconnu"
    }
  },
  "reponse": {
    "ok": false,
    "error": "NOT_FOUND"
  }
}
```

### `add_exception`

```json
{
  "requete": {
    "op": "add_exception",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-01-13T09:03:00Z",
    "args": {
      "series_id": "ex-yoga",
      "date": "2047-02-13"
    }
  },
  "reponse": {
    "ok": true,
    "series_id": "ex-yoga",
    "date": "2047-02-13",
    "cancelled": [
      "ex-r21"
    ]
  }
}
```

```json
{
  "requete": {
    "op": "add_exception",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2048-02-03T09:02:00Z",
    "args": {
      "series_id": "ex-inconnu",
      "date": "ex-inconnu"
    }
  },
  "reponse": {
    "ok": false,
    "error": "NOT_FOUND"
  }
}
```

### `cancel`

```json
{
  "requete": {
    "op": "cancel",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-01-15T09:00:00Z",
    "args": {
      "booking_id": "ex-r02"
    }
  },
  "reponse": {
    "ok": true,
    "booking_id": "ex-r02",
    "status": "cancelled",
    "promoted": [
      "ex-r03"
    ],
    "refunded_cents": 1125,
    "refund": {
      "credits_cents": 1125,
      "card_cents": 0
    },
    "refund_rate_bp": 10000
  }
}
```

```json
{
  "requete": {
    "op": "cancel",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-02-02T09:05:00Z",
    "args": {
      "booking_id": "ex-r04",
      "seats": 1
    }
  },
  "reponse": {
    "ok": true,
    "booking_id": "ex-r04",
    "status": "confirmed",
    "seats": 1,
    "promoted": [
      "ex-r07"
    ],
    "refunded_cents": 2160,
    "refund": {
      "credits_cents": 1825,
      "card_cents": 335
    },
    "refund_rate_bp": 10000,
    "seat_numbers": [
      1
    ]
  }
}
```

```json
{
  "requete": {
    "op": "cancel",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2047-02-02T09:06:00Z",
    "args": {
      "booking_id": "ex-r16"
    }
  },
  "reponse": {
    "ok": true,
    "booking_id": "ex-r16",
    "status": "cancelled",
    "promoted": [],
    "refunded_cents": 1000,
    "refund": {
      "credits_cents": 0,
      "card_cents": 1000
    },
    "refund_rate_bp": 10000
  }
}
```

```json
{
  "requete": {
    "op": "cancel",
    "tenant": "ex-studio",
    "actor": "ex-paul",
    "at": "2048-02-03T09:02:00Z",
    "args": {
      "booking_id": "ex-inconnu",
      "seats": 1
    }
  },
  "reponse": {
    "ok": false,
    "error": "NOT_FOUND"
  }
}
```

### `create_reservation`

```json
{
  "requete": {
    "op": "create_reservation",
    "tenant": "ex-studio",
    "actor": "ex-olga",
    "at": "2048-02-03T09:02:00Z",
    "args": {}
  },
  "reponse": {
    "ok": false,
    "error": "INVALID_ARGUMENT"
  }
}
```

### `frobnicate`

```json
{
  "requete": {
    "op": "frobnicate",
    "tenant": "ex-studio",
    "actor": "ex-olga",
    "at": "2048-02-03T09:02:00Z",
    "args": {}
  },
  "reponse": {
    "ok": false,
    "error": "INVALID_ARGUMENT"
  }
}
```
