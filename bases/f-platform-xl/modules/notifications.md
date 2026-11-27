# Module `notifications` — gabarits, langues, préférences et envois

## 1. Objet

Le module `notifications` produit les messages qu'une organisation adresse à ses destinataires
(personnel, clients, administrateurs) : il conserve des **gabarits** versionnés à variables,
traduits dans six langues, les **rend** avec des règles de pluriel et de mise en forme propres à
chaque langue, applique les **préférences** de chaque destinataire (langue, canaux par catégorie,
heures calmes, résumés groupés) et tient le **journal des envois** (une notification, une remise
par canal, l'état de chaque remise).

Le module n'émet rien vers l'extérieur : « envoyer » signifie calculer et enregistrer les remises
avec leur contenu et leur état. Il ne dépend d'aucun autre module (`depends_on: []`).

Toutes les données sont rattachées à une organisation, désignée par l'argument `org` de chaque
opération. Les organisations sont totalement étanches : aucune opération ne lit ni n'écrit les
données d'une autre organisation. Une organisation n'a pas besoin d'être créée : elle existe dès
qu'une opération la nomme (une organisation inconnue se comporte comme une organisation vide).

## 2. Conventions générales

### 2.1 Requêtes, réponses, horloge

- Chaque opération reçoit un objet `args` et rend `{ "ok": true, ... }` ou
  `{ "ok": false, "error": "<CODE>" }`. Une erreur n'a **aucun effet**.
- L'instant de la requête `at` (`AAAA-MM-JJTHH:MM:SSZ`, UTC) est la **seule horloge** du module.
  Tous les instants rendus ont ce même format, en UTC, à la seconde.
- Aucune dépendance au fuseau ni à la locale de l'hôte, à `Intl`, ni au hasard. Les mises en forme
  par langue (nombres, montants, dates, pluriels) sont **entièrement** définies au §5 ; une mise en
  œuvre qui délèguerait à `Intl`/ICU obtiendrait des résultats différents (séparateurs, catégorie
  `many`, « 1er »…) et serait non conforme.

### 2.2 Validation des arguments

Le premier contrôle de toute opération est la validation de forme de `args`, qui donne
`INVALID_ARGUMENT` :

- `args` doit être un objet ; tout champ **inconnu** est refusé ; tout champ **requis absent** est
  refusé ; un champ présent doit avoir le type et les bornes indiqués.
- `null` n'est accepté que là où la documentation le dit explicitement (`locale` et `quiet_hours`
  de `set_preferences`). Ailleurs, un champ optionnel valant `null` est refusé (il faut l'omettre).
- Les sous-objets (`translations[i]`, `categories[i]`, `quiet_hours`) refusent aussi les champs
  inconnus et exigent tous leurs champs.
- Les entiers sont des nombres JSON entiers (pas de `2.0` distinct de `2`, pas de chaînes).

Types communs :

| Nom | Définition |
|---|---|
| `ID` | chaîne qui vérifie `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$` (1 à 64 caractères ASCII) |
| `org` | un `ID` |
| `LOCALE` | `"fr"`, `"en"`, `"de"`, `"es"`, `"it"`, `"pt"` — **ordre canonique** des langues |
| `CATEGORY` | `"account"`, `"billing"`, `"security"`, `"activity"`, `"marketing"` — ordre canonique |
| `CHANNEL` | `"email"`, `"sms"`, `"push"`, `"inapp"` — ordre canonique |
| `DIGEST` | `"immediate"`, `"hourly"`, `"daily"` |
| `STATUS` | `"sent"`, `"deferred"`, `"digest_pending"`, `"digested"`, `"cancelled"` |
| `VAR` | nom de variable : `^[a-z][a-z0-9_]{0,31}$` |
| `HH:MM` | `^([01][0-9]|2[0-3]):[0-5][0-9]$` (00:00 à 23:59) |

Longueurs : toute longueur de texte se compte en **points de code Unicode** (et non en unités
UTF-16 ni en octets). Comparaisons de chaînes : par points de code ; tous les identifiants étant
ASCII, cela revient à l'ordre des octets.

### 2.3 Normalisation des textes

- Sujets et corps des gabarits sont normalisés en **NFC** à l'enregistrement ; les limites de
  longueur s'appliquent au texte **après** NFC. Aucun autre traitement : pas de suppression des
  espaces, les fins de ligne `\n` sont conservées telles quelles.
- Les valeurs de variables de type chaîne sont normalisées en NFC au moment de leur insertion dans
  le rendu (leur limite de 500 points de code s'applique à la valeur reçue, avant NFC).

### 2.4 Pagination

Deux opérations sont paginées, par **curseur de clé** (keyset) :

- `list_templates` : ordre `template_id` croissant ; `cursor` est un `template_id` (qui n'a pas
  besoin d'exister) ; la page contient les gabarits de clé **strictement supérieure**.
- `list_notifications` : ordre de création croissant (numéro de séquence interne `seq`, voir §3.3) ;
  `cursor` est la représentation décimale d'un `seq` (`^[0-9]{1,9}$`) ; la page contient les
  notifications de `seq` **strictement supérieur**.

`limit` : entier de 1 à 100, défaut 20. `next_cursor` vaut la clé du **dernier élément de la
page** quand d'autres éléments correspondant aux filtres existent après elle, sinon `null`.

## 3. Modèle de données

### 3.1 Gabarit (`template`)

| Champ | Type | Règle |
|---|---|---|
| `template_id` | `ID` | unique dans l'organisation, fourni par l'appelant |
| `category` | `CATEGORY` | fixée à la création, **immuable** |
| `archived` | booléen | `false` à la création ; `true` après `archive_template`, définitivement |
| `versions` | liste de versions | numérotées 1, 2, 3… sans trou ; la dernière est la version **courante** |

Une **version** porte :

| Champ | Type | Règle |
|---|---|---|
| `version` | entier ≥ 1 | 1 pour la création, puis +1 à chaque `upsert_template` réussi |
| `default_locale` | `LOCALE` | doit être l'une des langues traduites de la version |
| `translations` | 1 à 6 traductions | au plus une par langue |
| `created_at` | instant | `at` de l'`upsert_template` qui l'a créée |

Une **traduction** porte `locale`, `subject` (0 à 200 points de code, la chaîne vide est permise)
et `body` (1 à 2 000 points de code). Sujet et corps doivent être des textes de gabarit valides
(§4).

Les versions passées restent consultables (`get_template`, `preview` avec `version`). Les
notifications retiennent le numéro de la version utilisée.

### 3.2 Préférences d'un destinataire (`preferences`)

Un destinataire est un `ID` libre (le module ne tient pas d'annuaire). Tant que
`set_preferences` n'a jamais été appelé pour lui, il a les **préférences par défaut**, avec
`customized: false` :

| Champ | Type | Défaut | Règle |
|---|---|---|---|
| `locale` | `LOCALE` ou `null` | `null` | langue préférée ; `null` = pas de préférence |
| `utc_offset_minutes` | entier | `0` | de −720 à 840, multiple de 15 ; heure locale = UTC + décalage |
| `quiet_hours` | `{start, end}` ou `null` | `null` | `HH:MM` locales, `start ≠ end` |
| `digest_hour` | entier | `8` | 0 à 23, heure locale d'émission du résumé quotidien |
| `categories` | 5 entrées | voir ci-dessous | une par catégorie, ordre canonique |
| `customized` | booléen | `false` | `true` dès le premier `set_preferences` réussi |

Chaque entrée de `categories` : `{ "category", "channels", "digest" }` ; `channels` est une liste de
canaux sans doublon, **toujours rendue dans l'ordre canonique** des canaux ; `digest` un `DIGEST`.

Canaux par défaut (tous avec `digest: "immediate"`) :

| Catégorie | Canaux par défaut |
|---|---|
| `account` | `["email", "inapp"]` |
| `billing` | `["email", "inapp"]` |
| `security` | `["email", "sms"]` |
| `activity` | `["push", "inapp"]` |
| `marketing` | `[]` (accord explicite requis) |

**Invariants de la catégorie `security`** (vérifiés sur les préférences *résultantes* de
`set_preferences`) : ses canaux contiennent toujours `email`, et son mode `digest` est toujours
`"immediate"`.

### 3.3 Notification et remises

Une **notification** est créée par `send` :

| Champ | Type | Règle |
|---|---|---|
| `notification_id` | `ID` | fourni par l'appelant, unique dans l'organisation |
| `seq` | entier | interne : 1 pour la première notification de l'organisation, puis +1 ; jamais rendu sauf sous forme de curseur |
| `recipient` | `ID` | destinataire |
| `template_id`, `template_version` | | version courante du gabarit au moment de l'envoi |
| `category` | `CATEGORY` | celle du gabarit |
| `locale`, `fallback` | | langue effectivement utilisée (§6.1) |
| `created_at` | instant | `at` de `send` |
| `subject`, `body` | chaînes | rendu complet (§5) dans `locale`, sans adaptation de canal |
| `deliveries` | liste | une remise par canal activé, dans l'ordre canonique des canaux |

Une **remise** (`delivery`) a **toujours** les sept champs suivants :

| Champ | Type | Règle |
|---|---|---|
| `channel` | `CHANNEL` | |
| `status` | `STATUS` | voir la machine à états ci-dessous |
| `subject` | chaîne ou `null` | contenu adapté au canal (§5.7) ; `null` pour `sms` |
| `body` | chaîne | contenu adapté au canal |
| `release_at` | instant ou `null` | instant de libération calculé à l'envoi pour `deferred` / `digest_pending` ; reste renseigné après libération, résumé ou annulation ; `null` sinon |
| `digest_id` | chaîne ou `null` | résumé qui l'a incluse (statut `digested`) |
| `read_at` | instant ou `null` | canal `inapp` uniquement : instant du premier `mark_read` |

Machine à états d'une remise :

    sent            (état final ; inapp peut en plus recevoir read_at)
    deferred        --flush (release_at <= at)--> sent
                    --cancel-->                   cancelled
    digest_pending  --flush (release_at <= at)--> digested
                    --cancel-->                   cancelled

Les états changent **uniquement** par `flush` et `cancel` : une remise `deferred` dont l'instant de
libération est passé reste `deferred` tant que `flush` n'a pas été appelé.

### 3.4 Résumé (`digest`)

Créé par `flush` à partir des remises `email` en attente de résumé :

| Champ | Type | Règle |
|---|---|---|
| `digest_id` | chaîne | `"DG-"` suivi d'un compteur par organisation sur 6 chiffres complétés de zéros : `DG-000001`, `DG-000002`… (au-delà de 999 999, le nombre est écrit en entier sans troncature) |
| `recipient`, `category` | | communs à toutes les remises du résumé |
| `locale` | `LOCALE` | langue de la **première** notification du résumé (plus petit `seq`) |
| `release_at` | instant | instant de libération commun aux remises regroupées |
| `created_at` | instant | `at` du `flush` qui l'a créé |
| `count` | entier ≥ 1 | nombre de remises regroupées |
| `notification_ids` | liste | notifications regroupées, par `seq` croissant |
| `subject`, `body` | chaînes | §6.4 |

## 4. Langage des gabarits

Un texte de gabarit (sujet ou corps) est une suite de **texte littéral** et d'**emplacements**.

### 4.1 Découpage

L'analyse se fait de gauche à droite :

1. Chercher la prochaine occurrence de `{{` à partir de la position courante. S'il n'y en a pas, le
   reste est littéral : fin.
2. Ce qui précède est littéral. Chercher la **première** occurrence de `}}` après ce `{{`. S'il n'y
   en a pas : texte **invalide**.
3. Le contenu entre `{{` et `}}` est la **spécification** de l'emplacement ; on lui retire les
   espaces U+0020 de tête et de queue (seulement U+0020, pas les autres blancs). Si la
   spécification contient `{{` : invalide.
4. Reprendre après le `}}`.

Il n'existe **aucun échappement** : un texte ne peut pas produire `{{` littéral. Un `}}` ou un `{`
isolé hors emplacement est littéral.

### 4.2 Spécification d'un emplacement

    spécification = NOM | NOM "|" FILTRE

- Si la spécification contient `|`, on coupe à la **première** barre : le nom est la partie gauche
  débarrassée de ses espaces U+0020 de tête et de queue ; le filtre est la partie droite débarrassée
  de même. Sinon la spécification entière est le nom.
- Le nom doit vérifier `VAR`, sinon : invalide.
- Le filtre est l'un de `upper`, `lower`, `number`, `money`, `date`, ou commence par `plural:`.
  Tout autre filtre : invalide (la casse compte : `Upper` est invalide).

### 4.3 Filtre `plural`

    plural:FORME;FORME;...      FORME = CATÉGORIE "=" TEXTE

- Après le préfixe `plural:`, la suite est coupée sur **chaque** `;`. Chaque morceau doit contenir
  un `=` ; la catégorie est ce qui précède le **premier** `=`, débarrassé des espaces U+0020 de tête
  et de queue ; le texte est tout ce qui suit ce `=`, **sans** retrait d'espaces (il peut contenir
  `=` et `|`, mais pas `;`).
- Catégories permises : `one`, `many`, `other`. Une catégorie inconnue, une catégorie répétée,
  l'absence de `other` ou un morceau sans `=` rendent le texte invalide.
- Dans le texte d'une forme, chaque `#` est remplacé par la valeur mise en forme comme par le filtre
  `number` (§5.3).
- Il n'y a pas de catégorie `zero` : 0 suit la règle de la langue (§5.2).

Exemple : `{{count|plural:one=# facture;many=# de factures;other=# factures}}`.

## 5. Rendu

Rendre un texte dans la langue `L` avec l'objet `vars` : on concatène les littéraux et la valeur
rendue de chaque emplacement, dans l'ordre. Le **sujet est rendu avant le corps**, chacun de gauche
à droite ; la première erreur arrête le rendu.

### 5.1 Variables et erreurs de rendu

`vars` (forme vérifiée par `INVALID_ARGUMENT`) : objet d'au plus 50 clés ; chaque clé vérifie
`VAR` ; chaque valeur est soit une **chaîne** d'au plus 500 points de code, soit un **entier** de
valeur absolue ≤ 10^15. Les variables non utilisées sont ignorées.

Erreurs de rendu, toutes `FAILED_PRECONDITION` :
- variable référencée absente de `vars` ;
- type incompatible avec le filtre (tableau ci-dessous) ;
- filtre `date` dont la chaîne n'est pas une date valide.

| Filtre | Valeur attendue | Rendu |
|---|---|---|
| aucun | chaîne ou entier | chaîne : la valeur (NFC) ; entier : écriture décimale simple, `-` si négatif, sans séparateur (`1234`, `-5`) |
| `upper` | chaîne | valeur NFC passée en majuscules par la correspondance de casse Unicode **par défaut, indépendante de la langue** (`ß` → `SS`, `i` → `I`) |
| `lower` | chaîne | idem en minuscules |
| `number` | entier | §5.3 |
| `money` | entier (centimes d'euro) | §5.4 |
| `date` | chaîne `AAAA-MM-JJ` valide | §5.5 |
| `plural:` | entier | §5.2 et §4.3 |

### 5.2 Règles de pluriel (entiers)

Soit `n` la valeur absolue de l'entier. La catégorie se calcule ainsi :

| Langue | `one` | `many` | `other` |
|---|---|---|---|
| `en`, `de` | n = 1 | (jamais) | sinon |
| `fr`, `pt` | n = 0 ou n = 1 | n ≠ 0 et n multiple de 1 000 000 (et non `one`) | sinon |
| `es`, `it` | n = 1 | n ≠ 0 et n multiple de 1 000 000 | sinon |

Ordre d'évaluation : `one`, puis `many`, puis `other`. Si la forme de la catégorie obtenue est
absente du gabarit, on utilise la forme `other`.

Exemples : fr 0 → `one` ; it 0 → `other` ; es 1 → `one` ; fr 2 000 000 → `many` ;
en 2 000 000 → `other` ; −1 → `one` partout.

### 5.3 Nombres (`number`, `#` des pluriels, nombres des résumés)

Écrire les chiffres décimaux de `n = |valeur|` ; si le nombre de chiffres atteint le **seuil de
groupement**, insérer le séparateur de milliers entre chaque groupe de trois chiffres en partant de
la droite ; préfixer `-` si la valeur est négative.

| Langue | Séparateur de milliers | Seuil (chiffres) | Exemples (1234 / 12345 / −1234567) |
|---|---|---|---|
| `fr` | U+202F (espace fine insécable) | 4 | `1 234` / `12 345` / `-1 234 567` |
| `en` | `,` | 4 | `1,234` / `12,345` / `-1,234,567` |
| `de` | `.` | 4 | `1.234` / `12.345` / `-1.234.567` |
| `es` | `.` | **5** | `1234` / `12.345` / `-1.234.567` |
| `it` | `.` | 4 | `1.234` / `12.345` / `-1.234.567` |
| `pt` | `.` | 4 | `1.234` / `12.345` / `-1.234.567` |

(Dans les exemples `fr`, l'espace représentée est U+202F.)

### 5.4 Montants (`money`)

La valeur est un nombre de **centimes d'euro**. Soit `a = |valeur|`, `U = ⌊a / 100⌋` (unités), `C`
= `a mod 100` écrit sur **deux** chiffres. `U` est groupé selon le §5.3 (même séparateur, même
seuil). Le signe `-` est en tête si la valeur est négative (y compris pour `-5` → `-0,05 €`).

| Langue | Forme | `123456` | `-5` |
|---|---|---|---|
| `en` | `-`? `€` U `.` C | `€1,234.56` | `-€0.05` |
| `fr`, `de`, `es`, `it`, `pt` | `-`? U `,` C U+00A0 `€` | fr `1 234,56 €`, de `1.234,56 €`, es `1234,56 €` | `-0,05 €` |

L'espace avant `€` est U+00A0 (insécable) ; aucun arrondi n'intervient (entiers).

### 5.5 Dates (`date`)

La chaîne doit vérifier `^\d{4}-\d{2}-\d{2}$` et désigner une date du calendrier grégorien
proleptique : année 0001 à 9999, mois 01 à 12, jour de 01 au nombre de jours du mois (février : 29
jours si l'année est divisible par 4 et non par 100, ou divisible par 400 ; sinon 28). Le jour
s'écrit **sans zéro de tête** ; l'année s'écrit avec ses **quatre chiffres tels que reçus**.

| Langue | Forme | `2026-04-01` | `2026-11-24` |
|---|---|---|---|
| `fr` | J mois AAAA, avec `1er` pour le jour 1 | `1er avril 2026` | `24 novembre 2026` |
| `en` | Month J, AAAA | `April 1, 2026` | `November 24, 2026` |
| `de` | J. Monat AAAA | `1. April 2026` | `24. November 2026` |
| `es` | J de mes de AAAA | `1 de abril de 2026` | `24 de noviembre de 2026` |
| `it` | J mese AAAA | `1 aprile 2026` | `24 novembre 2026` |
| `pt` | J de mês de AAAA | `1 de abril de 2026` | `24 de novembro de 2026` |

Noms des mois (janvier → décembre), écrits exactement ainsi :

- fr : janvier, février, mars, avril, mai, juin, juillet, août, septembre, octobre, novembre, décembre
- en : January, February, March, April, May, June, July, August, September, October, November, December
- de : Januar, Februar, März, April, Mai, Juni, Juli, August, September, Oktober, November, Dezember
- es : enero, febrero, marzo, abril, mayo, junio, julio, agosto, septiembre, octubre, noviembre, diciembre
- it : gennaio, febbraio, marzo, aprile, maggio, giugno, luglio, agosto, settembre, ottobre, novembre, dicembre
- pt : janeiro, fevereiro, março, abril, maio, junho, julho, agosto, setembro, outubro, novembro, dezembro

### 5.6 Troncature

`tronquer(s, N)` : si `s` compte au plus `N` points de code, `s` inchangée ; sinon les `N − 1`
premiers points de code suivis de `…` (U+2026), soit exactement `N` points de code.

### 5.7 Adaptation au canal

À partir du sujet rendu `S` et du corps rendu `B` :

| Canal | `subject` | `body` |
|---|---|---|
| `email` | `S` | `B` |
| `inapp` | `S` | `B` |
| `sms` | `null` | `tronquer(B, 160)` |
| `push` | `tronquer(S, 65)` | `tronquer(B, 120)` |

## 6. Règles d'envoi

### 6.1 Choix de la langue

La langue **demandée** est l'argument `locale` de l'opération s'il est fourni ; sinon (pour `send`)
la `locale` des préférences du destinataire si elle n'est pas `null` ; sinon aucune.

- Si une langue est demandée et que la version du gabarit la traduit : `locale` = elle,
  `fallback: false`.
- Si une langue est demandée mais non traduite : `locale` = `default_locale` de la version,
  `fallback: true`.
- Si aucune langue n'est demandée : `locale` = `default_locale`, `fallback: false`.

### 6.2 Remises créées par `send`

Soit `P` les préférences du destinataire (ou les défauts), `K` la catégorie du gabarit et `E`
l'entrée de `P.categories` pour `K`. Une remise est créée pour chaque canal de `E.channels`, dans
l'ordre canonique ; aucun canal → `deliveries: []` (la notification est quand même enregistrée).

Statut initial de chaque remise :

1. Si `K = "security"` : `sent` sur tous les canaux (ni heures calmes ni résumé).
2. Canal `email` et `E.digest ≠ "immediate"` : `digest_pending`, avec `release_at` :
   - `hourly` : le premier instant **strictement postérieur** à `at` où l'heure **locale** a 0
     minute et 0 seconde ;
   - `daily` : le premier instant strictement postérieur à `at` où l'heure locale vaut
     `digest_hour:00:00`.
3. Canal `sms` ou `push`, `P.quiet_hours ≠ null` et `at` dans les heures calmes : `deferred`, avec
   `release_at` = premier instant strictement postérieur à `at` où l'heure locale vaut `end:00`.
4. Sinon `sent` (`email` immédiat, `inapp` toujours, `sms`/`push` hors heures calmes).

Les heures calmes ne concernent que `sms` et `push` ; le résumé ne concerne que `email`.

**Heure locale** : `local = at + utc_offset_minutes` minutes. Pour le test des heures calmes, on
prend `m = heures × 60 + minutes` de l'heure locale (**les secondes sont ignorées** : 07:59:59 vaut
479). Avec `s` et `e` les minutes de `start` et `end` :
- si `s < e` : calme si `s ≤ m < e` ;
- si `s > e` (passage de minuit) : calme si `m ≥ s` ou `m < e`.

Calcul d'un « prochain instant local hh:mm:00 strictement postérieur » : prendre la date locale de
`local`, former `date locale + hh:mm:00` ; s'il n'est pas strictement après `local`, ajouter un
jour ; retrancher le décalage pour revenir en UTC. Il n'y a pas d'heure d'été : le décalage est
fixe.

Exemple : décalage +60, heures calmes 22:00–07:30, `at = 2026-03-02T22:30:00Z` (23:30 locale) :
calme ; `release_at = 2026-03-03T06:30:00Z`. Résumé quotidien à 8 h :
`release_at = 2026-03-03T07:00:00Z`.

Les préférences sont lues **au moment de l'envoi** ; les modifier ensuite ne change ni le statut ni
le `release_at` des remises existantes.

### 6.3 Libération (`flush`)

À l'instant `at` de `flush`, pour l'organisation :

1. **Remises différées** : chaque remise `deferred` avec `release_at ≤ at` passe à `sent`. Elles
   sont rapportées dans `released`, triées par `release_at` croissant, puis `seq` de la notification
   croissant, puis ordre canonique du canal.
2. **Résumés** : les remises `digest_pending` avec `release_at ≤ at` sont regroupées par
   (`recipient`, `category`, `release_at`). Les groupes sont traités par `release_at` croissant,
   puis `recipient` croissant (points de code), puis ordre canonique de la catégorie ; chacun reçoit
   le prochain `digest_id` de l'organisation. Dans un groupe, les remises sont ordonnées par `seq`
   croissant. Chaque remise passe à `digested` avec `digest_id`.

### 6.4 Contenu d'un résumé

- `locale` : langue de la première notification du groupe.
- `subject` : phrase de la table ci-dessous selon la catégorie de pluriel de `count` (§5.2) dans
  `locale`, `#` étant remplacé par `count` mis en forme (§5.3) ; forme absente → `other`.
- `body` : une ligne par notification, dans l'ordre du groupe, jointes par `\n` (pas de `\n`
  final). Ligne = `"- "` suivi du **sujet rendu complet** de la notification s'il n'est pas vide,
  sinon de `tronquer(première ligne du corps rendu, 60)` (première ligne = texte avant le premier
  `\n`).

| Langue | `one` | `many` | `other` |
|---|---|---|---|
| fr | `# nouvelle notification` | `# de nouvelles notifications` | `# nouvelles notifications` |
| en | `# new notification` | — | `# new notifications` |
| de | `# neue Benachrichtigung` | — | `# neue Benachrichtigungen` |
| es | `# notificación nueva` | `# de notificaciones nuevas` | `# notificaciones nuevas` |
| it | `# nuova notifica` | `# di nuove notifiche` | `# nuove notifiche` |
| pt | `# nova notificação` | `# de novas notificações` | `# novas notificações` |

## 7. Opérations

Les vues renvoyées :

- **Vue notification** : `{ ok: true, notification_id, recipient, template_id, template_version,
  category, locale, fallback, created_at, subject, body, deliveries }`, `deliveries` étant la liste
  des remises (7 champs chacune, §3.3) dans l'ordre canonique des canaux.
- **Vue préférences** : `{ ok: true, recipient, locale, utc_offset_minutes, quiet_hours,
  digest_hour, categories, customized }`, `quiet_hours` étant `null` ou `{ start, end }` et
  `categories` les 5 entrées dans l'ordre canonique.
- **Résumé de gabarit** : `{ template_id, category, version, default_locale, locales, archived }`
  où `version` et `default_locale` sont ceux de la version courante et `locales` la liste des
  langues traduites de la version courante, dans l'ordre canonique des langues.

### 7.1 `notifications.upsert_template`

Crée un gabarit (version 1) ou lui ajoute une nouvelle version.

Arguments :
- `org` : `ID`, requis.
- `template_id` : `ID`, requis.
- `category` : `CATEGORY`, requis.
- `default_locale` : `LOCALE`, requis.
- `translations` : liste de 1 à 6 objets `{ locale: LOCALE, subject: chaîne, body: chaîne }`,
  requis. Après NFC : `subject` 0 à 200 points de code, `body` 1 à 2 000 ; les deux sont des textes
  de gabarit valides (§4).
- `expected_version` : entier de 0 à 10^9, optionnel. Version courante attendue (0 = « le gabarit ne
  doit pas exister »).

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT` : forme (dont syntaxe des textes et longueurs) ; puis deux langues identiques
  dans `translations`, ou `default_locale` absente des langues de `translations`.
2. `CONFLICT` : `expected_version` fourni et différent de la version courante (0 si le gabarit
  n'existe pas).
3. `FAILED_PRECONDITION` : le gabarit existe et est archivé.
4. `FAILED_PRECONDITION` : le gabarit existe et `category` diffère de sa catégorie.

Effet : nouvelle version = version courante + 1 (1 à la création), avec les traductions NFC et
`created_at = at`. Les traductions de la version précédente ne sont **pas** reprises : la nouvelle
version contient exactement `translations`.

Réponse : `{ ok: true, template_id, version, category, default_locale, locales, created }` —
`locales` dans l'ordre canonique, `created` vaut `true` si le gabarit vient d'être créé.

Erreurs : `INVALID_ARGUMENT`, `CONFLICT`, `FAILED_PRECONDITION`.

Exemple :

    → {"op":"notifications.upsert_template","args":{"org":"acme","template_id":"invoice_due","category":"billing","default_locale":"fr",
       "translations":[
         {"locale":"fr","subject":"Facture {{ref|upper}}","body":"Bonjour {{name}}, {{count|plural:one=# facture;many=# de factures;other=# factures}} pour {{amount|money}}, échéance le {{due|date}}."},
         {"locale":"en","subject":"Invoice {{ref|upper}}","body":"Hello {{name}}, {{count|plural:one=# invoice;other=# invoices}} for {{amount|money}}, due {{due|date}}."},
         {"locale":"de","subject":"Rechnung {{ref|upper}}","body":"Hallo {{name}}, {{count|plural:one=# Rechnung;other=# Rechnungen}} über {{amount|money}}, fällig am {{due|date}}."}]}}
    ← {"ok":true,"template_id":"invoice_due","version":1,"category":"billing","default_locale":"fr","locales":["fr","en","de"],"created":true}

    → même gabarit avec "category":"account"              ← {"ok":false,"error":"FAILED_PRECONDITION"}
    → même gabarit avec "expected_version":0              ← {"ok":false,"error":"CONFLICT"}
    → body "x {{n|plural:one=a}}" (pas de forme other)    ← {"ok":false,"error":"INVALID_ARGUMENT"}

### 7.2 `notifications.get_template`

Arguments : `org` (`ID`), `template_id` (`ID`), `version` (entier de 1 à 10^9, optionnel ; défaut :
version courante).

Contrôles : `INVALID_ARGUMENT` ; `NOT_FOUND` (gabarit inconnu) ; `NOT_FOUND` (version inexistante).

Réponse : `{ ok: true, template_id, category, archived, version, latest_version, default_locale,
translations, created_at }` — `version`, `default_locale`, `translations` et `created_at` sont ceux
de la version demandée ; `latest_version` est la version courante ; `translations` est la liste des
`{ locale, subject, body }` (textes NFC, **non rendus**) dans l'ordre canonique des langues.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`.

### 7.3 `notifications.list_templates`

Arguments : `org` ; `category` (`CATEGORY`, optionnel) ; `include_archived` (booléen, défaut
`false`) ; `cursor` (`ID`, optionnel) ; `limit` (1 à 100, défaut 20).

Contrôles : `INVALID_ARGUMENT`.

Filtrage : catégorie égale si fournie ; gabarits archivés exclus sauf `include_archived: true`.
Tri : `template_id` croissant. Pagination : §2.4.

Réponse : `{ ok: true, items: [résumé de gabarit…], next_cursor }`.

Erreurs : `INVALID_ARGUMENT`.

Exemple (après archivage de `invoice_due`) :

    → {"op":"notifications.list_templates","args":{"org":"acme","include_archived":true}}
    ← {"ok":true,"items":[{"template_id":"invoice_due","category":"billing","version":1,"default_locale":"fr","locales":["fr","en","de"],"archived":true}],"next_cursor":null}

### 7.4 `notifications.archive_template`

Arguments : `org`, `template_id`.

Contrôles : `INVALID_ARGUMENT` ; `NOT_FOUND` ; `FAILED_PRECONDITION` (déjà archivé).

Effet : `archived = true`. Un gabarit archivé ne peut plus être envoyé (`send`) ni modifié
(`upsert_template`) ; il reste consultable et prévisualisable. Les remises déjà créées ne sont pas
touchées.

Réponse : `{ ok: true, template_id, archived: true, version }` (`version` = version courante).

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`, `FAILED_PRECONDITION`.

### 7.5 `notifications.preview`

Rend un gabarit sans rien enregistrer.

Arguments : `org` ; `template_id` ; `vars` (§5.1, requis) ; `locale` (`LOCALE`, optionnel) ;
`channel` (`CHANNEL`, défaut `"email"`) ; `version` (1 à 10^9, défaut version courante).

Contrôles : `INVALID_ARGUMENT` ; `NOT_FOUND` (gabarit) ; `NOT_FOUND` (version) ;
`FAILED_PRECONDITION` (rendu, §5.1).

La langue suit le §6.1 avec **seulement** l'argument `locale` (les préférences ne sont pas lues).
Les gabarits archivés sont prévisualisables.

Réponse : `{ ok: true, template_id, version, locale, fallback, channel, subject, body }`, `subject`
et `body` adaptés au canal (§5.7).

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`, `FAILED_PRECONDITION`.

Exemples (gabarit `invoice_due` ci-dessus ; `␣` désigne U+202F, `⍽` U+00A0) :

    → {"op":"notifications.preview","args":{"org":"acme","template_id":"invoice_due","locale":"en",
        "vars":{"ref":"f-12","name":"Ann","count":1234,"amount":123456,"due":"2026-04-01"}}}
    ← {"ok":true,"template_id":"invoice_due","version":1,"locale":"en","fallback":false,"channel":"email",
       "subject":"Invoice F-12","body":"Hello Ann, 1,234 invoices for €1,234.56, due April 1, 2026."}

    → {"op":"notifications.preview","args":{"org":"acme","template_id":"invoice_due","locale":"fr",
        "vars":{"ref":"f-12","name":"Zoé","count":0,"amount":-5,"due":"2026-04-01"}}}
    ← {"ok":true,...,"locale":"fr","fallback":false,"channel":"email","subject":"Facture F-12",
       "body":"Bonjour Zoé, 0 facture pour -0,05⍽€, échéance le 1er avril 2026."}

    → {"op":"notifications.preview","args":{"org":"acme","template_id":"invoice_due","locale":"es","channel":"sms",
        "vars":{"ref":"x","name":"Ana","count":2000000,"amount":1234500,"due":"2024-02-29"}}}
    ← {"ok":true,...,"locale":"fr","fallback":true,"channel":"sms","subject":null,
       "body":"Bonjour Ana, 2␣000␣000 de factures pour 12␣345,00⍽€, échéance le 29 février 2024."}

    → même gabarit, "vars":{"ref":"x","name":"Ana","count":"2","amount":1,"due":"2024-02-29"}
    ← {"ok":false,"error":"FAILED_PRECONDITION"}       (count est une chaîne, le pluriel exige un entier)

Troncature `push` (gabarit `it` dont le corps est `{{who}} ha scritto {{n|plural:one=un commento;other=# commenti}}\nApri l'app.`
et le sujet vide) : le corps rendu de 147 points de code devient ses 119 premiers points de code
suivis de `…` ; le sujet vide reste `""`.

### 7.6 `notifications.set_preferences`

Arguments :
- `org`, `recipient` : `ID`, requis.
- `locale` : `LOCALE` ou `null`, optionnel.
- `utc_offset_minutes` : entier de −720 à 840, multiple de 15, optionnel.
- `quiet_hours` : `{ start: HH:MM, end: HH:MM }` avec `start ≠ end`, ou `null`, optionnel.
- `digest_hour` : entier de 0 à 23, optionnel.
- `categories` : liste de 0 à 5 objets `{ category: CATEGORY, channels: [CHANNEL…], digest: DIGEST }`,
  catégories sans doublon, `channels` de 0 à 4 canaux sans doublon, optionnel.

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT` : forme (bornes, doublons, `start = end`).
2. `FAILED_PRECONDITION` : les préférences résultantes violent un invariant `security` (§3.2).

Effet : on part des préférences actuelles (ou des défauts) ; chaque champ **fourni** remplace la
valeur actuelle (`null` efface `locale` ou `quiet_hours`) ; chaque entrée de `categories` remplace
entièrement les `channels` et le `digest` de sa catégorie, les autres catégories restant
inchangées ; `channels` est réordonné dans l'ordre canonique ; `customized` devient `true`. Un
appel sans champ optionnel est valide et ne fait que poser `customized: true`.

Réponse : vue préférences.

Erreurs : `INVALID_ARGUMENT`, `FAILED_PRECONDITION`.

Exemple :

    → {"op":"notifications.set_preferences","args":{"org":"acme","recipient":"u1","locale":"de","utc_offset_minutes":60,
        "quiet_hours":{"start":"22:00","end":"07:30"},
        "categories":[{"category":"billing","channels":["inapp","email","sms"],"digest":"daily"}]}}
    ← {"ok":true,"recipient":"u1","locale":"de","utc_offset_minutes":60,"quiet_hours":{"start":"22:00","end":"07:30"},"digest_hour":8,
       "categories":[{"category":"account","channels":["email","inapp"],"digest":"immediate"},
                     {"category":"billing","channels":["email","sms","inapp"],"digest":"daily"},
                     {"category":"security","channels":["email","sms"],"digest":"immediate"},
                     {"category":"activity","channels":["push","inapp"],"digest":"immediate"},
                     {"category":"marketing","channels":[],"digest":"immediate"}],"customized":true}

    → {"op":"notifications.set_preferences","args":{"org":"acme","recipient":"u2",
        "categories":[{"category":"security","channels":["sms"],"digest":"immediate"}]}}
    ← {"ok":false,"error":"FAILED_PRECONDITION"}

### 7.7 `notifications.get_preferences`

Arguments : `org`, `recipient`.

Contrôles : `INVALID_ARGUMENT`. Un destinataire inconnu n'est pas une erreur : la réponse porte les
défauts avec `customized: false`.

Réponse : vue préférences. Erreurs : `INVALID_ARGUMENT`.

### 7.8 `notifications.send`

Arguments : `org`, `notification_id`, `recipient`, `template_id` (`ID`, requis) ; `vars` (§5.1,
requis) ; `locale` (`LOCALE`, optionnel, prioritaire sur la préférence).

Contrôles, dans l'ordre :
1. `INVALID_ARGUMENT` : forme.
2. `ALREADY_EXISTS` : `notification_id` déjà utilisé dans l'organisation (quel que soit son
   contenu : pas d'idempotence).
3. `NOT_FOUND` : gabarit inconnu.
4. `FAILED_PRECONDITION` : gabarit archivé.
5. `FAILED_PRECONDITION` : erreur de rendu (§5.1), avec la version courante, dans la langue choisie.

Effet : rendu du sujet et du corps (version courante, langue §6.1), création des remises (§6.2),
enregistrement de la notification avec le prochain `seq`.

Réponse : vue notification.

Erreurs : `INVALID_ARGUMENT`, `ALREADY_EXISTS`, `NOT_FOUND`, `FAILED_PRECONDITION`.

Exemple (préférences de `u1` ci-dessus) :

    → {"at":"2026-03-02T22:30:00Z","op":"notifications.send","args":{"org":"acme","notification_id":"n1","recipient":"u1",
        "template_id":"invoice_due","vars":{"ref":"a1","name":"Udo","count":3,"amount":9900,"due":"2026-03-10"}}}
    ← {"ok":true,"notification_id":"n1","recipient":"u1","template_id":"invoice_due","template_version":1,"category":"billing",
       "locale":"de","fallback":false,"created_at":"2026-03-02T22:30:00Z","subject":"Rechnung A1",
       "body":"Hallo Udo, 3 Rechnungen über 99,00⍽€, fällig am 10. März 2026.",
       "deliveries":[
         {"channel":"email","status":"digest_pending","subject":"Rechnung A1","body":"Hallo Udo, …","release_at":"2026-03-03T07:00:00Z","digest_id":null,"read_at":null},
         {"channel":"sms","status":"deferred","subject":null,"body":"Hallo Udo, …","release_at":"2026-03-03T06:30:00Z","digest_id":null,"read_at":null},
         {"channel":"inapp","status":"sent","subject":"Rechnung A1","body":"Hallo Udo, …","release_at":null,"digest_id":null,"read_at":null}]}

(`…` abrège ici le corps complet, identique au `body` de la notification.)

Envoi avec `"locale":"it"` (non traduit) : `"locale":"fr","fallback":true`. Second envoi avec le
même `notification_id` : `{"ok":false,"error":"ALREADY_EXISTS"}`, avant tout autre contrôle métier.

Catégorie `security` en heures calmes : toutes les remises sont `sent` (exemple : `login_alert`,
destinataire au décalage −180 avec heures calmes 21:00–08:00, `at = 2026-06-02T01:10:00Z`, langue
`pt` : corps `Novo acesso de Porto em 1 de junho de 2026.`, remises `email` et `sms` à `sent`).

### 7.9 `notifications.flush`

Arguments : `org`.

Contrôles : `INVALID_ARGUMENT`.

Effet : §6.3 et §6.4.

Réponse : `{ ok: true, released: [{ notification_id, channel, release_at }…], digests:
[{ digest_id, recipient, category, count }…] }`, chaque liste dans l'ordre du §6.3 (listes vides
possibles).

Erreurs : `INVALID_ARGUMENT`.

Exemple (suite de 7.8 ; `n2` envoyé à 22:40 puis annulé) :

    → {"at":"2026-03-03T06:31:00Z","op":"notifications.flush","args":{"org":"acme"}}
    ← {"ok":true,"released":[{"notification_id":"n1","channel":"sms","release_at":"2026-03-03T06:30:00Z"}],"digests":[]}
    → {"at":"2026-03-03T07:00:00Z","op":"notifications.flush","args":{"org":"acme"}}
    ← {"ok":true,"released":[],"digests":[{"digest_id":"DG-000001","recipient":"u1","category":"billing","count":1}]}

Résumé horaire, décalage −180 : trois notifications `activity` envoyées à 01:20, 01:50 et 01:55 Z
(22:20 à 22:55 locales) ont toutes `release_at = 2026-06-02T02:00:00Z` (23:00 locale) et forment
un seul résumé de `count` 3, dans la langue de la première (`it`) : sujet `3 nuove notifiche`.

### 7.10 `notifications.get_notification`

Arguments : `org`, `notification_id`. Contrôles : `INVALID_ARGUMENT` ; `NOT_FOUND`.

Réponse : vue notification (état courant des remises). Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`.

### 7.11 `notifications.list_notifications`

Arguments : `org` ; `recipient` (`ID`), `category` (`CATEGORY`), `status` (`STATUS`), tous
optionnels ; `cursor` (`^[0-9]{1,9}$`) ; `limit` (1 à 100, défaut 20).

Contrôles : `INVALID_ARGUMENT`.

Filtrage (conjonction) : destinataire égal ; catégorie égale ; `status` : au moins une remise de la
notification a ce statut. Tri : `seq` croissant. Pagination : §2.4 (`next_cursor` = `seq` du dernier
élément, en décimal).

Réponse : `{ ok: true, items: [{ notification_id, recipient, template_id, category, created_at,
deliveries: [{ channel, status }…] }…], next_cursor }`.

Erreurs : `INVALID_ARGUMENT`.

Exemple :

    → {"op":"notifications.list_notifications","args":{"org":"acme","limit":1}}
    ← {"ok":true,"items":[{"notification_id":"n1","recipient":"u1","template_id":"invoice_due","category":"billing",
       "created_at":"2026-03-02T22:30:00Z","deliveries":[{"channel":"email","status":"digested"},{"channel":"sms","status":"sent"},
       {"channel":"inapp","status":"sent"}]}],"next_cursor":"1"}
    → {"op":"notifications.list_notifications","args":{"org":"acme","cursor":"1","status":"cancelled"}}
    ← {"ok":true,"items":[{"notification_id":"n2",…,"deliveries":[{"channel":"email","status":"cancelled"},
       {"channel":"sms","status":"cancelled"},{"channel":"inapp","status":"sent"}]}],"next_cursor":null}

### 7.12 `notifications.mark_read`

Arguments : `org`, `notification_id`.

Contrôles : `INVALID_ARGUMENT` ; `NOT_FOUND` ; `FAILED_PRECONDITION` (la notification n'a pas de
remise `inapp`).

Effet : si `read_at` de la remise `inapp` est `null`, il prend la valeur `at`. Sinon rien (le
premier instant de lecture est conservé).

Réponse : `{ ok: true, notification_id, read_at, changed }` — `changed` vaut `true` si `read_at`
vient d'être posé.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`, `FAILED_PRECONDITION`.

Exemple : premier appel à 07:03 → `{"ok":true,"notification_id":"n1","read_at":"2026-03-03T07:03:00Z","changed":true}` ;
second appel à 07:04 → même `read_at`, `"changed":false`.

### 7.13 `notifications.cancel`

Arguments : `org`, `notification_id`.

Contrôles : `INVALID_ARGUMENT` ; `NOT_FOUND` ; `FAILED_PRECONDITION` (aucune remise `deferred` ni
`digest_pending`).

Effet : chaque remise `deferred` ou `digest_pending` passe à `cancelled` (son `release_at` est
conservé). Les autres remises ne changent pas.

Réponse : `{ ok: true, notification_id, cancelled: [canal…] }` (ordre canonique des canaux).

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`, `FAILED_PRECONDITION`.

Exemple : `n2` (remises `email` en `digest_pending`, `sms` en `deferred`, `inapp` en `sent`) →
`{"ok":true,"notification_id":"n2","cancelled":["email","sms"]}`.

### 7.14 `notifications.get_digest`

Arguments : `org`, `digest_id` (`ID`). Contrôles : `INVALID_ARGUMENT` ; `NOT_FOUND`.

Réponse : `{ ok: true, digest_id, recipient, category, locale, release_at, created_at, count,
notification_ids, subject, body }`.

Erreurs : `INVALID_ARGUMENT`, `NOT_FOUND`.

Exemples :

    → {"op":"notifications.get_digest","args":{"org":"acme","digest_id":"DG-000001"}}
    ← {"ok":true,"digest_id":"DG-000001","recipient":"u1","category":"billing","locale":"de","release_at":"2026-03-03T07:00:00Z",
       "created_at":"2026-03-03T07:00:00Z","count":1,"notification_ids":["n1"],"subject":"1 neue Benachrichtigung","body":"- Rechnung A1"}

    (résumé horaire de l'exemple 7.9, organisation o1)
    ← {"ok":true,"digest_id":"DG-000001","recipient":"r1","category":"activity","locale":"it","release_at":"2026-06-02T02:00:00Z",
       "created_at":"2026-06-02T11:00:00Z","count":3,"notification_ids":["c1","c2","c3"],"subject":"3 nuove notifiche",
       "body":"- Lia ha scritto un commento\n- Comentarios\n- Comentarios"}

La première ligne vient d'une notification au sujet vide : on prend la première ligne de son corps
(`Lia ha scritto un commento`, avant le `\n`).

## 8. Récapitulatif des erreurs

| Opération | Codes possibles |
|---|---|
| `upsert_template` | INVALID_ARGUMENT, CONFLICT, FAILED_PRECONDITION |
| `get_template` | INVALID_ARGUMENT, NOT_FOUND |
| `list_templates` | INVALID_ARGUMENT |
| `archive_template` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION |
| `preview` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION |
| `set_preferences` | INVALID_ARGUMENT, FAILED_PRECONDITION |
| `get_preferences` | INVALID_ARGUMENT |
| `send` | INVALID_ARGUMENT, ALREADY_EXISTS, NOT_FOUND, FAILED_PRECONDITION |
| `flush` | INVALID_ARGUMENT |
| `get_notification` | INVALID_ARGUMENT, NOT_FOUND |
| `list_notifications` | INVALID_ARGUMENT |
| `mark_read` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION |
| `cancel` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION |
| `get_digest` | INVALID_ARGUMENT, NOT_FOUND |

## 9. Persistance

Tout l'état (gabarits et toutes leurs versions, préférences, notifications avec leurs remises,
résumés, compteurs `seq` et `DG-`) survit au redémarrage du processus sur le même `BENCH_DATA_DIR`.
Les opérations de lecture (`get_*`, `list_*`, `preview`) n'ont aucun effet.

## 10. Conseils de découpage (non normatif)

Une mise en œuvre soignée sépare : le domaine (gabarits, versions, notifications, remises,
résumés) ; la validation des arguments ; l'analyseur de gabarits (un arbre d'emplacements, analysé
à l'enregistrement et réutilisé au rendu) ; un service de langues par locale (pluriel, nombres,
montants, dates, phrases de résumé) testé table par table ; le calcul horaire (heure locale,
heures calmes, prochaines échéances) ; un ordonnanceur pur pour `flush` ; la persistance.
