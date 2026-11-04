# Module `crm` — contacts, sociétés, doublons, fusion, pipeline et activités

## 1. Objet

Le module `crm` tient le fichier commercial d'une organisation : les **sociétés**, les **contacts**
(personnes) rattachés ou non à une société, les **opportunités** (« deals ») qui avancent dans un
pipeline à étapes avec un montant, et l'**historique d'activités** (appels, courriels, rendez-vous,
notes) de chaque contact. Il normalise les coordonnées saisies (courriel, téléphone au format
E.164 simplifié), détecte les doublons probables avec un score documenté, fusionne deux fiches
selon des règles de conservation des champs, et offre une recherche filtrée et paginée.

Le module ne dépend d'aucun autre module (`depends_on: []`). Il ne lit ni n'écrit aucun état
F-PLATFORM.

Toutes les données sont rangées par **organisation** : chaque opération porte un argument `org`,
et deux organisations ne partagent rien (un même `contact_id` peut exister dans deux organisations
sans rapport entre eux). Une organisation n'a pas besoin d'être créée : elle existe dès qu'une
opération y écrit, et une organisation sur laquelle rien n'a été écrit se comporte comme vide.

## 2. Conventions communes

### 2.1 Requêtes, réponses, horloge

- Une opération reçoit `args` (un objet JSON) et l'instant `at` de la requête
  (`'AAAA-MM-JJTHH:MM:SSZ'`, UTC). `at` est **la seule horloge** : aucune lecture de l'horloge
  système, du fuseau ou de la locale de l'hôte, aucun hasard.
- Succès : `{ "ok": true, ... }` avec exactement les champs décrits. Échec :
  `{ "ok": false, "error": "<CODE>" }`, **sans aucun effet** sur l'état.
- Un champ de réponse décrit comme « chaîne ou `null` » est toujours présent (valeur `null`
  quand il n'y a rien) ; seules les réponses de `crm.normalize` ont des champs conditionnels.
- L'ordre des listes est significatif ; l'ordre des clés d'objet ne l'est pas.

### 2.2 Contrôle de forme (INVALID_ARGUMENT, toujours en premier)

Chaque opération déclare ses champs. `args` doit être un objet JSON (pas un tableau, pas `null`).
Donne `INVALID_ARGUMENT` :

- un champ inconnu (non déclaré pour l'opération) ;
- un champ obligatoire absent ;
- un champ de mauvais type ou hors de ses bornes. Un champ déclaré « optionnel » peut être
  absent ; il ne peut être `null` que si sa description le dit (« ou `null` »).
- un entier doit être un nombre JSON entier (`3.0` est accepté car c'est la même valeur JSON
  que `3` ; `3.5` ne l'est pas) ; un booléen doit être `true` ou `false`.

Les contrôles spécifiques à chaque opération (normalisation, règles croisées entre arguments)
font aussi partie de l'étape INVALID_ARGUMENT, sauf quand l'ordre des contrôles de l'opération
les place explicitement plus loin.

### 2.3 Formats

| Nom | Format |
|---|---|
| identifiant | chaîne de 1 à 64 caractères dans `[A-Za-z0-9_-]` (`org`, `company_id`, `contact_id`, `deal_id`, curseurs de contacts et d'activités) |
| instant | `'AAAA-MM-JJTHH:MM:SSZ'`, date calendaire valide (années bissextiles grégoriennes), heures 00–23, minutes et secondes 00–59 |
| date | `'AAAA-MM-JJ'`, date calendaire valide |
| montant | entier de centimes, de 0 à 10 000 000 000 inclus |
| pourcentage | entier de 0 à 100 |
| points de base | entier, 10 000 = 100 % |

Les instants et dates se comparent comme chaînes (l'ordre lexicographique est l'ordre
chronologique). La **date de `at`** est ses dix premiers caractères.

Toute comparaison de chaînes (tris, égalités) se fait **par points de code**, sans locale. Toutes
les clés de tri utilisées par ce module sont en ASCII, si bien que l'ordre des unités de code
UTF-16 et celui des points de code coïncident.

### 2.4 Normalisation des textes libres

Les champs `name`, `first_name`, `last_name`, `title`, `subject`, `query` sont des **textes**.
Le texte normalisé `normText(s)` est obtenu ainsi, dans cet ordre :

1. mise en forme Unicode **NFC** ;
2. chaque suite d'un ou plusieurs caractères parmi espace (U+0020), tabulation (U+0009), saut de
   ligne (U+000A) et retour chariot (U+000D) est remplacée par **une** espace ;
3. suppression de l'espace de tête et de l'espace de queue éventuelles.

La longueur d'un texte se compte en **points de code** du texte normalisé. Un texte dont la
longueur normalisée sort des bornes de son champ donne INVALID_ARGUMENT (un texte fait
uniquement d'espaces a donc une longueur 0). Le module **stocke et renvoie** le texte normalisé
(casse et accents conservés).

Exemple : `"  Durand   Industries "` → `"Durand Industries"`.

### 2.5 Repli pour la comparaison des noms (`fold`)

Pour comparer des noms (doublons, recherche, tri) on utilise `fold(s)` :

1. décomposition Unicode **NFD** ;
2. suppression des marques combinantes U+0300 à U+036F ;
3. passage en minuscules des seules lettres ASCII `A`–`Z` ;
4. chaque suite d'un ou plusieurs caractères **hors** de `[a-z0-9]` est remplacée par une espace ;
5. suppression des espaces de tête et de queue.

Le résultat ne contient que `[a-z0-9 ]`. Exemples : `"Hélène"` → `"helene"`,
`"Jean-Luc"` → `"jean luc"`, `"O'Neil"` → `"o neil"`, `"Müller"` → `"muller"`,
`"ß"` → `""` (le ß n'a pas de décomposition, il devient séparateur puis disparaît).
Les **jetons** d'un texte sont les morceaux de `fold(s)` séparés par une espace (aucun jeton si
`fold(s)` est vide).

### 2.6 Pagination

Les opérations paginées (`crm.scan_duplicates`, `crm.list_activities`, `crm.search_contacts`)
prennent `limit` et un `cursor` optionnel, et répondent `next_cursor` et `total`.

- La liste complète `L` est d'abord filtrée puis triée selon l'ordre total de l'opération.
- Sans `cursor`, la page commence au premier élément de `L`.
- Avec `cursor`, le curseur **désigne le dernier élément de la page précédente** (son
  identifiant). On calcule la clé de tri **actuelle** de cet élément (même s'il ne passe plus les
  filtres), et la page commence au premier élément de `L` dont la clé est **strictement
  supérieure** dans l'ordre de tri (fin de liste s'il n'y en a pas).
- La page contient au plus `limit` éléments à partir de ce point.
- `next_cursor` est l'identifiant du dernier élément de la page **s'il reste au moins un élément
  après la page** dans `L`, sinon `null`.
- `total` est le nombre d'éléments de `L` (toutes pages confondues), indépendamment du curseur.

Le format du curseur et la condition qui le rend invalide sont donnés par chaque opération.

## 3. Modèle de données

### 3.1 Société (`company`)

| Champ | Type | Règle |
|---|---|---|
| `company_id` | identifiant | unique dans l'organisation, fourni par l'appelant |
| `name` | texte 1–120 | normalisé §2.4 |
| `domain` | chaîne ou `null` | domaine normalisé (§4.3) ; **unique** parmi les sociétés de l'organisation quand il n'est pas `null` |
| `created_at` | instant | `at` de la création |
| `updated_at` | instant | `at` de la dernière modification |

Vue `company` renvoyée : `{ company_id, name, domain, created_at, updated_at }`.

### 3.2 Contact (`contact`)

| Champ | Type | Règle |
|---|---|---|
| `contact_id` | identifiant | unique dans l'organisation (contacts fusionnés compris), fourni par l'appelant |
| `first_name`, `last_name` | texte 1–80 | normalisés §2.4 |
| `email` | chaîne ou `null` | forme normalisée `value` du §4.1 |
| `phone` | chaîne ou `null` | forme E.164 `value` du §4.2, `"+"` suivi de chiffres |
| `country` | code pays | l'un de `BE CH DE ES FR GB LU US` (§4.2) ; sert à interpréter les numéros nationaux ; défaut `FR` |
| `company_id` | identifiant ou `null` | société de l'organisation |
| `tags` | liste de chaînes | étiquettes normalisées (§4.4), sans doublon, triées par points de code croissants |
| `status` | `"active"` ou `"merged"` | `"merged"` après absorption par une fusion |
| `merged_into` | identifiant ou `null` | contact qui l'a absorbé, `null` si actif |
| `created_at` | instant | création (voir aussi la fusion) |
| `updated_at` | instant | dernière modification |
| `last_activity_at` | instant ou `null` | plus grand `occurred_at` des activités enregistrées sur ce contact (voir §5.15 et §5.10) |

Invariants :

- un contact **actif** a toujours au moins un moyen de contact : `email` ou `phone` non `null` ;
- un contact `merged` est **figé** : aucune opération ne le modifie plus, il ne participe plus à
  la détection de doublons, ne peut recevoir ni opportunité ni activité ;
- `status = "merged"` ⇔ `merged_into ≠ null`.

Vue `contact` renvoyée : `{ contact_id, first_name, last_name, email, phone, country,
company_id, tags, status, merged_into, created_at, updated_at, last_activity_at }`.

### 3.3 Opportunité (`deal`)

| Champ | Type | Règle |
|---|---|---|
| `deal_id` | identifiant | unique dans l'organisation |
| `contact_id` | identifiant | contact porteur (réaffecté par une fusion) |
| `company_id` | identifiant ou `null` | **copie** du `company_id` du contact à la création ; jamais recalculé ensuite |
| `title` | texte 1–120 | normalisé |
| `amount_cents` | montant | |
| `stage` | étape | voir ci-dessous |
| `expected_close` | date ou `null` | date de signature prévue |
| `lost_reason` | chaîne ou `null` | `price`, `competitor`, `no_budget`, `no_decision`, `other` quand `stage = "lost"`, sinon `null` |
| `created_at`, `updated_at` | instant | |
| `closed_at` | instant ou `null` | `at` du passage en `won`/`lost`, `null` tant que l'opportunité est ouverte |
| `history` | liste | une entrée `{ stage, at, amount_cents }` par création et par changement d'étape, dans l'ordre chronologique d'enregistrement |

Étapes, dans l'**ordre du pipeline**, avec leur probabilité :

| Rang | `stage` | `probability_pct` | Nature |
|---|---|---|---|
| 0 | `lead` | 10 | ouverte |
| 1 | `qualified` | 25 | ouverte |
| 2 | `proposal` | 50 | ouverte |
| 3 | `negotiation` | 75 | ouverte |
| 4 | `won` | 100 | fermée, définitive |
| 5 | `lost` | 0 | fermée, réouvrable |

**Arrondi pondéré** : `pondéré(x, p) = floor((x × p + 50) / 100)` (arrondi au centime le plus
proche, moitié vers le haut ; tous les termes sont des entiers positifs ou nuls).

Vue `deal` renvoyée : `{ deal_id, contact_id, company_id, title, amount_cents, stage,
probability_pct, weighted_cents, expected_close, lost_reason, created_at, updated_at, closed_at,
history }` où `probability_pct` est la probabilité de l'étape courante et `weighted_cents =
pondéré(amount_cents, probability_pct)` (calculé sur l'opportunité seule).

### 3.4 Activité (`activity`)

| Champ | Type | Règle |
|---|---|---|
| `activity_id` | chaîne | générée : `"ACT-"` suivi du numéro de séquence de l'organisation écrit en décimal, complété à gauche par des zéros jusqu'à 6 chiffres (`ACT-000001`, …, `ACT-999999`, `ACT-1000000`) |
| `contact_id` | identifiant | contact concerné (réaffecté par une fusion) |
| `deal_id` | identifiant ou `null` | opportunité liée |
| `kind` | chaîne | `call`, `email`, `meeting`, `note` ; `merge` est réservé aux activités créées par la fusion |
| `subject` | texte 1–200 | normalisé |
| `occurred_at` | instant | moment où l'activité a eu lieu |
| `logged_at` | instant | `at` de son enregistrement |

Le numéro de séquence est un compteur **par organisation**, qui commence à 1 et augmente de 1 à
chaque activité créée (par `crm.log_activity` ou par `crm.merge_contacts`). Il n'est jamais
réutilisé. Vue `activity` : `{ activity_id, contact_id, deal_id, kind, subject, occurred_at,
logged_at }`.

## 4. Règles de normalisation

### 4.1 Courriel

Algorithme `normEmail(entrée)` ; la première règle qui échoue donne le motif (`reason`) :

1. `s` = entrée mise en NFC, puis privée des caractères espace, tabulation, LF et CR de tête et de
   queue. Si `s` est vide → `empty`.
2. Si `s` compte plus de 254 points de code → `length`.
3. `s` doit contenir **exactement un** `@` → sinon `at_sign`. On découpe en partie locale (avant)
   et domaine (après).
4. Partie locale : 1 à 64 caractères, tous dans
   ``A–Z a–z 0–9 . ! # $ % & ' * + / = ? ^ _ ` { | } ~ -``, ne commence ni ne finit par `.`, ne
   contient pas `..` → sinon `local_part`. (Tout caractère non ASCII est donc refusé.)
5. Domaine : passé en minuscules ASCII, puis validé par la règle de domaine (§4.3, **sans** le
   retrait de `www.`) → sinon `domain`.
6. Forme normalisée `value` = partie locale en minuscules ASCII + `@` + domaine.
7. Clé de doublon `key` : on part de la partie locale et du domaine normalisés.
   - si le domaine est `gmail.com` ou `googlemail.com` : on retire tous les `.` de la partie
     locale et le domaine devient `gmail.com` ;
   - puis, pour tout domaine : si la partie locale contient un `+` à une position autre que la
     première, on la coupe juste avant le **premier** `+` (« sous-adresse »).
   - `key` = partie locale résultante + `@` + domaine résultant.

Le contact stocke `value` (la sous-adresse `+…` est conservée) ; `key` ne sert qu'à la détection
de doublons.

| Entrée | `value` | `key` |
|---|---|---|
| `" Helene.Durand+crm@Durand-Ind.fr "` | `helene.durand+crm@durand-ind.fr` | `helene.durand@durand-ind.fr` |
| `"J.Doe+News@GoogleMail.com"` | `j.doe+news@googlemail.com` | `jdoe@gmail.com` |
| `"+promo@exemple.org"` | `+promo@exemple.org` | `+promo@exemple.org` |
| `"a..b@x.fr"` | invalide, `local_part` | |
| `"a@b@c.fr"` | invalide, `at_sign` | |
| `"x@exemple.c0m"` | invalide, `domain` | |

### 4.2 Téléphone (E.164 simplifié)

Table des pays connus (et seuls codes pays acceptés en argument `country`) :

| `country` | indicatif | préfixe national (« trunk ») | longueur du numéro national significatif (NSN) |
|---|---|---|---|
| `BE` | 32 | `0` | 8 à 9 |
| `CH` | 41 | `0` | 9 |
| `DE` | 49 | `0` | 6 à 13 |
| `ES` | 34 | (aucun) | 9 |
| `FR` | 33 | `0` | 9 |
| `GB` | 44 | `0` | 9 à 10 |
| `LU` | 352 | (aucun) | 6 à 11 |
| `US` | 1 | `1` | 10 |

Les indicatifs sont sans préfixe commun entre eux : au plus un indicatif de la table est préfixe
d'une suite de chiffres donnée.

Algorithme `normPhone(entrée, country)` ; la première règle qui échoue donne le motif :

1. `s` = entrée en NFC, privée des espaces/tabulations/LF/CR de tête et de queue. Vide → `empty`.
2. Chaque caractère de `s` doit être un chiffre `0`–`9`, une espace, `-`, `.`, `(`, `)`, ou un
   `+` **en première position uniquement** → sinon `characters`.
3. `chiffres` = les chiffres de `s`, dans l'ordre (tout le reste est retiré).
4. **Forme internationale** si `s` commence par `+` (`intl = chiffres`) ou si `chiffres`
   commence par `00` (`intl = chiffres` privé de ces deux zéros). Alors :
   1. `intl` doit compter 8 à 15 chiffres → sinon `length` ;
   2. `intl` ne doit pas commencer par `0` → sinon `leading_zero` ;
   3. si un indicatif de la table est préfixe de `intl`, le reste (NSN) doit avoir une longueur
      dans la plage du pays → sinon `length` ; puis ne pas commencer par `0` → sinon
      `leading_zero` ;
   4. un indicatif hors table est accepté tel quel (seules les règles 4.1 et 4.2 s'appliquent) ;
   5. `value` = `"+" + intl`.
5. **Forme nationale** sinon, interprétée selon `country` :
   1. si le pays a un préfixe national et que `chiffres` commence par lui, on le retire **une
      fois** ; le reste est le NSN ;
   2. la longueur du NSN doit être dans la plage du pays → sinon `length` ;
   3. le NSN ne doit pas commencer par `0` → sinon `leading_zero` ;
   4. `value` = `"+" + indicatif + NSN`.

La notation `(0)` n'a aucun traitement particulier : ses chiffres comptent.

| Entrée | `country` | Résultat |
|---|---|---|
| `"06 12 34 56 78"` | FR | `+33612345678` |
| `"+33 6 12 34 56 78"` | (tous) | `+33612345678` |
| `"0033612345678"` | (tous) | `+33612345678` |
| `"0470 12 34 56"` | BE | `+32470123456` |
| `"(212) 555-0100"` | US | `+12125550100` |
| `"+352 621 123 456"` | (tous) | `+352621123456` |
| `"+7 912 345 67 89"` | (tous) | `+79123456789` (indicatif hors table) |
| `"+33 06 12 34 56 78"` | (tous) | invalide, `length` (NSN de 10 chiffres) |
| `"0041 (0)79 123 45 67"` | (tous) | invalide, `length` |
| `"06-12-AB"` | FR | invalide, `characters` |

### 4.3 Domaine

Règle de domaine (après passage en minuscules ASCII) : longueur totale 1 à 253 ; au moins deux
étiquettes séparées par `.` ; chaque étiquette fait 1 à 63 caractères dans `[a-z0-9-]` et ne
commence ni ne finit par `-` ; la dernière étiquette ne contient que des lettres `[a-z]`, de 2 à
63.

Pour un **domaine de société** (`crm.create_company`, `crm.update_company`), avant validation :
privation des espaces/tabulations/LF/CR de tête et de queue après NFC, passage en minuscules
ASCII, puis, si le domaine commence par `www.` et compte au moins trois étiquettes, retrait de
ce `www.`. Exemple : `"WWW.Durand-Ind.FR"` → `"durand-ind.fr"` ; `"www.fr"` reste `"www.fr"`.

### 4.4 Étiquettes (`tags`)

Chaque étiquette est privée des espaces/tabulations/LF/CR de tête et de queue, passée en
minuscules ASCII, puis doit correspondre à `[a-z0-9-]{1,32}` (sinon INVALID_ARGUMENT pour tout
l'appel). Les doublons sont éliminés et la liste est triée par points de code croissants.
Exemple : `["VIP","prospect","vip"]` → `["prospect","vip"]`.

## 5. Opérations

Seize opérations. Pour chacune : arguments, ordre exact des contrôles, effets, réponse.
« IA » abrège INVALID_ARGUMENT.

### 5.1 `crm.create_company`

Arguments : `org` (identifiant), `company_id` (identifiant), `name` (texte 1–120), `domain`
(chaîne ou `null`, optionnel ; absent ou `null` = pas de domaine).

Contrôles, dans l'ordre :

1. IA : forme ; `domain` chaîne qui ne passe pas la normalisation de domaine de société (§4.3).
2. ALREADY_EXISTS : une société `company_id` existe déjà dans `org`.
3. CONFLICT : `domain` non `null` et déjà porté par une autre société de `org`.

Effets : crée la société (`created_at = updated_at = at`).
Réponse : `{ ok: true, company: <vue company> }`.

```
→ {"op":"crm.create_company","at":"2026-03-02T09:00:00Z","args":{"org":"acme","company_id":"CO1","name":"  Durand   Industries ","domain":"WWW.Durand-Ind.FR"}}
← {"ok":true,"company":{"company_id":"CO1","name":"Durand Industries","domain":"durand-ind.fr","created_at":"2026-03-02T09:00:00Z","updated_at":"2026-03-02T09:00:00Z"}}
→ {"op":"crm.create_company","at":"2026-03-02T09:01:00Z","args":{"org":"acme","company_id":"CO2","name":"Autre","domain":"durand-ind.fr"}}
← {"ok":false,"error":"CONFLICT"}
```

### 5.2 `crm.update_company`

Arguments : `org`, `company_id`, `name` (texte 1–120, optionnel), `domain` (chaîne ou `null`,
optionnel ; `null` efface le domaine). Au moins un de `name`, `domain` doit être présent.

Contrôles :

1. IA : forme ; ni `name` ni `domain` ; `domain` chaîne invalide (§4.3).
2. NOT_FOUND : société inconnue dans `org`.
3. CONFLICT : nouveau `domain` non `null` porté par une **autre** société (redonner à une société
   son propre domaine n'est pas un conflit).

Effets : remplace les champs fournis ; `updated_at = at` (même si les valeurs sont identiques).
Les contacts déjà rattachés ou non ne sont pas modifiés.
Réponse : `{ ok: true, company: <vue company> }`.

### 5.3 `crm.create_contact`

Arguments :

| Champ | Type | Défaut |
|---|---|---|
| `org` | identifiant | obligatoire |
| `contact_id` | identifiant | obligatoire |
| `first_name`, `last_name` | texte 1–80 | obligatoires |
| `email` | chaîne ou `null` | optionnel, `null` |
| `phone` | chaîne ou `null` | optionnel, `null` |
| `country` | `BE CH DE ES FR GB LU US` | `FR` |
| `company_id` | identifiant ou `null` | optionnel, `null` |
| `tags` | liste de 0 à 10 chaînes | `[]` |

Contrôles :

1. IA, dans cet ordre (seul le code compte, mais tous sont dans l'étape IA) : forme ; `email`
   chaîne invalide (§4.1) ; `phone` chaîne invalide (§4.2, avec `country`) ; une étiquette
   invalide (§4.4) ; ni courriel ni téléphone (les deux absents ou `null`).
2. ALREADY_EXISTS : `contact_id` existe déjà dans `org` (quel que soit son statut).
3. NOT_FOUND : `company_id` non `null` et société inconnue.

Effets : crée le contact actif ; `email`, `phone`, `tags` normalisés ; `created_at = updated_at =
at` ; `last_activity_at = null`.

**Rattachement automatique** : si `company_id` est absent ou `null` et que le courriel est
renseigné, le contact est rattaché à la société dont le `domain` est **exactement égal** à la
partie du courriel normalisé qui suit le `@` (il y en a au plus une, les domaines étant
uniques) ; sinon `company_id = null`. Ce rattachement n'a lieu qu'à la création.

Réponse : `{ ok: true, contact: <vue contact> }`.

```
→ {"op":"crm.create_contact","at":"2026-03-02T09:02:00Z","args":{"org":"acme","contact_id":"C1","first_name":"Hélène","last_name":"Durand","email":" Helene.Durand+crm@Durand-Ind.fr ","phone":"06 12 34 56 78","tags":["VIP","prospect","vip"]}}
← {"ok":true,"contact":{"contact_id":"C1","first_name":"Hélène","last_name":"Durand","email":"helene.durand+crm@durand-ind.fr","phone":"+33612345678","country":"FR","company_id":"CO1","tags":["prospect","vip"],"status":"active","merged_into":null,"created_at":"2026-03-02T09:02:00Z","updated_at":"2026-03-02T09:02:00Z","last_activity_at":null}}
```

Le flux d'exemple (§6) crée ensuite `C2` (« helene DURAND », `helene.durand@durand-ind.fr`, pays
`BE`, sans téléphone ; rattaché automatiquement à `CO1`), `C3` (« Durand Hélène »,
`+33 6 12 34 56 78`) et `C4` (« Henri Durand », `h.durand@gmail.com`).

### 5.4 `crm.update_contact`

Arguments : `org`, `contact_id`, puis, tous optionnels : `first_name`, `last_name` (texte 1–80),
`email` (chaîne ou `null`), `phone` (chaîne ou `null`), `country`, `company_id` (identifiant ou
`null`), `tags` (liste de 0 à 10 chaînes). Au moins un champ optionnel doit être présent. `null`
efface le champ ; un champ absent est inchangé.

Contrôles :

1. IA : forme ; aucun champ optionnel ; `email` chaîne invalide ; étiquette invalide.
2. NOT_FOUND : contact inconnu.
3. FAILED_PRECONDITION : contact `merged`.
4. IA : `phone` chaîne invalide, interprétée avec le **pays effectif** = `country` fourni, sinon
   le pays enregistré du contact.
5. NOT_FOUND : `company_id` non `null` et société inconnue.
6. FAILED_PRECONDITION : après application, le contact n'aurait ni courriel ni téléphone.

Effets : applique les champs fournis (normalisés) ; `country` devient le pays effectif ; un
téléphone déjà enregistré n'est **pas** réinterprété quand seul `country` change ; `tags`
remplace la liste ; `updated_at = at`. Pas de rattachement automatique.
Réponse : `{ ok: true, contact: <vue contact> }`.

```
→ {"op":"crm.update_contact","at":"2026-04-10T09:03:00Z","args":{"org":"acme","contact_id":"C3","phone":null}}
← {"ok":false,"error":"FAILED_PRECONDITION"}
```
(C3 n'a pas de courriel : retirer son téléphone le laisserait sans moyen de contact.)

### 5.5 `crm.get_contact`

Arguments : `org`, `contact_id`.

Contrôles : 1. IA ; 2. NOT_FOUND.

Réponse : `{ ok: true, contact: <vue contact>, deal_ids, activity_count }` où `deal_ids` est la
liste des `deal_id` des opportunités dont `contact_id` est ce contact, triée par points de code
croissants, et `activity_count` le nombre d'activités dont `contact_id` est ce contact. Un contact
`merged` est renvoyé tel quel (ses opportunités et activités ayant été réaffectées, ces deux
valeurs y sont normalement vides/nulles).

```
→ {"op":"crm.get_contact","at":"2026-03-02T09:14:00Z","args":{"org":"acme","contact_id":"C2"}}
← {"ok":true,"contact":{"contact_id":"C2","first_name":"helene","last_name":"DURAND","email":"helene.durand@durand-ind.fr","phone":null,"country":"BE","company_id":"CO1","tags":[],"status":"merged","merged_into":"C1","created_at":"2026-03-02T09:03:00Z","updated_at":"2026-03-02T09:13:00Z","last_activity_at":"2026-03-01T15:00:00Z"},"deal_ids":[],"activity_count":0}
```

### 5.6 `crm.normalize`

Opération sans effet qui expose les règles du §4.

Arguments : `org`, `email` (chaîne, optionnel), `phone` (chaîne, optionnel), `country`
(optionnel, défaut `FR`, ne sert qu'au téléphone). Au moins un de `email`, `phone`.

Contrôles : 1. IA (forme ; ni `email` ni `phone`). Une coordonnée invalide n'est **pas** une
erreur : elle est signalée dans la réponse.

Réponse : `{ ok: true, email?, phone? }` — `email` présent si et seulement si l'argument `email`
l'est, idem pour `phone` :

- `email` : `{ valid: booléen, value: chaîne|null, key: chaîne|null, reason: chaîne|null }` ;
- `phone` : `{ valid: booléen, value: chaîne|null, reason: chaîne|null }`.

Valide : `value` (et `key`) renseignés, `reason = null`. Invalide : `value` (et `key`) `null`,
`reason` ∈ `empty`, `length`, `at_sign`, `local_part`, `domain` (courriel) ou `empty`,
`characters`, `length`, `leading_zero` (téléphone).

```
→ {"op":"crm.normalize","at":"2026-03-02T09:06:00Z","args":{"org":"acme","email":"J.Doe+News@GoogleMail.com","phone":"0041 (0)79 123 45 67"}}
← {"ok":true,"email":{"valid":true,"value":"j.doe+news@googlemail.com","key":"jdoe@gmail.com","reason":null},"phone":{"valid":false,"value":null,"reason":"length"}}
→ {"op":"crm.normalize","at":"2026-03-02T09:06:00Z","args":{"org":"acme","phone":"(212) 555-0100","country":"US"}}
← {"ok":true,"phone":{"valid":true,"value":"+12125550100","reason":null}}
```

### 5.7 Score de doublon

Le score d'une paire de contacts `(a, b)` est la somme des critères suivants, **plafonnée à 100**.
`reasons` liste les codes des critères retenus **dans l'ordre de ce tableau**.

| Code | Points | Condition |
|---|---|---|
| `email` | 50 | les deux courriels non `null` et clés de doublon (§4.1 `key`) égales |
| `phone` | 40 | les deux téléphones non `null` et égaux |
| `name` | 30 | voir critères de nom |
| `name_swapped` | 20 | voir critères de nom |
| `last_name_initial` | 15 | voir critères de nom |
| `last_name` | 10 | voir critères de nom |
| `company` | 10 | les deux `company_id` non `null` et égaux |

**Critères de nom** — évalués seulement si `fold(a.first_name)`, `fold(a.last_name)`,
`fold(b.first_name)`, `fold(b.last_name)` sont **tous non vides** ; au plus **un** s'applique, le
premier vrai de cette liste :

1. `name` : prénoms repliés égaux **et** noms repliés égaux ;
2. `name_swapped` : prénom replié de `a` = nom replié de `b` **et** nom replié de `a` = prénom
   replié de `b` ;
3. `last_name_initial` : noms repliés égaux et premiers caractères des prénoms repliés égaux ;
4. `last_name` : noms repliés égaux.

Niveau : `high` si score ≥ 80, `medium` si score ≥ 50, sinon `low`.
Le score est symétrique. Il se calcule sur les valeurs actuelles des contacts.

### 5.8 `crm.find_duplicates`

Arguments : `org`, `contact_id`, `min_score` (entier 1–100, défaut 50), `limit` (entier 1–50,
défaut 10).

Contrôles : 1. IA ; 2. NOT_FOUND ; 3. FAILED_PRECONDITION (contact `merged`).

Candidats : tous les **autres** contacts **actifs** de `org` dont le score avec le contact
(§5.7) est ≥ `min_score`. Tri : score décroissant, puis `contact_id` croissant. On garde les
`limit` premiers.

Réponse : `{ ok: true, contact_id, candidates: [ { contact_id, score, level, reasons } ] }`.

```
→ {"op":"crm.find_duplicates","at":"2026-03-02T09:07:00Z","args":{"org":"acme","contact_id":"C1","min_score":10}}
← {"ok":true,"contact_id":"C1","candidates":[{"contact_id":"C2","score":90,"level":"high","reasons":["email","name","company"]},{"contact_id":"C3","score":60,"level":"medium","reasons":["phone","name_swapped"]},{"contact_id":"C4","score":15,"level":"low","reasons":["last_name_initial"]}]}
```

(C1/C2 : clés `helene.durand@durand-ind.fr` identiques, « helene durand » des deux côtés, même
société : 50 + 30 + 10. C1/C3 : même téléphone, prénom et nom inversés : 40 + 20. C1/C4 : même
nom, prénoms « helene » et « henri » commençant par `h` : 15.)

### 5.9 `crm.scan_duplicates`

Arguments : `org`, `min_score` (1–100, défaut 50), `limit` (1–100, défaut 20), `cursor`
(chaîne, optionnel).

Paires : toutes les paires `{a, b}` de contacts **actifs** distincts de `org`, écrites avec
`a < b` (points de code), de score ≥ `min_score`. Ordre total : score décroissant, puis `a`
croissant, puis `b` croissant.

Curseur : `"<a>:<b>"` — les identifiants de la dernière paire de la page précédente. Il est
invalide (IA) s'il ne correspond pas à deux identifiants séparés par un seul `:`, si `a < b` est
faux, ou si l'un des deux contacts n'existe pas dans `org` (un contact `merged` existe). Sa clé est
(score actuel de la paire, `a`, `b`), même si la paire ne passe plus les filtres. Pagination §2.6.

Contrôles : 1. IA (forme et curseur).

Réponse : `{ ok: true, pairs: [ { contact_ids: [a, b], score, level, reasons } ], next_cursor,
total }`.

```
→ {"op":"crm.scan_duplicates","at":"2026-03-02T09:08:00Z","args":{"org":"acme","min_score":10,"limit":2}}
← {"ok":true,"pairs":[{"contact_ids":["C1","C2"],"score":90,"level":"high","reasons":["email","name","company"]},{"contact_ids":["C1","C3"],"score":60,"level":"medium","reasons":["phone","name_swapped"]}],"next_cursor":"C1:C3","total":5}
→ {"op":"crm.scan_duplicates","at":"2026-03-02T09:08:00Z","args":{"org":"acme","min_score":10,"limit":2,"cursor":"C1:C3"}}
← {"ok":true,"pairs":[{"contact_ids":["C2","C3"],"score":20,"level":"low","reasons":["name_swapped"]},{"contact_ids":["C1","C4"],"score":15,"level":"low","reasons":["last_name_initial"]}],"next_cursor":"C1:C4","total":5}
```

(La cinquième paire, C2/C4 « last_name_initial » 15, vient après C1/C4 car `C1 < C2`.)

### 5.10 `crm.merge_contacts`

Absorbe le contact secondaire dans le contact principal.

Arguments : `org`, `primary_id`, `secondary_id` (identifiants), `prefer` (liste de 0 à 5 valeurs
parmi `first_name`, `last_name`, `email`, `phone`, `company_id`, optionnel, défaut `[]` ; une
valeur répétée compte une fois).

Contrôles :

1. IA : forme ; `primary_id = secondary_id`.
2. NOT_FOUND : principal inconnu.
3. NOT_FOUND : secondaire inconnu.
4. FAILED_PRECONDITION : l'un des deux est `merged`.

**Règles de conservation** (P = principal, S = secondaire, valeurs avant fusion) :

| Champ de P après fusion | Règle |
|---|---|
| `first_name`, `last_name`, `email`, `phone`, `company_id` | champ **absent** de `prefer` : valeur de P si non `null`, sinon celle de S. Champ **présent** dans `prefer` : valeur de S si non `null`, sinon celle de P |
| `country` | si le `phone` retenu est non `null` : le `country` du contact dont provient ce téléphone (celui dont la valeur a été choisie selon la règle ci-dessus) ; sinon celui de P |
| `tags` | union des deux listes, sans doublon, triée par points de code (aucune limite de taille) |
| `created_at` | le plus ancien des deux |
| `last_activity_at` | `at` (à cause de l'activité de fusion, voir plus bas) |
| `updated_at` | `at` |
| `contact_id`, `status` | inchangés (P reste actif) |

Les noms n'étant jamais `null`, `prefer` contenant `first_name` (ou `last_name`) prend toujours
celui de S.

Effets, dans l'ordre :

1. P reçoit les valeurs ci-dessus ;
2. toute opportunité dont `contact_id = S` passe à `contact_id = P` (`company_id`, `history`,
   `updated_at` de l'opportunité inchangés) ; `moved_deals` est leur nombre ;
3. toute activité dont `contact_id = S` passe à `contact_id = P` (sans autre changement) ;
   `moved_activities` est leur nombre (l'activité de fusion n'en fait pas partie) ;
4. S devient `status = "merged"`, `merged_into = P`, `updated_at = at` ; ses autres champs
   restent tels quels ;
5. une activité est créée : `contact_id = P`, `deal_id = null`, `kind = "merge"`,
   `subject = "merged <secondary_id>"`, `occurred_at = logged_at = at` (elle consomme un numéro de
   séquence).

Réponse : `{ ok: true, contact: <vue contact de P>, moved_deals, moved_activities }`.

```
→ {"op":"crm.merge_contacts","at":"2026-03-02T09:13:00Z","args":{"org":"acme","primary_id":"C1","secondary_id":"C2","prefer":["email"]}}
← {"ok":true,"contact":{"contact_id":"C1","first_name":"Hélène","last_name":"Durand","email":"helene.durand@durand-ind.fr","phone":"+33612345678","country":"FR","company_id":"CO1","tags":["prospect","vip"],"status":"active","merged_into":null,"created_at":"2026-03-02T09:02:00Z","updated_at":"2026-03-02T09:13:00Z","last_activity_at":"2026-03-02T09:13:00Z"},"moved_deals":1,"moved_activities":1}
```

### 5.11 `crm.create_deal`

Arguments : `org`, `deal_id`, `contact_id` (identifiants), `title` (texte 1–120),
`amount_cents` (montant), `stage` (étape **ouverte** : `lead`, `qualified`, `proposal`,
`negotiation` ; défaut `lead`), `expected_close` (date ou `null`, optionnel).

Contrôles :

1. IA : forme (dont `stage` = `won` ou `lost`).
2. ALREADY_EXISTS : `deal_id` existe dans `org`.
3. NOT_FOUND : contact inconnu.
4. FAILED_PRECONDITION : contact `merged`.
5. OUT_OF_RANGE : `expected_close` non `null` et antérieure à la date de `at` (la date du jour
   même est acceptée).

Effets : crée l'opportunité ; `company_id` = `company_id` actuel du contact ; `lost_reason =
null`, `closed_at = null`, `created_at = updated_at = at`, `history = [{ stage, at,
amount_cents }]`.
Réponse : `{ ok: true, deal: <vue deal> }`.

```
→ {"op":"crm.create_deal","at":"2026-03-02T09:11:00Z","args":{"org":"acme","deal_id":"D2","contact_id":"C1","title":"Audit","amount_cents":333333,"stage":"proposal"}}
← {"ok":true,"deal":{"deal_id":"D2","contact_id":"C1","company_id":"CO1","title":"Audit","amount_cents":333333,"stage":"proposal","probability_pct":50,"weighted_cents":166667,"expected_close":null,"lost_reason":null,"created_at":"2026-03-02T09:11:00Z","updated_at":"2026-03-02T09:11:00Z","closed_at":null,"history":[{"stage":"proposal","at":"2026-03-02T09:11:00Z","amount_cents":333333}]}}
```
(`weighted_cents` = floor((333333 × 50 + 50) / 100) = 166667.)

### 5.12 `crm.move_deal`

Arguments : `org`, `deal_id`, `stage` (l'une des six étapes), `amount_cents` (montant,
optionnel : nouveau montant), `reason` (`price`, `competitor`, `no_budget`, `no_decision`,
`other`) — `reason` est **obligatoire** quand `stage = "lost"` et **interdit** sinon.

Contrôles :

1. IA : forme ; `reason` absent avec `stage = "lost"` ou présent avec une autre étape.
2. NOT_FOUND : opportunité inconnue.
3. FAILED_PRECONDITION : l'opportunité est `won` (définitive ; même vers `won`).
4. CONFLICT : `stage` est l'étape courante.
5. FAILED_PRECONDITION : l'opportunité est `lost` et `stage = "won"` (il faut d'abord la
   rouvrir sur une étape ouverte).
6. FAILED_PRECONDITION : étape courante et `stage` toutes deux ouvertes et
   rang(`stage`) < rang(courante) − 1 (on ne recule que d'**une** étape à la fois ; avancer de
   plusieurs étapes est permis).
7. FAILED_PRECONDITION : `stage = "won"` et le montant effectif (`amount_cents` fourni, sinon le
   montant actuel) vaut 0.

Transitions permises en résumé : d'une étape ouverte vers toute étape ouverte plus avancée, vers
l'étape ouverte immédiatement précédente, vers `won` ou `lost` ; de `lost` vers n'importe quelle
étape ouverte (réouverture) ; rien depuis `won`.

Effets : `amount_cents` = montant effectif ; `stage` ; `lost_reason` = `reason` si `lost`,
sinon `null` ; `closed_at` = `at` si `won` ou `lost`, sinon `null` ; `updated_at = at` ; ajout de
`{ stage, at, amount_cents }` (montant effectif) à la fin de `history`.

Réponse : `{ ok: true, deal: <vue deal>, transition }` où `transition` vaut, au premier cas qui
s'applique : `"won"` (cible `won`), `"lost"` (cible `lost`), `"reopened"` (depuis `lost`),
`"forward"` (rang supérieur), `"backward"` (rang inférieur).

```
→ {"op":"crm.move_deal","at":"2026-03-02T09:15:00Z","args":{"org":"acme","deal_id":"D1","stage":"proposal"}}
← {"ok":true,"deal":{"deal_id":"D1","contact_id":"C1","company_id":"CO1","title":"Licence annuelle","amount_cents":1250050,"stage":"proposal","probability_pct":50,"weighted_cents":625025,"expected_close":"2026-04-30","lost_reason":null,"created_at":"2026-03-02T09:10:00Z","updated_at":"2026-03-02T09:15:00Z","closed_at":null,"history":[{"stage":"lead","at":"2026-03-02T09:10:00Z","amount_cents":1250050},{"stage":"proposal","at":"2026-03-02T09:15:00Z","amount_cents":1250050}]},"transition":"forward"}
→ {"op":"crm.move_deal","at":"2026-03-02T09:16:00Z","args":{"org":"acme","deal_id":"D1","stage":"lead"}}
← {"ok":false,"error":"FAILED_PRECONDITION"}
→ {"op":"crm.move_deal","at":"2026-03-02T09:17:00Z","args":{"org":"acme","deal_id":"D2","stage":"lost","reason":"price"}}
← {"ok":true,"deal":{"deal_id":"D2","contact_id":"C1","company_id":"CO1","title":"Audit","amount_cents":333333,"stage":"lost","probability_pct":0,"weighted_cents":0,"expected_close":null,"lost_reason":"price","created_at":"2026-03-02T09:11:00Z","updated_at":"2026-03-02T09:17:00Z","closed_at":"2026-03-02T09:17:00Z","history":[{"stage":"proposal","at":"2026-03-02T09:11:00Z","amount_cents":333333},{"stage":"lost","at":"2026-03-02T09:17:00Z","amount_cents":333333}]},"transition":"lost"}
```

(D1 a été créée par C2 puis réaffectée à C1 par la fusion ; `proposal` → `lead` recule de deux
rangs.)

### 5.13 `crm.get_deal`

Arguments : `org`, `deal_id`. Contrôles : 1. IA ; 2. NOT_FOUND.
Réponse : `{ ok: true, deal: <vue deal> }`.

### 5.14 `crm.pipeline_summary`

Arguments : `org`, `company_id` (identifiant, optionnel), `contact_id` (identifiant, optionnel).

Contrôles :

1. IA.
2. NOT_FOUND : `company_id` fourni et société inconnue.
3. NOT_FOUND : `contact_id` fourni et contact inconnu (un contact `merged` existe ; il n'a plus
   d'opportunité).

Périmètre : les opportunités de `org` dont `company_id` (celui de l'opportunité) est égal au
filtre s'il est fourni, **et** dont `contact_id` est égal au filtre s'il est fourni.

Réponse :

| Champ | Valeur |
|---|---|
| `stages` | six objets, dans l'ordre du pipeline : `{ stage, count, amount_cents, probability_pct, weighted_cents }` — `amount_cents` = somme des montants de l'étape, `weighted_cents = pondéré(amount_cents de l'étape, probability_pct)` (l'arrondi porte sur le **total de l'étape**, pas sur chaque opportunité) |
| `open_count`, `open_amount_cents` | sommes de `count` et `amount_cents` des quatre étapes ouvertes |
| `forecast_cents` | somme des `weighted_cents` des quatre étapes ouvertes |
| `won_count`, `won_amount_cents` | ceux de `won` |
| `lost_count`, `lost_amount_cents` | ceux de `lost` |
| `win_rate_bp` | `floor(won_count × 10000 / (won_count + lost_count))`, ou `null` si `won_count + lost_count = 0` |
| `stale_count` | opportunités ouvertes dont `at − updated_at` ≥ 30 jours (2 592 000 secondes) |
| `overdue_count` | opportunités ouvertes dont `expected_close` non `null` est strictement antérieure à la date de `at` |

```
→ {"op":"crm.pipeline_summary","at":"2026-04-10T09:00:00Z","args":{"org":"acme"}}
← {"ok":true,"stages":[{"stage":"lead","count":0,"amount_cents":0,"probability_pct":10,"weighted_cents":0},{"stage":"qualified","count":0,"amount_cents":0,"probability_pct":25,"weighted_cents":0},{"stage":"proposal","count":1,"amount_cents":1250050,"probability_pct":50,"weighted_cents":625025},{"stage":"negotiation","count":0,"amount_cents":0,"probability_pct":75,"weighted_cents":0},{"stage":"won","count":0,"amount_cents":0,"probability_pct":100,"weighted_cents":0},{"stage":"lost","count":1,"amount_cents":333333,"probability_pct":0,"weighted_cents":0}],"open_count":1,"open_amount_cents":1250050,"forecast_cents":625025,"won_count":0,"won_amount_cents":0,"lost_count":1,"lost_amount_cents":333333,"win_rate_bp":0,"stale_count":1,"overdue_count":0}
```

### 5.15 `crm.log_activity`

Arguments : `org`, `contact_id`, `kind` (`call`, `email`, `meeting`, `note`), `subject` (texte
1–200), `deal_id` (identifiant, optionnel), `occurred_at` (instant, optionnel, défaut `at`).

Contrôles :

1. IA (forme ; `kind = "merge"` est refusé).
2. NOT_FOUND : contact inconnu.
3. FAILED_PRECONDITION : contact `merged`.
4. NOT_FOUND : `deal_id` fourni et opportunité inconnue.
5. CONFLICT : l'opportunité n'appartient pas à ce contact (`deal.contact_id ≠ contact_id`).
6. OUT_OF_RANGE : `occurred_at` postérieur à `at`.

Effets : crée l'activité (numéro de séquence suivant, `logged_at = at`) ; si
`last_activity_at` du contact est `null` ou antérieur à `occurred_at`, il devient `occurred_at`.
`updated_at` du contact n'est **pas** modifié.
Réponse : `{ ok: true, activity: <vue activity> }`.

```
→ {"op":"crm.log_activity","at":"2026-03-02T09:12:00Z","args":{"org":"acme","contact_id":"C2","kind":"call","subject":"Premier appel","deal_id":"D1","occurred_at":"2026-03-01T15:00:00Z"}}
← {"ok":true,"activity":{"activity_id":"ACT-000001","contact_id":"C2","deal_id":"D1","kind":"call","subject":"Premier appel","occurred_at":"2026-03-01T15:00:00Z","logged_at":"2026-03-02T09:12:00Z"}}
```

### 5.16 `crm.list_activities`

Arguments : `org`, `contact_id`, `kind` (`call`, `email`, `meeting`, `note`, `merge`,
optionnel), `deal_id` (identifiant, optionnel), `limit` (1–100, défaut 20), `cursor`
(identifiant, optionnel).

Contrôles :

1. IA (forme).
2. NOT_FOUND : contact inconnu (un contact `merged` est connu : sa liste est vide après fusion).
3. IA : `cursor` fourni et aucune activité de `org` ne porte cet `activity_id`.

Liste : activités de `org` dont `contact_id` est le contact, filtrées par `kind` et `deal_id`
s'ils sont fournis. Ordre total : `occurred_at` **décroissant**, puis numéro de séquence
**décroissant** (comparaison numérique, pas textuelle). Curseur : l'`activity_id` du dernier
élément de la page précédente ; pagination §2.6.

Réponse : `{ ok: true, items: [<vue activity>], next_cursor, total }`.

```
→ {"op":"crm.list_activities","at":"2026-04-10T09:01:00Z","args":{"org":"acme","contact_id":"C1","limit":1}}
← {"ok":true,"items":[{"activity_id":"ACT-000002","contact_id":"C1","deal_id":null,"kind":"merge","subject":"merged C2","occurred_at":"2026-03-02T09:13:00Z","logged_at":"2026-03-02T09:13:00Z"}],"next_cursor":"ACT-000002","total":2}
→ {"op":"crm.list_activities","at":"2026-04-10T09:01:00Z","args":{"org":"acme","contact_id":"C1","limit":1,"cursor":"ACT-000002"}}
← {"ok":true,"items":[{"activity_id":"ACT-000001","contact_id":"C1","deal_id":"D1","kind":"call","subject":"Premier appel","occurred_at":"2026-03-01T15:00:00Z","logged_at":"2026-03-02T09:12:00Z"}],"next_cursor":null,"total":2}
```

### 5.17 `crm.search_contacts`

Arguments (tous optionnels sauf `org`) :

| Champ | Type | Défaut | Filtre |
|---|---|---|---|
| `org` | identifiant | obligatoire | |
| `query` | texte 1–100 | aucun | voir modes ci-dessous |
| `company_id` | identifiant | aucun | `company_id` du contact égal (une société inconnue donne simplement une liste vide) |
| `tag` | chaîne | aucun | normalisée §4.4 (invalide → IA) ; le contact porte cette étiquette |
| `status` | `active`, `merged`, `any` | `active` | statut du contact (`any` : tous) |
| `has_email` | booléen | aucun | `email ≠ null` vaut `has_email` |
| `has_phone` | booléen | aucun | `phone ≠ null` vaut `has_phone` |
| `sort` | `name`, `created`, `last_activity` | `name` | |
| `limit` | entier 1–100 | 20 | |
| `cursor` | identifiant | aucun | |

**Modes de `query`** (sur `q = normText(query)`), le premier qui s'applique :

1. **courriel** — `q` contient `@` : le contact correspond si son `email` non `null` contient
   comme sous-chaîne `q` passé en minuscules ASCII ;
2. **téléphone** — `q` n'est fait que de chiffres, espaces, `+`, `.`, `(`, `)`, `-` et contient
   au moins 4 chiffres : le contact correspond si son `phone` non `null`, privé du `+`, contient
   comme sous-chaîne les chiffres de `q` ; aucune conversion du préfixe national n'est faite
   (`"06 12"` ne trouve pas `+33612…`, `"6 12 34"` le trouve) ;
3. **nom** — sinon : les jetons de `q` (§2.5) ; s'il n'y en a aucun → IA. Le contact correspond
   si **chaque** jeton de `q` est **préfixe** d'au moins un jeton de `fold(first_name)` ou de
   `fold(last_name)`.

Tous les filtres fournis se cumulent (ET).

**Tris** (ordre total, comparaisons par points de code) :

- `name` : `fold(last_name)` croissant, puis `fold(first_name)` croissant, puis `contact_id`
  croissant ;
- `created` : `created_at` décroissant, puis `contact_id` croissant ;
- `last_activity` : contacts avec `last_activity_at` non `null` d'abord, par `last_activity_at`
  décroissant ; puis ceux à `null` ; départage par `contact_id` croissant.

Curseur : le `contact_id` du dernier élément de la page précédente ; pagination §2.6.

Contrôles : 1. IA (forme ; `tag` invalide ; `query` sans jeton en mode nom ; `cursor` qui ne
désigne aucun contact de `org`, quel que soit son statut).

Réponse : `{ ok: true, items: [<vue contact>], next_cursor, total }`.

```
→ {"op":"crm.search_contacts","at":"2026-04-10T09:02:00Z","args":{"org":"acme","query":"dur he"}}
← items = C1 (durand / helene), C4 (durand / henri), C3 (helene / durand) ; "next_cursor":null, "total":3
→ {"op":"crm.search_contacts","at":"2026-04-10T09:02:00Z","args":{"org":"acme","query":"6 12 34","status":"any","sort":"last_activity","limit":1}}
← items = [C1] ; "next_cursor":"C1", "total":2
```

(Le second appel trouve C1 et C3, qui ont `+33612345678` ; C1 vient d'abord car il a une
activité, C3 n'en a aucune. Chaque élément de `items` est la vue complète du contact à cet instant : C1 telle que renvoyée par la fusion du §5.10, C3 et C4 telles qu'à leur création.)

## 6. Flux d'exemple complet

Le fichier d'essai `essais/crm/basic.json` rejoue dans l'ordre, sur une organisation vide,
toutes les requêtes citées ci-dessus (dont `C2`, `C3`, `C4` et `D1`) :

| # | at | op | résultat |
|---|---|---|---|
| 1 | 09:00 | create_company CO1 | ok, domaine `durand-ind.fr` |
| 2 | 09:01 | create_company CO2 même domaine | CONFLICT |
| 3 | 09:02 | create_contact C1 | ok, rattaché à CO1 |
| 4 | 09:03 | create_contact C2 (`helene`/`DURAND`, `helene.durand@durand-ind.fr`, BE) | ok, rattaché à CO1 |
| 5 | 09:04 | create_contact C3 (`Durand`/`Hélène`, `+33 6 12 34 56 78`) | ok, `company_id` null |
| 6 | 09:05 | create_contact C4 (`Henri`/`Durand`, `h.durand@gmail.com`) | ok |
| 7–8 | 09:06 | normalize | voir §5.6 |
| 9 | 09:07 | find_duplicates C1 | voir §5.8 |
| 10–11 | 09:08 | scan_duplicates | voir §5.9 |
| 12 | 09:10 | create_deal D1 (C2, « Licence annuelle », 1 250 050, `expected_close` 2026-04-30) | ok, `lead`, `weighted_cents` 125005 |
| 13 | 09:11 | create_deal D2 | voir §5.11 |
| 14 | 09:12 | log_activity sur C2 | `ACT-000001` |
| 15 | 09:13 | merge C2 → C1, `prefer: ["email"]` | voir §5.10 (le courriel de C2 est préféré) |
| 16 | 09:14 | get_contact C2 | voir §5.5 |
| 17–19 | 09:15–09:17 | move_deal | voir §5.12 |
| 20 | 04-10 09:00 | pipeline_summary | voir §5.14 (D1 non modifiée depuis le 2 mars : `stale_count` 1) |
| 21–22 | 04-10 09:01 | list_activities | voir §5.16 |
| 23–24 | 04-10 09:02 | search_contacts | voir §5.17 |
| 25 | 04-10 09:03 | update_contact C3 `phone: null` | FAILED_PRECONDITION |

## 7. Persistance et déterminisme

- L'état complet (sociétés, contacts, opportunités, activités, compteur de séquence de chaque
  organisation) survit au redémarrage du processus ; une relance sur le même `BENCH_DATA_DIR`
  doit donner exactement les mêmes réponses que sans relance.
- Aucune réponse ne dépend de l'ordre d'insertion interne d'une table : toute liste renvoyée a
  un tri total documenté.
- Les identifiants fournis par l'appelant peuvent être n'importe quelle chaîne du format
  identifiant, y compris des mots qui ont un sens dans le langage d'implémentation
  (`__proto__`, `constructor`, `toString`) : ils doivent être traités comme des clés ordinaires.

## 8. Récapitulatif des codes d'erreur

| Opération | Codes possibles |
|---|---|
| `crm.create_company` | INVALID_ARGUMENT, ALREADY_EXISTS, CONFLICT |
| `crm.update_company` | INVALID_ARGUMENT, NOT_FOUND, CONFLICT |
| `crm.create_contact` | INVALID_ARGUMENT, ALREADY_EXISTS, NOT_FOUND |
| `crm.update_contact` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION |
| `crm.get_contact` | INVALID_ARGUMENT, NOT_FOUND |
| `crm.normalize` | INVALID_ARGUMENT |
| `crm.find_duplicates` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION |
| `crm.scan_duplicates` | INVALID_ARGUMENT |
| `crm.merge_contacts` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION |
| `crm.create_deal` | INVALID_ARGUMENT, ALREADY_EXISTS, NOT_FOUND, FAILED_PRECONDITION, OUT_OF_RANGE |
| `crm.move_deal` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION, CONFLICT |
| `crm.get_deal` | INVALID_ARGUMENT, NOT_FOUND |
| `crm.pipeline_summary` | INVALID_ARGUMENT, NOT_FOUND |
| `crm.log_activity` | INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION, CONFLICT, OUT_OF_RANGE |
| `crm.list_activities` | INVALID_ARGUMENT, NOT_FOUND |
| `crm.search_contacts` | INVALID_ARGUMENT |
