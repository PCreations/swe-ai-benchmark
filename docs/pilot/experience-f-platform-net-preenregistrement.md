# Expérience F-PLATFORM-NET — pré-enregistrement

    statut : critères FIGÉS le 15/11/2026, avant la première session de
             l'expérience et de ses passages préalables (ADR-027 accepté par
             le mandant le 13/11/2026 : « J'accepte l'ADR-027 » ; révision
             SC-010 décidée par le mandant le 14/11/2026 ; lancement demandé
             le 15/11/2026 : « oui »)
    code : 20f3e6f0 au gel (96/96 tâches prouvées à HEAD, T90 à T95
           comprises) ; l'expérience tourne au code de e57f33c3 (SC-011,
           keep-alive OTLP, SC-012, SC-013 : voir l'historique), prouvé à
           HEAD avant la première session
    R : 10 (règle de « Taille », passage de variance du 18/11/2026)

## Pourquoi cette expérience

Les expériences précédentes portaient sur un module sans service : pas de
HTTP, pas de base, pas de broker. Elles ont montré qu'imposer ATDD + SOLID
coûte plus de jetons qu'une consigne naturelle. Elles ne disaient pas **où**
partent ces jetons, ni si l'exécution des tests, qui remplit le contexte de
sorties longues, en est la cause.

Cette expérience répond à deux questions, sur un projet plus crédible : un
vrai service REST, avec PostgreSQL et Kafka, redémarré pendant les contrôles.

## Questions

- **Q1 (coût de la méthode).** Sur un vrai service, à livraison verte
  imposée, combien coûte la consigne ATDD + SOLID par rapport à une consigne
  naturelle ?
- **Q2 (économie du hook).** Si les tests du candidat sont exécutés hors de
  son contexte, et qu'il n'en reçoit qu'un résumé court, la méthode coûte-t-elle
  moins cher ?

## Dispositif

- **Scénario F-PLATFORM-NET** (ADR-027, décision 1 ; SC-010) : les 24 tickets
  de F-PLATFORM, dans le même ordre et avec les mêmes règles métier, de P1 à
  P24, depuis un **dépôt vide**.
  - Service REST décrit par `docs/api.yaml`, réécrit à chaque période
    (identifiants dans le chemin ; une route absente répond 404).
  - PostgreSQL obligatoire, schéma libre ; Kafka 4.3.2 en mode KRaft ; les
    imports P20 et P24 arrivent par topic, les factures (P14) et les
    effacements (P18) publient un événement.
  - Démarrage par `npm start` avec `PORT`, `DATABASE_URL` et `KAFKA_BROKERS` ;
    prêt quand `GET /health` répond 200.
  - Horloge : port d'horloge de la racine de composition, piloté par
    l'en-tête `X-Request-Time` ; aucune période n'est transmise au service.
- **Porte de QA** (ADR-025, T94), jouée **uniquement par HTTP et par les
  topics**, jamais en lisant la base :
  - rapport avec les clauses en échec et des reproductions HTTP rejouables ;
  - session de correction neuve, **sans plafond** ;
  - service redémarré de 1 à 3 fois par contrôle, à des points tirés de la
    seule graine de QA, et entre deux étapes ;
  - note de contrôle sur une graine distincte, jamais montrée.
- **Base, rôle PostgreSQL et topics propres à chaque trajectoire** (T93).
- **Outils identiques dans les trois bras** : Read, Grep, Glob, Edit, Write,
  Bash et Task (sous-agents, dont Explore), en mode `dontAsk`.
- **Isolation** : environnement de session T78, dossier temporaire propre
  (T89), mémoire automatique de la CLI désactivée et vidée avant chaque
  session (T91.A4).
- Sonnet 5.5, effort medium, `claude -p` sans historique, une session neuve
  par livraison et par correction.

### Trois bras

| bras | consigne | hook de tests |
|---|---|---|
| **T — témoin** | naturelle : le ticket, la spec et le contrat | non |
| **M — méthode** | « Méthode : développe en ATDD — écris d'abord les tests d'acceptation, à partir des critères du ticket, puis le code qui les fait passer — et respecte les principes SOLID. » | non |
| **H — méthode + hook** | identique à M, mot pour mot | oui |

Hook du bras H (T91) : toute commande Bash qui contient une commande de tests
reconnue (`npm test`, `npm run test`, `node --test`, `npx vitest`, `npx jest`)
est **bloquée** ; le banc exécute la suite du candidat hors du contexte, avec
la base et les topics de la trajectoire, et renvoie un message d'au plus
1 500 octets : « N/N passent », ou les tests en échec avec l'attendu et
l'obtenu, plus le rappel des commandes chaînées non lancées.

Les trois bras d'une même répétition partagent la graine de QA, les points de
redémarrage et la graine de contrôle.

## Mesure

**Coût d'une période** : coût de livraison verte, soit le total des jetons
(entrée, sortie, cache lu, cache écrit) de la livraison et de toutes ses
corrections. **Coût d'une trajectoire** : somme sur les périodes conduites,
P1 à P24.

Chaque session est enregistrée en `stream-json` avec la télémétrie OTEL
(T90). Le grand livre ventile chaque jeton dans l'une des onze catégories
Read, Grep, Glob, Edit, Write, `Bash:tests`, `Bash:serveur`, `Bash:autre`,
`Task:Explore`, `Task:autre`, `texte`, en **coût direct** et en **coût de
persistance** (relecture du résultat dans le contexte aux appels suivants).
La somme retombe exactement sur `modelUsage` ; un écart est un échec nommé.

Rapport : `bench net-analysis` (T95).

## Critères principaux

**H1 — coût de la méthode.** E₁ = ln(coût M / coût T), apparié par
répétition. Test : t apparié bilatéral (t à un échantillon sur les E₁),
H0 : E₁ = 0.

**H2 — économie du hook.** E₂ = ln(coût H / coût M), apparié par répétition.
Test : t apparié bilatéral, H0 : E₂ = 0.

Correction de Holm sur les deux tests (α global = 0,05). On donne l'IC à
95 % de chaque effet.

Lecture fixée d'avance :
- **H1 rejetée, E₁ > 0** : la méthode coûte plus cher que la consigne
  naturelle sur un vrai service ; **E₁ < 0** : elle coûte moins cher.
- **H2 rejetée, E₂ < 0** : le hook fait économiser des jetons à la méthode ;
  **E₂ > 0** : il en fait dépenser plus.
- **Non rejetée** : pas d'effet détectable à la taille fixée, ce qui ne
  prouve pas l'absence d'effet.

## Critères secondaires (descriptifs)

Par bras et par période :
- ventilation des jetons par catégorie, en coût direct et en coût de
  persistance, et son évolution au fil des périodes ;
- part de `Bash:tests` dans M contre la part de `Bash:tests` (appels
  interceptés) dans H ;
- appels interceptés par le hook, leur durée, leur issue, et les commandes
  chaînées perdues ;
- coût de la seule livraison, nombre de tours, part du coût passée en
  corrections ;
- clauses rouges à la livraison, dont les régressions ;
- note de contrôle (graine non montrée) et écart avec la porte ;
- usage des sous-agents (`Task:Explore`, `Task:autre`) ;
- qualité du code à P24 ;
- coût au tarif annoncé par `claude -p` ;
- périodes ayant demandé le plus de tours, et ce qui bloquait.

## Taille

Avant l'expérience, deux passages qui n'entrent pas dans l'analyse :
1. un **passage court** (1 répétition par bras) ;
2. un **passage de variance** (3 répétitions par bras).

R est ensuite fixé par la règle suivante, appliquée avant la première session
de l'expérience :
- R est la plus petite valeur qui donne 80 % de puissance pour détecter un
  écart de ln(1,15) sur E₁ et sur E₂, au seuil 0,05 (et, pour information, au
  seuil 0,025), avec les écarts-types observés au passage de variance ;
- **avec au minimum R = 10** ;
- si la règle demande plus de 20 répétitions, le mandant est consulté.

**Résultat (18/11/2026, passage de variance terminé, `bench net-analysis`
sur `f-platform-net-var`) : R = 10.**

| | valeurs (rep. 1, 2, 3) | moyenne | écart-type |
|---|---|---|---|
| E₁ = ln(M/T) | 0,485 ; 0,230 ; 0,295 | 0,337 | 0,133 |
| E₂ = ln(H/M) | 0,268 ; 0,276 ; 0,323 | 0,289 | 0,030 |

- Avec ces écarts-types, 80 % de puissance pour ln(1,15) (t apparié
  bilatéral) demande 10 répétitions pour E₁ et 3 pour E₂ au seuil 0,05 ;
  12 et 3 au seuil 0,025 (pour information). E₁ décide.
- La puissance est estimée par simulation (40 000 tirages par point, valeur
  critique simulée sous H0), faute de `scipy` sur la machine.
- La règle donne 10, qui est aussi le minimum : le mandant n'a pas à être
  consulté.
- Coûts observés (M de jetons) : T 12,5 / 18,6 / 17,3 ; M 20,2 / 23,3 /
  23,2 ; H 26,5 / 30,8 / 32,1, soit environ 68 M par répétition des trois
  bras.

Ordre de grandeur (ADR-027) : 50 à 80 M de jetons par répétition pour les
trois bras, soit 0,5 à 0,8 milliard pour R = 10, plus environ 150 M pour les
deux passages, sur le forfait du mandant.

## Conduite

- `bench pilot-conduct --provider claude-cli --live --mode live`, manifeste
  `net: true` et `qa_gate: true`, depuis une copie de travail figée au commit
  ci-dessus. L'isolation (T78), la reprise (T79) et la calibration (T77)
  restent en vigueur.
- Un tour interrompu par un redémarrage du conteneur est rejoué, et seul le
  tour persisté est compté. Le nombre de reprises est rapporté.
- Au-delà de 10 corrections pour une période, l'orchestrateur prévient le
  mandant, sans arrêter la trajectoire.
- Aucune répétition n'est écartée après coup. Toute déviation est rapportée.

## Limites connues d'avance

- **Branches jamais exercées en réel avant le passage court** : imports par
  topic (P20, P24), délai de 2 s avant de déclarer un message absent, service
  qui ne démarre pas (porte rouge `service:demarrage`).
- **Kafka sans contrôle d'accès** : les trajectoires sont séparées par
  préfixe de topics, pas par ACL. PostgreSQL, lui, refuse réellement l'accès
  croisé.
- **Hook** : le message lit le rapport TAP de `node --test` (format par
  défaut sous Node 22) ; un autre lanceur au format inconnu reçoit un message
  de repli. Le rappel des commandes chaînées n'apparaît que si la commande
  est chaînée.
- **Coût de la porte** : chaque scénario part d'une base vide, avec un
  démarrage du service ; la porte est nettement plus lente qu'en F-PLATFORM.
- **Pas de comparaison** aux expériences F-PLATFORM, XL et XL-QA : le cadre
  technique diffère (ADR-027, hors champ).

## Historique

- 15/11/2026 : critères figés avant toute session, sur demande de lancement
  du mandant.
- 15/11/2026, passage court (hors analyse) : `--allowedTools` pre-autorisait
  les sept outils sans restreindre ceux que la CLI expose (environ 27, dont
  Monitor et WebFetch). P1 a P19 du bras T ont tourne ainsi ; aucun outil hors
  liste n'y a ete execute (Bash et Read seuls, plus deux `bash` rejetes par la
  CLI). La session P20 a appele `Monitor` (rejete a la validation, non
  execute) et le grand livre l'a refusee. Correction SC-011 (commit 27048af9) :
  `--tools` porte la meme liste, et une session dont l'init expose un outil
  hors liste echoue (`outils_exposes`). Le passage court reprend a P20 ; le
  passage de variance et l'experience tournent avec la correction.
- 15/11/2026, passage court (hors analyse) : le conteneur a redémarré pendant
  le passage. Ensuite :
  - les services ont été retrouvés joignables ;
  - les sondes ont été refaites (`bench doctor`) ;
  - les dossiers temporaires orphelins ont été recherchés (`bench svc gc`, rien
    supprimé) ;
  - le passage a repris par `pilot-conduct`.

  Comme prévu par la reprise (T79), un tour interrompu est rejoué et seul le
  tour persisté compte.
- 16/11/2026, passage court (hors analyse) : à 02:04, un lot OTEL n'est
  jamais arrivé au collecteur (session `6cce00a0`, bras H, P7–P8). Le grand
  livre a refusé la session (`api_request_manquant`) et la période a échoué.
  - Cause la plus probable, non prouvée sur la vraie CLI : le collecteur
    fermait les connexions inactives après 5 s (valeur par défaut de Node),
    soit à peu près l'intervalle d'export de la CLI.
  - Correction (tests 9ed31dce, implémentation c70c1d3a) :
    - keep-alive de 10 min ;
    - T90.A3 exige que deux lots séparés de 6 s passent par la même
      connexion ;
    - mutant M18.
  - La relecture des sessions déjà réconciliées n'a trouvé aucune autre
    perte. Le passage court a repris.
- 16/11/2026, passage court (hors analyse, terminé à 07:37) : le hook du bras
  H découpait le corps des heredocs en « commandes chaînées » (SC-012). Il y a
  2264 maillons perdus sur 90 appels interceptés, jusqu'à 326 pour une
  commande. Le message rendu au candidat citait des fragments de code comme
  commandes à relancer.
  - Correction SC-012 : un heredoc, corps compris, est un seul maillon, avec
    les cas T91 b4 et b5 et le mutant M17.
  - Le bras H du passage court reste un pilote, non comptable pour H2.
  - Le passage de variance et l'expérience tournent avec la correction.
- 16–18/11/2026, passage de variance (hors analyse, 9 trajectoires, terminé
  le 18/11 à 23:06, `rc=0`) : six reprises.
  - 16/11 vers 14:53 : la conduite s'est arrêtée sans trace (log vide, ni
    OOM ni redémarrage). Une session candidate orpheline a commité après
    coup ; la reprise (T79) a remis l'espace au commit de la session
    persistée.
  - Redémarrages de la machine le 16/11 à 23:28, le 17/11 à 01:48 et à
    02:46, le 18/11 à 00:11 et à 05:55. À chaque fois : services relancés,
    `bench doctor` à 0, `bench svc gc` sans erreur, reprise par
    `pilot-conduct`.
  - Grand livre : 262 sessions réconciliées, aucune en échec.
- 18/11/2026, constat après le passage de variance : l'isolation entre
  trajectoires n'est pas complète. `TMPDIR`, `TMP` et `TEMP` mènent bien au
  dossier propre à la session (T89), mais les candidats écrivent aussi dans
  `/tmp` en chemin littéral (`/tmp/all.log`, `/tmp/apply_p19.py`, un lien
  `/tmp/rp/node_modules` vers un autre espace…). 339 entrées de `/tmp` ont
  été créées ou modifiées pendant le passage, dont une partie par les
  candidats ; une trajectoire peut donc lire ou écraser les fichiers d'une
  autre. Le passage de variance reste hors analyse. L'expérience n'est pas
  lancée tant que ce point n'est pas tranché par le mandant.
- 19/11/2026, décision du mandant sur le point précédent : « /tmp privé par
  session » (SC-013). Chaque session `claude -p` du candidat a désormais un
  `/tmp` qui lui est propre, vide au départ et retiré après elle ; en
  corrigeant, la signature des commits du candidat par l'orchestrateur (git
  global de l'hôte) est aussi retirée. R = 10 est conservé. L'expérience
  tourne avec la correction.
- 20/11/2026, déviation de conduite décidée par le mandant : « Oui go on
  bascule après T4 mais sans faire de repreuve ». Jusque-là, les
  trajectoires s'exécutaient bras après bras (T1 à T10, puis M, puis H), si
  bien que l'effet du bras se confondait avec le temps écoulé. Après la fin
  de T rep4, l'ordre devient répétition après répétition, bras à
  l'intérieur : M1, H1, M2, H2, M3, H3, puis T5, M5, H5, et ainsi de suite.
  T rep4 terminée avant la bascule garde sa place, et M4, H4 suivent H3.
  Les clés de trajectoire ne dépendent pas de la position, l'analyse appariée
  par répétition n'est pas touchée, et aucune trajectoire n'est rejouée.
  Écart résiduel rapporté : pour les répétitions 1 à 4, T s'est exécuté
  avant M et H.
  Le changement (deux boucles interverties dans
  `packages/activities/src/pilot-conduct.ts`) n'est **pas re-prouvé** à
  HEAD, à la demande du mandant : seule la suite T46 a été rejouée isolément
  (5 cas sur 5 verts, au commit 42e4e5a3),
  et aucun cas ne vérifie l'ordre (son manifeste n'a qu'une répétition).
  Les preuves de la cascade restent donc périmées à HEAD jusqu'à une
  re-preuve ultérieure.
- 20/11/2026, bascule effectuée à 18:55 UTC, à la fin de T rep4 : la
  conduite a été arrêtée au début de la première période de T rep5 (rien de
  persisté pour T rep5) et relancée au code de 42e4e5a3 ; elle a repris sur
  M rep1. Arrêt volontaire, non compté parmi les reprises.
- 20/11/2026, incident de conduite à 19:13 UTC, causé par l'orchestrateur :
  après un redémarrage du conteneur, la procédure de reprise a été lancée
  alors que la conduite était toujours en vie. Deux conduites ont tourné
  1 min 10 s sur M rep1 : la seconde a remis l'espace de M rep1 sur son
  dernier commit persisté pendant le tour de correction de P6, puis y a
  ouvert sa propre session. La conduite d'origine s'est arrêtée seule en P7
  (grand livre des jetons incohérent, rien de persisté pour P7). Décision du
  mandant : « Revenir sur P6 tour 1 ». Les lignes du tour 1 de P6 et de la
  session échouée de P7 ont été sauvegardées puis retirées (tours de porte,
  notation de P6, grand livre), et la conduite a rejoué ce tour sur le commit
  du tour 0 de P6, persisté avant l'incident. P1 à P5 et le tour 0 de P6 de
  M rep1 sont inchangés. La procédure de reprise refuse désormais de relancer
  une conduite en vie.
- 21/11/2026, défaut du grand livre des jetons (T90), constaté pendant la
  conduite : la CLI envoie la taille de chaque résultat d'outil
  (`tool_result_size_bytes`) en `stringValue`, que le grand livre ne lisait
  pas comme un entier. 99 % des résultats y valaient 0, et le contexte qu'ils
  occupent était imputé à `texte` (98 % au lieu d'environ 23 %). Les totaux
  par session, donc H1 et H2, n'étaient pas touchés : seule la ventilation
  (critères secondaires) l'était. Décision du mandant : « Corriger + ajouter
  les catégories Bash », puis « dissocier code de prod et code de test ».
  Correction (65089ab9, ef81902b, d4fccb6f, f0cdef4f, 71ade906) : entiers
  OTEL en `stringValue` lus ; `Bash:autre` réparti en lecture, écriture, git
  et autre, et chaque lecture ou écriture (outils de Claude Code et Bash)
  répartie selon sa cible (code de prod, code de test, docs, autre), sommes
  exactes, sans toucher aux onze catégories de la décision 3 d'ADR-027 qui
  restent celles du rapport ; commande `bench token-ledger-rebuild` qui
  recalcule le grand livre depuis les données brutes persistées. Les 201
  sessions persistées ont été reconstruites (toutes réconciliées). La
  conduite tourne toujours au code de 42e4e5a3 : la reconstruction est
  rejouée avant chaque lecture et avant l'analyse finale. Seules les suites
  T90 et T95 ont été rejouées (3 cas sur 3 chacune), sans re-preuve complète.

- 22/11/2026, mesure secondaire ajoutée en cours de conduite : le prix réel.
  La mesure pré-enregistrée (somme des jetons bruts) compte la lecture en
  cache, environ 90 % des jetons, au même poids que l'entrée, la sortie et
  l'écriture en cache. Décision du mandant : « ajoute le coût pondéré en
  mesure secondaire, ce qu'on veut c'est avoir le vrai prix au final ». Prix
  d'une session : jetons du grand livre au tarif catalogue du modèle, en
  dollars par million — entrée 2, sortie 10, écriture en cache 4 (la CLI
  n'écrit qu'en cache d'une heure : 0 jeton en cache de 5 minutes sur les
  231 sessions persistées), lecture en cache 0,10. Vérifié sur ces 231
  sessions : égal, à 10⁻⁴ $ près, au `total_cost_usd` que la CLI rapporte.
  E₁ et E₂ sont recalculés sur ce prix (logarithme du rapport apparié, test
  t apparié bilatéral, Holm appliqué à cette seule paire secondaire). H1 et
  H2 restent jugés sur la mesure pré-enregistrée ; le prix est rapporté à
  côté, comme critère secondaire déclaré après le début de la conduite.
- 22/11/2026, écart constaté a posteriori : la version de la CLI a changé
  pendant la conduite. Les événements `init` des 231 sessions persistées
  donnent toutes le même modèle, le même effort (medium), le même mode de
  permission (`dontAsk`) et les mêmes outils (Task, Bash, Edit, Glob, Grep,
  Read, Write) ; aucune n'a lancé de sous-agent. Mais T rep1 (P1–P24) et
  T rep2 (P1–P20) ont tourné sous Claude Code 2.1.328, et tout le reste
  (T rep2 P21–P24, T rep3, T rep4, M et H) sous 2.1.329 : la CLI installée
  a été mise à jour entre le 20/11 00:52 et 01:59 UTC, hors de la conduite,
  vraisemblablement au redémarrage du conteneur. La version n'était ni
  épinglée ni relevée par le banc. Comme M et H n'ont connu que 2.1.329,
  la paire de la répétition 1 (et en partie la 2) compare deux versions :
  E₁ doit être relu en excluant ou en isolant ces paires. Rien n'est écarté :
  les répétitions 1 et 2 restent dans l'analyse principale, et le rapport
  donnera E₁ aussi sur les seules paires 2.1.329.
- 22/11/2026, version de la CLI épinglée à 2.1.329, à la demande du mandant
  (« Épingle la version 2.1.329 »). Le binaire du volume en lecture seule
  `/opt/claude-code`, que la plateforme remplace à chaque redémarrage du
  conteneur, a été copié tel quel (même sha256) dans
  `/home/user/bench-pin/claude-2.1.329/bin`, en lecture seule. La procédure de
  reprise place ce dossier en tête du PATH de la conduite, dont le candidat
  hérite, et refuse de relancer si la CLI trouvée n'est pas celle-là en
  2.1.329. La conduite en cours n'a pas été arrêtée : elle tourne déjà en
  2.1.329, et ne changera de binaire qu'à une reprise, qui passera par
  l'épingle. Le tableau de bord compte les sessions postérieures à
  l'épinglage dans une autre version (`cli_hors_epingle`) ; toute valeur non
  nulle est signalée au mandant. Aucun code du banc n'a changé.

## Extension : quatrième bras O (témoin en Opus 5.5)

Enregistrée le 22/11/2026, avant toute session du bras O, à la demande du
mandant (« je veux qu'on l'ajoute maintenant en cours de route »).

- **Question.** À consigne égale (celle du témoin T), changer de modèle
  change-t-il le prix réel d'une trajectoire ?
- **Bras O.** Exactement le bras T (même prompt de livraison, aucune
  consigne de méthode, pas de hook de tests), mais le candidat est
  Claude Opus 5.5, effort `medium`, au lieu de Sonnet 5.5. Même CLI
  épinglée (2.1.329), mêmes outils, même dépôt de départ.
- **QA inchangée.** La porte QA n'est pas un agent : c'est le même code
  déterministe pour tous les bras (scénarios ciblés, flux différentiels,
  redémarrages), et ses graines ne dépendent que de la répétition et de la
  période, donc O rejoue exactement les mêmes séquences que T, M et H de sa
  répétition. Les sessions de correction après un retour QA sont, comme
  pour les autres bras, menées par le candidat du bras, ici Opus 5.5.
- **H3.** E₃ = ln(prix O / prix T), apparié par répétition, test t apparié
  bilatéral, seuil 0,05. H3 forme sa propre famille : il n'entre pas dans
  la correction de Holm de H1 et H2, qui restent inchangées. La mesure est
  le prix en dollars et non les jetons, parce que les deux modèles n'ont ni
  le même tarif ni nécessairement le même découpage en jetons. Prix d'une
  session au tarif catalogue, en dollars par million : Sonnet 5.5 entrée 2,
  sortie 10, écriture en cache (1 h) 4, lecture en cache 0,10 ; Opus 5.5
  entrée 4, sortie 20, écriture en cache (1 h) 8, lecture en cache 0,20.
- **Critères secondaires (descriptifs).** Jetons bruts par trajectoire,
  retours QA par période et par trajectoire, temps par période,
  ventilation du grand livre.
- **Taille.** R = 10 paires (O, T). La variance de E₃ est inconnue :
  aucune puissance n'est revendiquée pour H3.
- **Ordre.** Le bras O est inséré dans la boucle existante (répétition en
  boucle externe) : après H rep2, la conduite joue O rep1 et O rep2, puis
  M, H et O pour les répétitions 3 et 4, puis T, M, H et O pour les
  répétitions 5 à 10.
- **Écarts connus d'avance.** O rep1 et O rep2 tournent plusieurs jours
  après T rep1 et T rep2, qui ont en plus tourné en grande partie sous la
  CLI 2.1.328. Aucune répétition n'est écartée : E₃ est rapporté sur les 10
  paires, et aussi sur les seules paires 3 à 10.
- **Mise en œuvre.** Le banc reçoit un modèle et un effort par bras (le
  modèle global du manifeste reste celui de T, M et H), et `net-analysis`
  calcule H3. La conduite est arrêtée entre deux périodes puis relancée sur
  ce code ; le tour interrompu, s'il y en a un, est rejoué comme à toute
  reprise.
- 22/11/2026, bras O mis en œuvre (bb68db18 : modèle et effort par bras,
  pour la livraison et les corrections ; H3 et prix dans `net-analysis` ;
  T95, T46 et T86 rejoués, 3/3, 5/5 et 4/4 ; T93 et T94 non rejoués, leurs
  tests nettoyant les services de trajectoire du PostgreSQL partagé avec la
  conduite). Bascule à 01:38 UTC, dès H rep2 notée : la conduite a été
  arrêtée au démarrage de M rep3 P1 (session interrompue, rien de
  persisté), le banc est passé à bb68db18, `cfg-net-o` et le bras O ont été
  ajoutés au manifeste, et la conduite relancée à 01:38:32 UTC sous la CLI
  épinglée. Sa première session est O rep1 P1, sous
  `--model claude-opus-5-5 --effort medium`. Cette relance volontaire n'est
  pas comptée comme une reprise.
- 22/11/2026, 02:47 UTC, la conduite tuée par le candidat. Pendant une
  session de correction de O rep1, le candidat a lancé, pour rejouer le
  rapport de QA, `for p in $(pgrep -x node); do kill $p; done`. Le piège à
  signaux (strace sur la conduite) donne l'émetteur du SIGTERM : ce shell
  du candidat. Le candidat voit tous les processus de la machine, et
  l'orchestrateur est un processus `node` : il a été tué avec les serveurs
  du candidat. La session interrompue n'a rien persisté. Aucune des 228
  sessions persistées jusque-là ne contient ce motif ; l'arrêt inexpliqué
  du 21/11 à 10:02 pourrait avoir la même cause, sans preuve possible, une
  session qui tue la conduite ne laissant aucune trace persistée.
  Protection posée sans toucher au code du banc ni à l'environnement du
  candidat : l'orchestrateur est lancé par un lien symbolique vers le même
  binaire `node`, nommé `bench-conduct` ; `pgrep -x node`, `pkill node`,
  `killall node` et `pkill -f node` ne le voient plus (vérifié). Reprise
  comptée (9e) à 02:49 UTC ; le tour interrompu est rejoué.
- 22/11/2026, 04:3x UTC, redémarrage du conteneur (10e reprise, relance à
  04:38:26 UTC). La plateforme a remplacé la CLI de `/opt/claude-code` par
  la 2.1.330 ; la reprise a trouvé la CLI épinglée 2.1.329 en tête du PATH
  et l'a utilisée : l'épinglage du 22/11 a joué son rôle.

## Extension : bras O retiré, quatrième bras A (témoin + carte d'architecture)

Enregistrée le 22/11/2026, avant toute session du bras A, à la demande du
mandant (« on va supprimer le bras O dans l'expérience en cours, et on va
faire T + carte d'architecture, à lancer ensuite, dans la même expérience.
Pour l'instant ce qui m'importe c'est de voir se dessiner des tendances,
pour à terme réduire potentiellement le périmètre de l'expérience »).

- **Bras O retiré** après 2 trajectoires (O rep1, O rep2). Elles restent
  dans la base et dans les rapports, à titre exploratoire : H3 n'est plus
  un test, seulement une description sur 2 paires (prix O / prix T ×3,63
  et ×2,92). Aucune autre trajectoire O ne sera jouée.
- **Bras A.** Le bras T (même prompt de livraison, même modèle Sonnet 5.5
  effort `medium`, pas de hook de tests), suivi, comme pour M, de cette
  consigne de méthode, mot pour mot :
  « Méthode : tiens à jour, à la racine du dépôt, un fichier
  ARCHITECTURE.md court qui sert de carte du code : pour chaque règle en
  vigueur (identifiant Pn.Rk), le ou les fichiers qui l'implémentent et les
  tests qui la couvrent, et pour chaque module, son rôle en une ligne. Au
  début de chaque session, lis d'abord cette carte, puis ne lis que les
  fichiers qu'elle désigne pour le ticket ; mets-la à jour dans le même
  commit que le code. »
  Même QA, mêmes graines (par répétition), même CLI épinglée.
- **Question.** Une carte du code tenue à jour par l'agent réduit-elle ce
  qu'il relit à chaque feature, et donc le prix et sa croissance ?
- **H4.** E₄ = ln(prix A / prix T), apparié par répétition, test t apparié
  bilatéral, seuil 0,05, famille à part (hors Holm de H1 et H2). Prix au
  tarif catalogue, comme défini plus haut.
- **Critère secondaire déclaré (tendance).** Pente du prix par feature :
  régression linéaire, par trajectoire, du prix de chaque période sur son
  numéro (P1 à P24), comparée entre A et T par différence appariée. Aussi :
  part des jetons de lecture du code de prod, retours QA par période.
- **Taille.** R = 10 paires (A, T) visées ; aucune puissance revendiquée.
  Le mandant pourra réduire le périmètre au vu des tendances : toute
  réduction sera consignée ici avant d'être appliquée, et ne supprimera
  aucune donnée déjà recueillie.
- **Ordre.** Après M rep3 : A rep1, A rep2, puis H rep3, A rep3, M, H et A
  pour la répétition 4, puis T, M, H et A pour les répétitions 5 à 10.
  A rep1 et A rep2 tournent des jours après T rep1 et T rep2 (et sous une
  autre CLI) : E₄ sera aussi donné sur les paires 3 à 10.
- **Mise en œuvre.** Aucun code du banc ne change : A est un bras à
  consigne de méthode, comme M. La conduite est arrêtée au démarrage de la
  trajectoire suivant M rep3, `cfg-net-o` est retiré du manifeste et
  `cfg-net-a` ajouté, puis la conduite est relancée.
- 22/11/2026, bascule vers le bras A à 22:24 UTC, dès M rep3 notée : la
  conduite a été arrêtée au démarrage de H rep3 P1 (session interrompue,
  rien de persisté), `cfg-net-o` retiré et `cfg-net-a` ajouté au manifeste
  (sauvegarde de l'ancien : `.avant-A`), banc inchangé (bb68db18), relance
  à 22:24:47 UTC sous la CLI épinglée et sous le nom `bench-conduct`. Sa
  première session est A rep1 P1 (Sonnet 5.5, prompt de T suivi de la
  consigne de carte). Relance volontaire, non comptée comme reprise.
- 24/11/2026, 00:38 UTC, redémarrage du conteneur : la conduite s'est
  arrêtée pendant la correction de A rep3 P20 (45 clauses rouges à
  l'entrée). Reprise par `recover-exp.sh` à 00:40 UTC (onzième reprise),
  CLI épinglée vérifiée en tête du PATH ; la porte de QA a repris au
  dernier tour persisté (1 clause rouge restante au contrôle suivant). Les
  redémarrages du seul processus de session de l'orchestrateur (23/11
  19:27, 24/11 13:35) n'ont pas touché la conduite et ne sont pas comptés.
- 24/11/2026, courbe normalisée ajoutée au tableau de bord (descriptive,
  hors de tout test) : prix de chaque période divisé par la taille du
  ticket (règles ajoutées, modifiées ou retirées dans `docs/spec.md` à
  cette période, de 2 à 9), en fonction du nombre de règles en vigueur (8 à
  80), avec l'exposant b de l'ajustement prix ∝ (règles en vigueur)^b ; et
  rapport du prix de chaque période à celui de T de la même répétition.

## Réduction du périmètre : répétitions 5 à 10 sur T et H seulement

- **Décision du mandant, 24/11/2026 vers 14:00 UTC** : « focus toi pour les
  prochains run sur H et T ». Consignée ici avant d'être appliquée.
- **Données au moment de la décision** (16 trajectoires terminées, H rep4 en
  cours à P19), prix au tarif catalogue : T 8,68 / 10,18 / 10,48 / 9,98 $ ;
  M 12,13 / 13,49 / 11,14 / 11,78 $ ; H 14,20 / 14,06 / 15,37 $ ; A 10,02 /
  10,87 / 10,62 $ ; O 31,50 / 29,77 $. Courbe normalisée : b = 0,62 (T),
  0,58 (M), 0,45 (H), 0,64 (A), 0,63 (O) ; rapport H/T par tiers de
  trajectoire ×1,72, ×1,62, ×1,37. La décision est donc prise au vu des
  données : tout ce qui suit sur H contre T est exploratoire.
- **Ce qui est joué.** H rep4 va à son terme. Ensuite, seulement T et H pour
  les répétitions 5 à 10, dans cet ordre : T5, H5, T6, H6, … T10, H10
  (12 trajectoires). M s'arrête à 4 répétitions, A à 3 : `cfg-net-m` et
  `cfg-net-a` sortent du manifeste (sauvegarde `.avant-HT`). Aucune donnée
  déjà recueillie n'est supprimée ; les trajectoires M et A non jouées
  restent dans la table des trajectoires et ne sont pas notées.
- **Effet sur les critères.** H1 (E₁ = ln M/T) est rendu sur les 4 paires
  avec M, H2 (E₂ = ln H/M) sur les 4 paires avec M et H, H4 (E₄ = ln A/T)
  sur les 3 paires avec A, en brut et en prix, avec les mêmes tests et les
  mêmes familles de Holm qu'annoncés ; n n'atteint pas 10 et aucune
  puissance n'est revendiquée.
- **Comparaison H contre T (nouvelle, exploratoire).** E₅ = ln(prix H /
  prix T), apparié par répétition, sur toutes les paires (H, T) jouées
  (jusqu'à 10), test t apparié bilatéral rendu à titre indicatif, sans
  famille de Holm et sans valeur confirmatoire puisque déclaré après avoir
  vu 3 paires. Même chose pour l'exposant b et le rapport au T par tiers,
  et pour la pente du prix par feature (différence appariée H − T).
- **Mise en œuvre.** Aucun code du banc ne change. Le manifeste est modifié
  tout de suite (la conduite en cours l'a déjà chargé, une reprise
  éventuelle partirait du nouveau) ; dès H rep4 notée, la conduite est
  arrêtée (la session de la trajectoire suivante, A rep4 P1, est
  interrompue sans rien persister) puis relancée sous la CLI épinglée.
  Relance volontaire, non comptée comme reprise.
- **Précision du mandant, même jour** : « On fera les autres plus tard je
  veux juste qu'on fasse d'abord H et T ». M et A ne sont pas arrêtés mais
  **reportés** : M rep5 à 10 et A rep4 à 10 seront joués après T et H
  rep10 (ou plus tôt sur décision du mandant), en réajoutant `cfg-net-m` et
  `cfg-net-a` au manifeste. H1, H2 et H4 restent visés sur 10 paires ; les
  valeurs sur 4 et 3 paires ci-dessus sont intermédiaires. Le report
  allonge l'écart de date (et éventuellement de CLI) entre les bras d'une
  même répétition : E₁, E₂ et E₄ seront aussi donnés séparément sur les
  paires jouées avant et après le report.
- 24/11/2026, bascule vers T et H à 21:20 UTC, dès H rep4 notée (16,18 $,
  34,5 M jetons, 3 corrections) : la conduite, qui venait d'entamer A rep4
  P1, a été arrêtée (session interrompue, rien de persisté pour A rep4),
  puis relancée à 21:20:46 UTC sur le manifeste réduit à `cfg-net-t` et
  `cfg-net-h`, sous la CLI épinglée et sous le nom `bench-conduct`, banc
  inchangé. Sa première session est T rep5 P1. Relance volontaire, non
  comptée comme reprise.
- 25/11/2026, 00:35 UTC, redémarrage du conteneur pendant T rep5 : reprise
  par `recover-exp.sh` à 00:37 UTC (douzième reprise), services relevés,
  CLI épinglée vérifiée, manifeste réduit à T et H conservé ; la conduite
  reprend au dernier tour persisté de T rep5.

## Arrêt de T et H après T rep8 (26/11/2026)

- **Décision du mandant**, 26/11/2026 vers 22:15 UTC, après lecture des
  résultats intermédiaires : « Oui on arrête après T8 ». T rep8, en cours,
  va à son terme ; H rep8, H rep9-10 et T rep9-10 ne sont pas joués.
  L'arrêt est anticipé et décidé **après avoir vu les données** : c'est un
  écart au plan (10 paires), consigné comme tel.
- **Motif.** Le principal constat sur T et H est tranché : H plus cher que
  T dans les 7 paires jouées, E₅ = 0,432 (prix H ≈ 1,54 × prix T, t
  indicatif 11,6), stable depuis 5 paires (1,56 → 1,52 → 1,54). Trois paires
  de plus n'y changeraient presque rien ; le budget est réorienté vers une
  nouvelle expérience (bras Haiku 5.5, voir plus bas), qui répond à une
  question que ce montage peut trancher.
- **Effet sur l'analyse.** E₅ est rendu sur les **7 paires** H/T (rep 1-7).
  T rep8 reste **sans paire** : elle entre dans les statistiques
  descriptives de T (prix moyen, coût par période, exposant b) et dans le
  calibrage du garde-fou de la nouvelle expérience, mais dans aucune
  comparaison appariée. Le resserrement de l'écart H/T en fin de trajectoire
  (rapport 1,66 / 1,74 / 1,39 par tiers) reste un constat descriptif et
  exploratoire, non confirmé.
- **M et A** restent **reportés** (décision du 24/11), aucune décision de les
  abandonner n'a été prise ; H1, H2 et H4 restent rendus sur 4, 4 et 3
  paires, intermédiaires.
- **Mise en œuvre.** Aucun code du banc ne change. Dès T rep8 notée
  (24 périodes) et la session suivante entamée (H rep8 P1), la conduite est
  arrêtée et n'est pas relancée : un fichier témoin (`ARRET_T8`) empêche la
  reprise automatique de la relancer. Ce que H rep8 aura pu consommer avant
  l'arrêt (au plus quelques secondes de P1, aucune période persistée) est
  exclu des analyses. Arrêt volontaire, non compté comme reprise.
- **Suite annoncée, pré-enregistrée à part avant lancement** : deux bras sur
  Claude Haiku 5.5, sans consigne supplémentaire de raisonnement (le modèle
  raisonne nativement) : HK-T (témoin) et HK-H (méthode et hook de H), à
  comparer à T. Garde-fou par période : coût plafonné à 1,5 × le coût moyen
  de T sur cette période (T rep1-8, figé avant lancement) et 10 corrections
  au plus ; le premier atteint arrête la trajectoire, comptée en échec à
  cette période. Effort, nombre de répétitions et critères seront figés dans
  ce pré-enregistrement séparé, avant toute session.
- 27/11/2026, arrêt effectif : T rep8 notée à 00:13:47 UTC (9,61 $,
  3 corrections, au plus 1 par période) ; la conduite venait d'entamer
  H rep8 P1, arrêtée à 00:14:05 UTC, nettoyage des trajectoires orphelines
  sans erreur. H rep8 n'a laissé aucune période notée, aucun tour de QA et
  aucune ligne au grand livre. T : 8 trajectoires, prix moyen 9,83 $
  (écart-type 1,12 $).

## Extension : bras Haiku 5.5 HK-T et HK-H (ADR-028)

Pré-enregistré le 27/11/2026, avant toute session Haiku.

- **Décision.** ADR-028 acceptée par le mandant le 26/11/2026 (« J'accepte
  l'ADR-028, effort high ») ; code livré par T96 (f2934af0, attesté en
  clean-room).
- **Bras.**
  - `HK-T` (configuration `cfg-net-hk-t`) : `claude-haiku-5-5`, effort
    `high`, sans consigne de méthode, sans hook.
  - `HK-H` (configuration `cfg-net-hk-h`) : `claude-haiku-5-5`, effort
    `high`, consigne de méthode et hook de tests de H, à l'identique.
  - Aucune consigne de raisonnement ajoutée. Le bras se lit
    « modèle + effort » : T reste à Sonnet 5.5, effort `medium`.
- **Appariement.** Les deux bras sont ajoutés à la **même campagne**
  `f-platform-net-exp`, pour que HK-T rep k et HK-H rep k reçoivent les
  mêmes graines (QA et notation) que T rep k. Ordre : HK-T rep1, HK-H rep1,
  …, HK-T rep5, HK-H rep5 ; la conduite est arrêtée après HK-H rep5 (le
  manifeste garde `repetitions: 10` pour ne pas toucher aux trajectoires
  déjà jouées).
- **Garde-fou** (`arms[i].guardrail`), identique pour les deux bras :
  - plafonds : `docs/pilot/f-platform-net-hk-plafonds.json`, sha256
    `afeb4e98cc903b7ebc44c94832f0cb8e9c550b8c80d2124b45af0c3f3776c9da`,
    soit 1,5 × le coût moyen de T rep1-8 sur chaque période (livraison et
    corrections, tarif Sonnet appel par appel), de 0,24 $ (P3) à 1,40 $
    (P20), 14,75 $ sur la trajectoire entière ;
  - `max_corrections` : 10 ;
  - vérifié entre deux sessions, **seulement quand la porte est encore
    rouge** : une période qui passe la QA au-delà de son plafond n'arrête
    pas la trajectoire, son coût est compté normalement (lecture fixée par
    la suite T96) ;
  - plafond atteint : la trajectoire s'arrête à cette période, marque dans
    `bench_guardrail_stops`, la période arrêtée n'est pas notée.
- **Tarif.** Celui de l'ADR-028 (Haiku 5.5 à deux paliers, chiffré appel par
  appel, prompt = entrée + cache lu + cache écrit, palier haut strictement
  au-delà de 100 000 jetons).
- **Critères principaux.**
  - C1 : taux d'achèvement de HK-T et de HK-H (trajectoires arrivées à P24
    sans garde-fou), sur 5.
  - C2 : E₆ = ln(prix HK-T / prix T), E₇ = ln(prix HK-H / prix HK-T),
    E₈ = ln(prix HK-H / prix T), appariés par répétition (rep1-5), sur les
    paires où chaque trajectoire concernée est complète ; t apparié
    bilatéral, IC à 95 %, Holm sur la famille {E₆, E₇, E₈}, α = 0,05.
    Avec n ≤ 5, aucune puissance n'est revendiquée ; une paire incomplète
    est exclue de E₆-E₈ et comptée dans C1.
- **Descriptifs.** Prix des trajectoires arrêtées jusqu'à leur arrêt (borne
  basse, jamais comparé à un prix complet) ; corrections par période ;
  pente du prix par feature ; prix par règle en vigueur et rapport au T de la
  même répétition par tiers ; part des requêtes au-delà de 100 000 jetons ;
  raisons d'arrêt.
- **Écarts connus d'avance.**
  - Écart de date : T rep1-5 jouées du 19 au 25/11, HK à partir du 27/11 ;
    même CLI épinglée 2.1.329.
  - Écart de code : le répertoire d'exécution passe de bb68db18 au commit
    de T96 avant le lancement. Seuls changent le tarif (Haiku), le garde-fou
    (bras qui le déclarent) et le rapport ; le chiffrage appel par appel est
    linéaire pour Sonnet et Opus, donc les prix de T et H doivent rester
    identiques : vérifié avant lancement en comparant `net-analysis` avant
    et après la mise à jour.
  - Haiku 5.5 n'a jamais été appelé par ce banc : la première session est
    surveillée ; un refus du modèle par la CLI arrête la conduite (incident
    consigné ici), jamais un remplacement silencieux.
- 27/11/2026, lancement des bras HK : répertoire d'exécution passé de
  bb68db18 à 430f2785 (code de T96) ; prix de T, M, H, O et A identiques
  au centime avant et après pour les 24 trajectoires terminées. Premier
  lancement refusé par la conduite à 00:17 UTC (un bras du manifeste dont
  la configuration n'était pas jouée) : les bras T et H retirés du
  manifeste, relance à 00:18:33 UTC, aucune session avant le refus. Bras
  `HK-T` et `HK-H` sur `claude-haiku-5-5`, effort `high`, garde-fou chargé
  (empreinte des plafonds vérifiée).
- 27/11/2026, 00:22:30 UTC, incident : la première session de HK-T rep1 P1
  s'est terminée en code de sortie non nul après 4 min, sans ligne au grand
  livre ; la conduite s'est arrêtée. Ce mode d'échec n'est pas propre à
  Haiku (H rep1 P22 et H rep2 P20 l'ont connu sous Sonnet) ; un appel
  minimal de contrôle, hors expérience (Haiku 5.5, effort `high`, CLI
  épinglée, 3 tours, 0,002 $), réussit. La sortie d'erreur de la session
  n'étant pas conservée par le banc, la cause n'est pas connue. Reprise par
  `recover-exp.sh` à 00:25 UTC (treizième reprise) : P1 est rejouée dans
  le même espace, qui garde les fichiers non commités de la tentative
  échouée (comme pour les deux reprises Sonnet citées) ; les jetons de la
  tentative échouée manquent au grand livre, si bien que le prix de HK-T
  rep1 en est sous-estimé (de l'ordre de quelques centimes).
- 27/11/2026, 02:32 UTC : HK-T rep1 arrêtée par le garde-fou à P14,
  plafond `cost` (coût de P14 après la livraison : 1,15 $ pour un plafond
  de 1,00 $, porte rouge, 0 correction) ; 13 périodes notées, 1 correction
  en tout, 6,73 $ jusqu'à l'arrêt, contre 3,99 $ pour T en moyenne sur P1-P14
  (borne basse, non comparée à un prix complet). Contexte : dès P2, 40 à
  67 % des requêtes de Haiku dépassent 100 000 jetons de prompt (palier
  haut), et ses jetons par période atteignent 3 à 26 fois ceux de T. La
  conduite enchaîne sur HK-H rep1, comme prévu.
- 27/11/2026, vers 03:15 UTC : HK-H rep1 arrêtée par le garde-fou à P5,
  plafond `cost` (coût de P5 après la livraison : 0,55 $ pour un plafond de
  0,38 $, porte rouge, 0 correction) ; 4 périodes notées, 2,45 $ jusqu'à
  l'arrêt, contre 1,05 $ pour T en moyenne sur P1-P5. La conduite enchaîne
  sur HK-T rep2.
- 27/11/2026, 04:21 UTC : redémarrage de la session d'orchestration
  (machine non redémarrée) ; la session `claude -p` de HK-T rep2 P7 se
  termine au même instant en code de sortie non nul, et la conduite
  s'arrête. Reprise par `recover-exp.sh` à 04:21:59 UTC (quatorzième
  reprise) ; P7 est rejouée dans l'espace laissé par la session
  interrompue, dont les jetons manquent au grand livre (prix de HK-T rep2
  légèrement sous-estimé).
- 27/11/2026, vers 05:15 UTC : HK-T rep2 arrêtée par le garde-fou à P10,
  plafond `cost` (coût de P10 après la livraison : 0,63 $ pour un plafond
  de 0,43 $, porte rouge, 0 correction) ; 9 périodes notées, 2 corrections,
  5,09 $ jusqu'à l'arrêt, contre 2,57 $ pour T en moyenne sur P1-P10. La
  conduite enchaîne sur HK-H rep2.
- 27/11/2026, vers 05:55 UTC : HK-H rep2 arrêtée par le garde-fou à P5,
  plafond `cost` (coût de P5 après la livraison : 0,58 $ pour un plafond de
  0,38 $, porte rouge, 0 correction) ; 4 périodes notées, 2,47 $ jusqu'à
  l'arrêt, contre 1,05 $ pour T en moyenne sur P1-P5. La conduite enchaîne
  sur HK-T rep3.
- 27/11/2026, 06:25 UTC : HK-T rep3 arrêtée par le garde-fou à P5,
  plafond `cost` (coût de P5 après la livraison : 0,40 $ pour un plafond de
  0,38 $, porte rouge, 0 correction) ; 4 périodes notées, 1,27 $ jusqu'à
  l'arrêt, contre 1,05 $ pour T en moyenne sur P1-P5. La conduite enchaîne
  sur HK-H rep3.
- 27/11/2026, 07:07 UTC : HK-H rep3 arrêtée par le garde-fou à P5,
  plafond `cost` (coût de P5 après la livraison : 0,45 $ pour un plafond de
  0,38 $, porte rouge, 0 correction) ; 4 périodes notées, 1,90 $ jusqu'à
  l'arrêt, contre 1,05 $ pour T en moyenne sur P1-P5. La conduite enchaîne
  sur HK-T rep4.
- 27/11/2026, 08:11 UTC : **écart au plan, décidé par le mandant** (« on
  arrête Haiku maintenant, c'est concluant non ? »). La conduite est
  arrêtée pendant HK-T rep4, à P8 (7 périodes notées, 2,85 $ jusque-là,
  contre 1,61 $ pour T en moyenne sur P1-P7) ; HK-H rep4, HK-T rep5 et
  HK-H rep5 ne sont pas jouées. HK-T rep4 n'est ni achevée ni arrêtée par
  le garde-fou : elle est censurée et sort du taux d'achèvement.
  Bilan (`bench net-analysis`) : taux d'achèvement 0/3 pour HK-T et 0/3
  pour HK-H. Les 6 arrêts tiennent tous au plafond `cost`, porte rouge
  après la livraison et 0 correction ; HK-H s'arrête chaque fois à P5,
  HK-T à P14, P10 et P5. Faute de paire complète, E₆, E₇ et E₈ ne sont pas
  calculables, et C2 reste sans réponse. Prix jusqu'à l'arrêt rapporté au
  prix moyen de T sur les mêmes périodes : HK-T de 1,2 à 2,0 fois,
  HK-H de 1,8 à 2,3 fois.
