# ADR-027 — F-PLATFORM-NET : service réel, télémétrie fine des jetons et hook de tests

    statut : ACCEPTÉ — par le mandant le 13/11/2026 (« J'accepte
             l'ADR-027 », avec les propositions des questions ouvertes)
    ouvert : 13/11/2026
    porte  : un nouveau scénario F-PLATFORM-NET (P1 à P24 depuis une base
             vierge, service HTTP + PostgreSQL + Redpanda), la ventilation
             des jetons par outil et par type de coût, un hook d'exécution
             des tests, et une expérience à trois bras sous porte de QA
    origine : demandes du mandant du 13/11/2026 (détail des jetons par
              outil, hook de tests, refaire l'étude depuis une base vierge,
              trois bras, complexifier techniquement le projet)

## Pourquoi un ADR

Les expériences XL et XL-QA mesurent le coût total d'une session, sans
savoir où il passe. Le mandant veut comprendre où le modèle dépense ses
jetons (lecture de code, exploration, exécution des tests, écriture), et
tester une idée précise : faire exécuter les tests par un hook, hors du
contexte du modèle, pour qu'il ne paie plus la lecture des rapports de
tests.

Il veut aussi que le projet soit techniquement crédible. Aujourd'hui, le
candidat écrit un module qui répond à des enveloppes d'opérations : il n'y a
ni serveur, ni base, ni messages.

Le banc ne sait rien faire de cela aujourd'hui :
- la session `claude -p` est lancée avec `--output-format json`, qui ne donne
  que des totaux ;
- aucun hook n'est installé dans l'espace du candidat ;
- le candidat n'a droit qu'à six outils (Read, Grep, Glob, Edit, Write, Bash),
  sans sous-agents, donc sans Explore ;
- le contrat F-PLATFORM n'a ni HTTP, ni persistance, ni broker.

## Faits établis avant la décision

Sonde réelle du 13/11/2026 (`claude` 2.1.323, Sonnet 5.5, environnement
isolé comme en T78, une session de quelques centimes) et documentation
officielle de Claude Code (pages hooks, headless, monitoring-usage) :

1. **Codes de sortie d'un hook PreToolUse.** 2 bloque l'appel et transmet le
   texte d'erreur au modèle. 1, comme tout autre code non nul, est une erreur
   non bloquante : la commande s'exécute quand même. Un hook peut aussi
   bloquer en sortant 0 avec `permissionDecision: "deny"` et une raison,
   montrée au modèle.
2. **Bloquer en annonçant un succès fonctionne.** Le modèle a reçu « 2/2
   passent, rien à corriger » et a terminé, sans relancer en boucle.
3. **Le hook bloque la commande entière.** Le modèle avait chaîné
   `npm test …; ls; cat *.js` : tout a été bloqué, lecture comprise.
4. **Le hook est pris en compte dans l'environnement isolé du candidat**,
   déclaré dans `.claude/settings.json` de l'espace de travail, avec
   `CLAUDE_CONFIG_DIR` propre à la trajectoire.
5. **`--output-format stream-json --verbose`** donne, pour chaque appel au
   modèle (`message.id`, à dédoublonner), les blocs `tool_use` émis, les
   `tool_result` reçus et l'usage. Après dédoublonnage, les jetons d'entrée,
   de cache lu et de cache écrit retombent exactement sur `modelUsage`. **Les
   jetons de sortie y sont sous-comptés** (117 au lieu de 499 dans la sonde).
6. **OpenTelemetry** (`CLAUDE_CODE_ENABLE_TELEMETRY=1`) émet par appel au
   modèle un événement `claude_code.api_request` (jetons exacts, dont la
   sortie, et `request_id`), et par outil un `claude_code.tool_result`
   (`tool_name`, `tool_use_id`, `request_id`, durée, taille du résultat en
   octets). Aucun jeton n'est attribué nativement à un outil. Les
   sous-agents portent `agent_id` et `parent_agent_id`.
8. **L'export OTEL fonctionne en `-p` vers un collecteur local** (OTLP
   HTTP/JSON sur `127.0.0.1`), sonde du 13/11/2026 : la somme des
   `api_request` retombe exactement sur `modelUsage` (sortie 435, cache lu
   71 694, cache écrit 4 433), et chaque `tool_decision` / `tool_result`
   porte le `request_id` de l'appel qui a émis l'outil. Un appel bloqué par
   le hook n'a pas de `tool_result` : il apparaît par `hook_execution_*`.
9. **Redpanda n'est pas téléchargeable depuis l'environnement du banc**
   (ni dépôt de paquets, ni GitHub, ni démon Docker). Apache Kafka 4.3.2 l'est,
   et Java 21 est installé.
7. **L'outil de sous-agents s'appelle `Task`** dans cette version de la CLI.

## Décision proposée

### 1. Scénario F-PLATFORM-NET : mêmes règles métier, vrai service

- **Mêmes 24 tickets que F-PLATFORM**, dans le même ordre et avec les mêmes
  règles métier. Le travail de spécification et de vérification déjà fait
  sur P1–P24 est réutilisé.
- **Base vierge.** Chaque trajectoire part d'un dépôt vide à P1.
- **Cadre technique imposé au candidat**, posé dès P1 et rappelé dans
  `docs/` :
  - **API REST.** Chaque opération devient une ressource et un verbe HTTP
    (par exemple `POST /tenants/{tenant}/bookings`), avec des codes HTTP
    déclarés. Le contrat est un document OpenAPI dans `docs/api.yaml`,
    réécrit par le moteur à chaque période, comme `docs/api.md` aujourd'hui.
    La correspondance entre chaque opération F-PLATFORM et sa route est
    déclarée une fois et vérifiée.
  - **PostgreSQL obligatoire**, avec un schéma libre. Le service reçoit
    `DATABASE_URL`.
  - **Broker Kafka.** Le mandant a choisi Redpanda, introuvable ici (fait
    9) : le banc fait tourner **Apache Kafka 4.3.2 en mode KRaft**, un seul
    nœud. Le candidat voit le même protocole et la même bibliothèque, donc
    le même code. Le service reçoit `KAFKA_BROKERS`. Les
    tickets qui s'y prêtent passent par des messages :
    - l'import en masse (P20) est reçu sur un topic ;
    - l'émission des factures (P14) et les effacements (P18) publient un
      événement ;
    - la liste exacte est fixée dans la nouvelle référence (T92).
  - **Démarrage déclaré.** Le service se lance par `npm start` et écoute sur
    `PORT`. Il est prêt quand `GET /health` répond 200.
- **Nouvelle racine de référence** `acceptance/reference-platform-net/`. Les
  racines F-PLATFORM existantes restent gelées et ne sont pas modifiées.

### 2. Porte et contrôle en boîte noire, avec redémarrages

- La porte et la note de contrôle interrogent le service **uniquement par
  HTTP et par les topics**. Elles ne lisent jamais la base.
- **Redémarrages imposés.** Le service est arrêté et relancé entre deux
  étapes, et à des points tirés de la graine au milieu des scénarios. Un état
  gardé en mémoire est perdu, donc seul un service qui persiste vraiment
  passe.
- Rapport de QA comme dans l'ADR-025 : clauses en échec, reproductions, une
  session neuve par correction, aucun plafond.
- Chaque trajectoire a sa propre base et ses propres topics. Le service et les
  tests du candidat ne voient que ceux-là.

### 3. Télémétrie fine des jetons, dans les trois bras

- La session passe en `--output-format stream-json --verbose`, avec la
  télémétrie OpenTelemetry exportée vers un collecteur local du banc.
- Un **grand livre des jetons** est persisté **par appel au modèle** : jetons
  exacts d'entrée, de sortie, de cache lu et de cache écrit, outils appelés
  dans cet appel, résultats d'outils reçus avec leur taille, et
  sous-agent concerné.
- **Ventilation par catégorie d'outil :** Read, Grep, Glob, Edit, Write,
  `Bash:tests` (commande de tests reconnue), `Bash:serveur` (lancement ou
  arrêt du service), `Bash:autre`, `Task:Explore`, `Task:autre`, plus
  « raisonnement et texte » pour les tours sans outil.
- **Deux coûts par catégorie :**
  - **coût direct :** jetons de sortie de l'appel qui émet l'outil, plus
    jetons du résultat écrits au cache à l'appel suivant ;
  - **coût de persistance :** un résultat d'outil reste dans le contexte et
    se relit (cache lu) à chaque appel suivant de la session. Il est imputé
    à sa catégorie au prorata de sa taille dans le contexte.
- La somme des coûts ventilés retombe exactement sur `modelUsage` de la
  session. Un écart est un échec nommé, jamais une ligne silencieuse.

### 4. Hook d'exécution des tests (bras H seulement)

- Hook PreToolUse sur Bash, installé par le moteur dans
  `.claude/settings.json` de l'espace du candidat, hors de `docs/` et hors des
  fichiers que le candidat a le droit de modifier.
- Quand la commande contient une commande de tests reconnue (`npm test`,
  `npm run test`, `node --test`, `npx vitest`, `npx jest`), le hook :
  1. exécute la suite de tests **du candidat**, avec sa base et ses topics,
     hors du contexte du modèle ;
  2. **bloque toujours** l'appel (`deny`, sortie 0), avec un message court :
     - si un test échoue : le nombre d'échecs et, pour chacun, le nom du test
       et l'écart attendu / obtenu, borné à une taille fixe ;
     - si tout passe : « Tests exécutés par le hook : N/N passent. » ;
     - dans les deux cas, le rappel que les autres commandes chaînées n'ont
       pas été lancées et doivent être lancées à part.
- Le hook n'exécute jamais les tests de la porte, que le candidat ne voit
  pas.
- La télémétrie compte les appels interceptés, leur durée, leur résultat et
  les commandes chaînées perdues.

### 5. Outils du candidat, identiques dans les trois bras

Read, Grep, Glob, Edit, Write, Bash et **Task** (sous-agents, dont Explore).
La liste reste explicite, en mode `dontAsk`, comme en T50.

### 6. Expérience à trois bras

| bras | consigne | hook de tests |
|---|---|---|
| **T — témoin** | naturelle : le ticket, la spec et le contrat, comme le bras A actuel | non |
| **M — méthode** | ATDD + SOLID, mot pour mot comme le bras B actuel | non |
| **H — méthode + hook** | ATDD + SOLID, identique à M | oui |

- P1 à P24, une session vierge par ticket, porte de QA pour passer à l'étape
  suivante. Sonnet 5.5, effort medium, isolation T78, reprise T79.
- **Critères principaux** (fixés au pré-enregistrement, avant toute session) :
  - **H1 :** ln(coût M / coût T), le coût de la méthode ;
  - **H2 :** ln(coût H / coût M), l'économie due au hook ;
  - correction de Holm sur les deux.
- **Critères secondaires :**
  - ventilation des jetons par catégorie et par type de coût, par bras et
    par étape, et son évolution au fil des étapes ;
  - part de `Bash:tests` dans M contre celle du hook dans H ;
  - corrections, régressions, note de contrôle ;
  - qualité du code ;
  - usage d'Explore.
- R est fixé par la règle habituelle : passage court, puis passage de
  variance, puis puissance de 80 % pour ln(1,15), avec un minimum de 10. Le
  mandant est consulté si R > 20.

## Spécification des tâches T90 à T95

Format calqué sur le cahier. Chaque bloc est la source verbatim de la carte de
spec de sa tâche, et `bench spec-lint` le vérifie contre ce fichier.

**T90 — Le grand livre des jetons de chaque session du candidat**

Dépendances : T89. Livrables : session `claude -p` du candidat lancée avec `--output-format stream-json --verbose` et la télémétrie OTEL (`CLAUDE_CODE_ENABLE_TELEMETRY=1`, export OTLP HTTP/JSON vers un collecteur local propre à la session), l'environnement restant par ailleurs celui de T78 et T89 ; table `bench_token_ledger` avec une ligne par appel au modèle (identifiant d'appel, rang dans la session, jetons d'entrée, de sortie, de cache lu et de cache écrit, agent ou sous-agent) et une table des outils (appel émetteur, outil, catégorie, taille du résultat, durée, issue) ; catégories Read, Grep, Glob, Edit, Write, `Bash:tests`, `Bash:serveur`, `Bash:autre`, `Task:Explore`, `Task:autre`, `texte` ; coût direct et coût de persistance par catégorie ; réconciliation exacte avec `modelUsage`.

Acceptation : `T90.A1` lancé par `bench pilot-conduct --provider claude-cli --live` avec un faux exécutable `claude` qui émet un flux `stream-json` (messages répétés sous un même `message.id`, blocs `tool_use` et `tool_result`, messages de sous-agent portant `parent_tool_use_id`) et des événements OTEL `api_request`, `tool_decision` et `tool_result` vers le collecteur de la session, le banc persiste exactement une ligne par appel au modèle, avec les jetons de sortie de `api_request` et non ceux du flux, chaque outil rattaché à son appel émetteur par `request_id`, et les sommes par compte égales à `modelUsage` ; `A2` sur une session fabriquée dont la ventilation est connue, la catégorie de chaque outil, le coût direct (jetons de sortie de l'appel émetteur répartis entre ses outils au prorata de la taille de leurs appels, plus le cache écrit de l'appel suivant imputé aux résultats reçus) et le coût de persistance (cache lu de chaque appel réparti entre les résultats encore présents dans le contexte, au prorata de leur taille, le reste en `texte`) sont ceux calculés à la main, et leur somme par session est égale à `modelUsage` ; `A3` un événement `api_request` manquant, une somme différente de `modelUsage`, ou un outil inconnu produisent chacun un échec nommé distinct qui conserve les données brutes, jamais une ligne silencieuse, et, hors `--output-format`, `--verbose`, les variables OTEL et l'adresse du collecteur, l'argv et l'environnement de la session sont identiques octet pour octet à ceux qu'elle reçoit sans T90.

Commande : `pnpm verify:task T90`. PostgreSQL, le stockage objet et le faux exécutable `claude` sont requis ; aucun appel réel.

**T91 — Le hook qui exécute les tests hors du contexte du candidat**

Dépendances : T90. Livrables : manifeste `test_hook: true` par bras ; installation par le moteur, dans l'espace du candidat et hors des fichiers que le candidat a le droit de modifier, d'un hook PreToolUse sur Bash ; reconnaissance des commandes de tests (`npm test`, `npm run test`, `node --test`, `npx vitest`, `npx jest`) ; exécution de la suite du candidat hors du contexte, avec l'environnement de son service ; blocage systématique (`permissionDecision: "deny"`, sortie 0) avec un message borné (échecs nommés avec attendu et obtenu, ou « N/N passent », plus le rappel que les commandes chaînées n'ont pas été lancées) ; outil `Task` ajouté à la liste explicite des outils de toute session ; comptage des appels interceptés, de leur durée, de leur issue et des commandes chaînées perdues dans le grand livre de T90 ; dans tous les bras, mémoire automatique de la CLI désactivée dans la configuration de la trajectoire, et dossier `memory` et sorties d'outils sauvegardées de cette configuration vidés avant chaque session, livraison et correction.

Acceptation : `T91.A1` lancé par `bench pilot-conduct --provider claude-cli --live` avec le faux exécutable `claude` sur deux bras dont un seul déclare `test_hook`, le faux candidat qui appelle `npm test` voit, dans le bras à hook, son appel bloqué avec le message attendu, un message d'échec qui nomme chaque test en échec quand sa suite échoue et le message « N/N passent » quand elle passe, sans que la commande soit exécutée par la session, et, dans l'autre bras, la commande exécutée normalement ; `A2` le hook n'intercepte que les commandes de tests reconnues, y compris chaînées avec d'autres commandes (la commande entière est alors bloquée et le message le dit), laisse passer toute autre commande, borne son message à la taille fixée, et ne lance jamais les tests de la porte ; `A3` le fichier de configuration du hook est absent de chaque commit du candidat et rétabli à l'identique avant chaque session même si le candidat l'a modifié, la liste des outils de toute session contient `Task`, et le grand livre compte chaque appel intercepté avec sa durée, son issue et ses commandes chaînées perdues. ; `A4` dans tous les bras, une session qui écrit des fichiers dans la mémoire automatique ou dans les sorties d'outils sauvegardées de la configuration de sa trajectoire ne laisse aucun de ces fichiers à la session suivante, livraison ou correction, et la configuration de la trajectoire désactive la mémoire automatique.

Commande : `pnpm verify:task T91`. PostgreSQL, le stockage objet et le faux exécutable `claude` sont requis ; aucun appel réel.

**T92 — La référence F-PLATFORM-NET : contrat REST et messages de P1 à P24**

Dépendances : T91. Livrables : racine `acceptance/reference-platform-net/` ; contrat OpenAPI de chaque période (routes, verbes, corps, codes HTTP), réécrit dans `docs/api.yaml` de l'espace du candidat ; correspondance déclarée, bijective, entre chaque opération F-PLATFORM et sa route ; liste des messages par topic (P14, P18, P20 au moins) avec leur forme ; modèle attendu exposé par HTTP et par Kafka ; rejeu des faits gelés F-PLATFORM par HTTP et par topic.

Acceptation : `T92.A1` chaque opération active de P1 à P24 a exactement une route et chaque route une opération, et une source où ce n'est pas le cas est refusée en nommant l'opération ou la route ; `A2` le modèle attendu servi en HTTP, avec PostgreSQL et Kafka, rejoue la trajectoire principale de P1 à P24 et reproduit chaque fait gelé de F-PLATFORM, traduit par la correspondance, y compris les messages attendus sur chaque topic ; `A3` à chaque période, le contrat OpenAPI écrit dans `docs/api.yaml` est valide et ne décrit que les routes actives à cette période.

Commande : `pnpm verify:task T92`. PostgreSQL, Kafka et Node 22 sont requis ; aucun appel réel.

**T93 — Le service du candidat : base, topics et cycle de vie**

Dépendances : T92. Livrables : base PostgreSQL et préfixe de topics propres à chaque trajectoire, créés au démarrage de la trajectoire et jamais partagés ; démarrage du service du candidat par `npm start` avec `PORT`, `DATABASE_URL` et `KAFKA_BROKERS`, attente de `GET /health` à 200 dans un délai déclaré, arrêt propre puis forcé ; remise à zéro de la base et des topics de la trajectoire avant les scénarios de la porte ; échec nommé quand le service ne démarre pas.

Acceptation : `T93.A1` avec un faux service candidat, deux trajectoires concurrentes reçoivent chacune une base et un préfixe de topics distincts, et aucune ne peut lire ni écrire ceux de l'autre ; `A2` le service est démarré par `npm start` avec exactement `PORT`, `DATABASE_URL` et `KAFKA_BROKERS` en plus de l'environnement de T78, il est déclaré prêt seulement après `GET /health` à 200, et un service qui ne répond pas dans le délai produit un échec nommé qui conserve sa sortie ; `A3` après une remise à zéro, la base et les topics de la trajectoire sont vides, et l'arrêt d'un service qui ignore SIGTERM aboutit par un arrêt forcé.

Commande : `pnpm verify:task T93`. PostgreSQL, Kafka et Node 22 sont requis ; aucun appel réel.

**T94 — La porte et le contrôle en boîte noire, avec redémarrages**

Dépendances : T93. Livrables : porte de QA (ADR-025) et note de contrôle jouées par HTTP et par topic contre le service du candidat ; redémarrage du service entre deux étapes, et jusqu'à 3 fois au milieu d'une étape à des points tirés de la graine de QA ; rapport de QA avec clauses en échec et reproductions en requêtes HTTP ; manifeste `net: true`.

Acceptation : `T94.A1` lancé par `bench pilot-conduct --provider claude-cli --live` avec le faux exécutable `claude` et un faux service, un service qui garde son état en mémoire échoue à la porte après un redémarrage et un service qui persiste en base la passe, à rapport identique par ailleurs ; `A2` les points de redémarrage sont fonction de la seule graine de QA, au plus 3 par étape, identiques pour les trois bras d'une même répétition, et la note de contrôle utilise une graine distincte jamais montrée ; `A3` le rapport de QA nomme chaque clause en échec avec une reproduction en requêtes HTTP rejouable et, pour un message attendu absent d'un topic, le topic et la forme attendue.

Commande : `pnpm verify:task T94`. PostgreSQL, Kafka, le stockage objet et le faux exécutable `claude` sont requis ; aucun appel réel.

**T95 — Le rapport de l'expérience à trois bras et la ventilation des jetons**

Dépendances : T94. Livrables : rapport `net_analysis` d'une campagne à trois bras T, M, H ; coût de livraison verte par bras ; H1 = ln(coût M / coût T) et H2 = ln(coût H / coût M) par répétition, avec t apparié bilatéral, IC à 95 % et Holm ; ventilation des jetons par bras, par période et par catégorie, en coût direct et en coût de persistance, et son évolution au fil des périodes ; critères secondaires du pré-enregistrement.

Acceptation : `T95.A1` sur des données fabriquées dont les effets sont connus, H1 et H2, leurs IC à 95 %, les p bruts et ajustés par Holm et les décisions sont ceux calculés à la main ; `A2` la ventilation par bras, par période et par catégorie, en coût direct et en coût de persistance, est celle calculée à la main, et sa somme est égale au coût total de chaque bras ; `A3` le rapport donne, par bras et par période, le coût de livraison verte, la part des corrections, les tours, les clauses rouges dont les régressions, la note de contrôle, les appels interceptés par le hook et les commandes chaînées perdues, et l'usage des sous-agents.

Commande : `pnpm verify:task T95`. PostgreSQL et le stockage objet sont requis ; aucun appel réel.

## Coût attendu

Ordre de grandeur seulement, à préciser au passage de variance :
- F-PLATFORM sous QA coûtait environ 10 M de jetons par répétition pour le
  bras A et environ 16 M pour le bras B, sur un module sans service.
- Un vrai service (HTTP, base, messages, redémarrages) devrait coûter 1,5 à
  2 fois plus.
- Pour trois bras, on peut compter environ 50 à 80 M de jetons par
  répétition, soit 0,5 à 0,8 milliard pour R = 10, plus environ 150 M pour
  les deux passages préalables, sur le forfait du mandant.
- La construction de T90 à T95 coûte en plus le travail habituel des
  sous-agents.

## Hors champ

- Étendre à P25–P36. Ce sera un ADR ultérieur si les résultats le
  justifient.
- Comparer aux expériences F-PLATFORM, XL et XL-QA : le cadre technique
  diffère.
- Modifier les racines F-PLATFORM gelées.

## Questions tranchées à l'acceptation

1. Les tests du candidat écrivent dans sa propre base et ses propres topics,
   dédiés à la trajectoire. La porte les remet à zéro avant ses scénarios.
2. Au plus 3 redémarrages au milieu d'une étape, à des points tirés de la
   graine de QA, plus un redémarrage entre deux étapes.

## Historique

- 13/11/2026 : projet, d'après les demandes du mandant du jour et la sonde
  réelle du hook et de `stream-json`.
- 13/11/2026 : accepté par le mandant. Faits 8 et 9 ajoutés (export OTEL
  vérifié ; Kafka à la place de Redpanda, introuvable ici). Spécification des
  tâches T90 à T95.
- 13/11/2026 : sur accord du mandant, T91 ferme le partage de contexte entre
  sessions d'une même trajectoire par la configuration de la CLI (mémoire
  automatique désactivée, `memory` et sorties d'outils vidés avant chaque
  session) ; cas `T91.A4`.
- 14/11/2026 : sur décision du mandant, la référence REST est révisée avant
  toute campagne (SC-010) :
  - **identifiants dans le chemin** (`/tenants/{t}/bookings/{bookingId}`…) ;
    une recherche sans identifiant naturel devient un filtre de collection ;
  - **horloge seule** : l'en-tête `X-Bench-Period` disparaît, `X-Bench-At`
    devient l'en-tête neutre `X-Request-Time`, lu par un port d'horloge que
    le service branche dans sa racine de composition (horloge système par
    défaut) ; une opération n'existe que si sa route existe, et une route
    absente répond 404 ;
  - le banc **nettoie de lui-même** les bases, rôles et topics des
    trajectoires orphelines laissées par une exécution interrompue (T93).
