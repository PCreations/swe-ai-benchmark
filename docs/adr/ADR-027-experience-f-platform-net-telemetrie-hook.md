# ADR-027 — F-PLATFORM-NET : service réel, télémétrie fine des jetons et hook de tests

    statut : PROPOSÉ — en attente d'acceptation explicite du mandant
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
   sous-agents portent `agent_id` et `parent_agent_id`. L'export vers un
   collecteur local reste à vérifier en mode `-p` (voir T90).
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
  - **Redpanda, protocole Kafka.** Le service reçoit `KAFKA_BROKERS`. Les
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

## Spécification des tâches

| tâche | objet | services requis |
|---|---|---|
| T90 | Grand livre des jetons : `stream-json` + collecteur OTEL local, jointure par `request_id`, coût direct et de persistance par catégorie, somme exacte égale à `modelUsage`, échec nommé sinon. Vérifie d'abord que l'export OTEL fonctionne en `-p`. | PostgreSQL |
| T91 | Hook de tests : installation dans l'espace, reconnaissance des commandes, blocage systématique, messages bornés, comptage des commandes chaînées perdues ; outil `Task` ajouté à la liste des outils. | aucun |
| T92 | Référence F-PLATFORM-NET : contrat OpenAPI de P1–P24, correspondance opération ↔ route, liste des messages par topic, faits rejoués par HTTP et par topic sur la trajectoire principale. | Redpanda, PostgreSQL |
| T93 | Infrastructure : Redpanda dans l'amorçage, `svc up` et `doctor` (capacité `broker`), base et topics par trajectoire, cycle de vie du service (`npm start`, `PORT`, `/health`, arrêt et relance). | Redpanda, PostgreSQL |
| T94 | Porte et contrôle en boîte noire : scénarios par HTTP et topics, redémarrages tirés de la graine, rapport de QA. | Redpanda, PostgreSQL |
| T95 | Rapport à trois bras : H1, H2, Holm, et ventilation des jetons. | PostgreSQL |

Chaque tâche suit le circuit habituel : tests et mutants, rouge observé,
implémentation, attestation en clean-room. Un service requis absent donne
BLOCKED, jamais un faux PASS.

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

## Questions ouvertes

1. Les tests du candidat ont besoin de sa base et de ses topics. Le hook les
   lance avec les mêmes variables d'environnement que le service : est-ce
   acceptable que les tests du candidat écrivent dans sa propre base ?
   Proposé : oui, base dédiée par trajectoire, remise à zéro par la porte
   avant ses scénarios.
2. Bornes des redémarrages au milieu des scénarios. Proposé : au plus 3 par
   étape, à des points tirés de la graine de QA.

## Historique

- 13/11/2026 : projet, d'après les demandes du mandant du jour et la sonde
  réelle du hook et de `stream-json`.
