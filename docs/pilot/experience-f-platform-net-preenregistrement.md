# Expérience F-PLATFORM-NET — pré-enregistrement

    statut : critères FIGÉS le 15/11/2026, avant la première session de
             l'expérience et de ses passages préalables (ADR-027 accepté par
             le mandant le 13/11/2026 : « J'accepte l'ADR-027 » ; révision
             SC-010 décidée par le mandant le 14/11/2026 ; lancement demandé
             le 15/11/2026 : « oui »)
    code : 20f3e6f0 (96/96 tâches prouvées à HEAD, T90 à T95 comprises)
    R : à fixer par la règle de « Taille », après les passages préalables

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
