# ADR-022 — Candidat isolé, reprise sans trou, porte rouge sur arbre propre

    statut : ACCEPTÉ — par le mandant le 02/11/2026 (« Fais tout en
             autonomie »), en réponse au compte rendu du passage court
             F-PLATFORM qui proposait ces trois changements
    ouvert : 02/11/2026
    porte  : le lancement de la session `claude -p` du candidat, la reprise de
             `bench pilot-conduct` sur F-PLATFORM, et `bench red`
    origine : passage court F-PLATFORM du 01-02/11/2026 (Sonnet 5.5 medium,
              2 bras, 1 répétition)

## Ce que le passage court a montré

1. **Le candidat héritait de la session qui l'orchestre.** Le premier essai
   lançait `claude -p` avec l'environnement complet de l'orchestrateur : la
   session du candidat portait l'identifiant de session de l'orchestrateur,
   ses commits portaient ses en-têtes, elle recevait des jetons GitHub, et son
   espace de travail, placé sous `.bench/` dans le dépôt du banc, lui donnait
   accès au `CLAUDE.md` du banc et aux racines de référence. Sa consommation
   était environ quatre fois celle d'une session propre (387 000 jetons contre
   89 000 à P1), ce qui fausse la mesure même de l'expérience. Le banc ne
   retirait que `ANTHROPIC_API_KEY` et `ANTHROPIC_AUTH_TOKEN` ; l'isolation du
   passage valide tenait à un script de lancement, donc à la vigilance de
   l'opérateur.
2. **La reprise laissait des trous.** Interrompu après la persistance de la
   session d'une période et avant sa notation, `bench pilot-conduct` reprenait
   à la période suivante : la période n'était jamais notée, et les régressions
   des périodes suivantes étaient calculées sans elle. Interrompu pendant une
   session, il relançait la session sur un espace de travail portant les
   fichiers non commis de la session tuée.
3. **La porte rouge lisait un arbre sale.** `bench red` exécute la suite sur
   l'arbre de travail courant. Pendant T75, un `dist/` reconstruit depuis une
   implémentation non commise a fait juger « vide de sens » un cas qui était
   rouge au commit des tests. Le contournement a été de rejouer la porte
   depuis un checkout propre.

## Décision

1. **Le candidat ne reçoit que ce que le banc lui donne.** La session
   `claude -p` est lancée avec un environnement construit à partir d'une liste
   blanche déclarée par le banc, jamais par soustraction de l'environnement
   ambiant ; avec une configuration Claude (`CLAUDE_CONFIG_DIR`) propre à sa
   trajectoire, vierge au départ ; et dans un espace de travail qui ne peut pas
   se trouver dans le dépôt du banc.
2. **Une période sans notation n'existe pas.** À la reprise, une session
   persistée sans notation est notée sur son commit avant toute nouvelle
   session, et l'espace de travail est remis sur le commit de la dernière
   session persistée avant de relancer une session.
3. **La porte rouge s'exécute comme l'acceptation.** `bench red` refuse un
   arbre de travail sale et exécute la suite sur un checkout neuf du commit
   courant.

## Spécification des tâches T78 à T80

Format calqué sur le cahier. Chaque bloc est la source verbatim de la carte
de spec de sa tâche, et `bench spec-lint` le vérifie contre ce fichier.

**T78 — Le candidat isolé de son orchestrateur**

Dépendances : T77. Livrables : environnement de la session `claude -p` construit à partir d'une liste blanche déclarée ; configuration Claude propre à chaque trajectoire ; refus d'une racine d'espaces de travail située dans le dépôt du banc.

Acceptation : `T78.A1` lancée par `bench pilot-conduct --provider claude-cli --live` avec le faux exécutable `claude`, chaque session reçoit un environnement dont chaque variable appartient à la liste blanche déclarée par le banc, et aucune variable `CLAUDECODE`, `CLAUDE_CODE_*`, `GH_TOKEN`, `GITHUB_TOKEN`, `ANTHROPIC_API_KEY` ou `ANTHROPIC_AUTH_TOKEN`, même quand l'appelant les a définies ; `A2` chaque session reçoit un `CLAUDE_CONFIG_DIR` propre à sa trajectoire, identique d'une période à l'autre de la trajectoire, distinct entre deux trajectoires, et situé hors du dépôt du banc et hors de l'espace de travail du candidat ; `A3` une racine d'espaces de travail située dans le dépôt du banc ou dans l'un de ses sous-répertoires est refusée avant toute session, et le refus nomme le chemin.

Commande : `pnpm verify:task T78`. PostgreSQL, le stockage objet et le faux exécutable `claude` sont requis ; aucun appel réel.

**T79 — La reprise du pilote F-PLATFORM sans période non notée**

Dépendances : T78. Livrables : notation, à la reprise, des sessions persistées sans notation ; remise de l'espace de travail sur le commit de la dernière session persistée avant toute nouvelle session.

Acceptation : `T79.A1` quand `bench pilot-conduct` sur F-PLATFORM s'arrête après la persistance de la session d'une période et avant celle de sa notation, une nouvelle exécution sur la même campagne note cette période sur le commit persisté de sa session, sans lancer de session pour elle, avant toute session d'une période suivante ; `A2` quand l'espace de travail d'une trajectoire porte, à la reprise, des fichiers modifiés ou non suivis après le commit de sa dernière session persistée, ils sont retirés avant la session suivante, et cette session part de ce commit ; `A3` au terme d'une campagne arrêtée puis reprise, chaque trajectoire a exactement une ligne notée par période, et chaque ligne porte le commit de la session persistée de sa période.

Commande : `pnpm verify:task T79`. PostgreSQL, le stockage objet et le faux exécutable `claude` sont requis ; aucun appel réel.

**T80 — La porte rouge sur un arbre propre**

Dépendances : T77. Livrables : refus de `bench red` sur un arbre de travail sale ; exécution de la porte rouge sur un checkout neuf du commit courant.

Acceptation : `T80.A1` `bench red <tâche>` refuse de s'exécuter, avant de lancer la moindre suite, quand l'arbre de travail porte une modification suivie ou un fichier non suivi et non ignoré, et le refus nomme ces chemins ; `A2` sur un arbre propre, la suite de la porte rouge s'exécute dans un checkout neuf du commit courant, de sorte qu'un `dist/` ou tout autre fichier ignoré présent dans l'arbre de travail ne change pas son verdict.

Commande : `pnpm verify:task T80`. Aucun service externe requis ; aucun appel réel.
