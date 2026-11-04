# ADR-024 — F-PLATFORM-XL : partir d'une grosse base gelée

    statut : ACCEPTÉ — par le mandant le 04/11/2026 (« 3 cellules,
             40 000 lignes, ouvre l'ADR-024 et lance »), en réponse au projet
             de pré-enregistrement docs/pilot/experience-f-platform-xl-preenregistrement.md
    ouvert : 04/11/2026
    porte  : le démarrage d'une trajectoire sur une base gelée, des modules de
             fond, les deux bases Q+ et Q−, et le rapport de l'expérience
    origine : expérience F-PLATFORM f-platform-exp-1 (docs/pilot/experience-f-platform-resultats.md)

## Ce que l'expérience 1 laisse ouvert

Sur 24 périodes, la consigne ATDD + SOLID double le coût sans améliorer la
justesse, et son surcoût augmente. Mais le projet reste petit pour un agent :
à P24, les fichiers du bras A font environ 1 000 lignes, que l'agent relit
d'un bloc. L'expérience F-PLATFORM-XL place l'agent devant une base qu'il ne
peut pas relire en une session (environ 40 000 lignes). Elle sépare aussi le
coût de produire un code de qualité du bénéfice de travailler dans un tel
code. Le dispositif, les hypothèses et la règle de taille sont dans le
pré-enregistrement ; cet ADR fixe ce que le banc doit savoir faire.

## Décision

1. **Une trajectoire peut partir d'une base gelée.** Le manifeste déclare la
   période de départ et, pour chaque bras, l'archive du dépôt de départ et
   son empreinte. Avant cette période, aucune session n'est lancée. Ensuite,
   tout se passe comme pour une trajectoire partie de P1 dont le dépôt serait
   celui de la base.
2. **Le volume vient de modules de fond, isolés du cœur.** Les modules de fond
   (back-office, notifications, exports, journal d'audit, imports, rapports
   internes, etc.) ont leurs propres opérations dans le protocole
   `bench.platform/1` et leur propre état. Ils ne lisent ni n'écrivent rien de
   F-PLATFORM, et aucun ticket de P13 à P24 ne les change. Leur comportement
   ne bouge donc jamais, ce qui permet de figer leurs réponses attendues une
   fois pour toutes. Leur documentation est écrite dans `docs/modules/` du
   dépôt, réécrite à chaque période comme `docs/spec.md`.
3. **Les réponses attendues du fond sont prouvées par deux mises en œuvre
   indépendantes.** Une mise en œuvre de référence, compacte, est écrite à
   partir de la seule documentation `docs/modules/` ; elle produit les
   réponses des flux de fond, qui sont gelées. La base Q+ est écrite par
   d'autres agents, sans lire ce code ni ses tests, et doit reproduire
   exactement ces réponses. Un désaccord est un défaut de la documentation,
   corrigé avant tout pilote.
4. **Deux bases de même comportement.**
   - **Q+** est modulaire et testée : cœur F-PLATFORM de P1 à P12 et modules
     de fond. Elle est écrite en JavaScript ESM sans dépendance, lancée par
     `node candidate.mjs` et testée avec `node:test`.
   - **Q−** est dérivée de Q+ par une transformation mécanique et
     déterministe : tests supprimés, modules d'un même domaine fusionnés en
     un seul fichier ; commentaires gardés (mandant, 04/11/2026).

   Ni l'une ni l'autre n'est écrite par le modèle candidat.
5. **Un rapport fixé par le pré-enregistrement.** Les cellules (A·Q+, A·Q−,
   B·Q+) sont des bras qui portent chacun leur base. Les prompts de A et de B
   sont ceux de l'expérience 1, octet pour octet. Le rapport calcule E₁ et E₂,
   la correction de Holm, et le coût par feature.

## Spécification des tâches T82 à T85

Format calqué sur le cahier. Chaque bloc est la source verbatim de la carte de
spec de sa tâche, et `bench spec-lint` le vérifie contre ce fichier.

**T82 — Démarrer une trajectoire sur une base gelée**

Dépendances : T81. Livrables : champ de manifeste `start_period` et, par bras, `base` (chemin d'une archive de dépôt et son empreinte sha256) ; espace de travail de chaque trajectoire restauré depuis l'archive de la base de son bras au début de `start_period` ; pilote et rapport limités aux périodes `start_period` à 24.

Acceptation : `T82.A1` lancé par `bench pilot-conduct --provider claude-cli --live` avec le faux exécutable `claude` sur F-PLATFORM, un manifeste qui déclare `start_period` 13 et une base par bras ne lance aucune session avant P13, et la session de P13 de chaque trajectoire part d'un espace de travail dont les fichiers suivis sont exactement ceux de l'archive de la base de son bras, à l'ajout ou au remplacement près des documents que le moteur écrit à P13 ; `A2` une base dont l'archive n'a pas l'empreinte déclarée est refusée avant toute session, et le refus nomme le bras et les deux empreintes ; `A3` chaque période de P13 à P24 est notée comme la même période d'une trajectoire partie de P1 dont le dépôt, au début de P13, serait celui de la base, avec les mêmes séquences, les mêmes flux et les mêmes contrôles de régression, et le rapport ne porte que les périodes P13 à P24 ; `A4` arrêté puis relancé, le pilote reprend selon T79 et ne restaure jamais une seconde fois la base dans une trajectoire qui a déjà une session persistée.

Commande : `pnpm verify:task T82`. PostgreSQL, le stockage objet et le faux exécutable `claude` sont requis ; aucun appel réel.

**T83 — Les modules de fond**

Dépendances : T82. Livrables : documentation des modules de fond dans `docs/modules/` du dépôt du candidat ; opérations de fond du protocole `bench.platform/1`, isolées de F-PLATFORM ; mise en œuvre de référence du fond ; flux de fond et leurs réponses attendues gelés dans la racine `acceptance/reference-platform-xl` ; note de fond à chaque période.

Acceptation : `T83.A1` dans la mise en œuvre de référence, une séquence d'opérations de fond donne les mêmes réponses qu'elle soit jouée seule ou entrelacée avec n'importe quelle séquence d'opérations F-PLATFORM, et inversement ; `A2` la mise en œuvre de référence, lancée par `node candidate.mjs` selon `bench.platform/1`, reproduit exactement la réponse attendue de chaque requête de chaque flux de fond gelé, et les flux gelés couvrent chaque opération de fond et chaque code d'erreur documenté dans `docs/modules/` ; `A3` à chaque période d'une trajectoire, chaque flux de fond est rejoué contre le candidat, la note de fond est la fraction de flux sans divergence, et chaque divergence persistée porte le module, l'opération, la réponse attendue et la réponse reçue ; `A4` la mise en œuvre de référence privée d'un module de fond obtient une note de fond inférieure à 1, et chaque divergence nomme ce module ; `A5` les fichiers de `docs/modules/` sont identiques à chaque période, une modification par le candidat est remplacée à la période suivante, et `docs/spec.md` y renvoie.

Commande : `pnpm verify:task T83`. PostgreSQL et le stockage objet sont requis ; aucun appel réel.

**T84 — Les bases Q+ et Q−**

Dépendances : T83. Livrables : base Q+ (dépôt du candidat à l'entrée de P13 : cœur F-PLATFORM de P1 à P12 et modules de fond, avec ses tests) ; commande `bench derive-base` qui dérive Q− de Q+ ; archives des deux bases et leurs empreintes ; mesures de taille et de qualité des deux bases.

Acceptation : `T84.A1` notées à P12 comme une trajectoire, Q+ et Q− obtiennent chacune 1 sur chaque clause active, 1 au différentiel, 1 à la note de fond, et aucune régression ; `A2` sur chaque flux de fond gelé, Q+ et Q− reproduisent exactement chaque réponse attendue ; `A3` `bench derive-base` appliqué deux fois à Q+ produit deux fois la même archive, dont l'empreinte est celle de Q− déclarée, Q− ne contient aucun fichier de test, et sur des flux F-PLATFORM de P12 et des flux de fond générés à partir d'une graine absente des contrôles, Q+ et Q− donnent des réponses identiques ; `A4` mesurées comme en T76, Q+ compte entre 38 000 et 42 000 lignes de code applicatif hors tests, avec une taille moyenne de fichier d'au plus 150 lignes, une complexité moyenne d'au plus 5 et une couverture d'au moins 0,8 par ses propres tests, et Q− compte au moins 36 000 lignes de code applicatif, avec une taille moyenne de fichier d'au moins 1 000 lignes et aucun test.

Commande : `pnpm verify:task T84`. PostgreSQL et le stockage objet sont requis ; aucun appel réel.

**T85 — Le rapport de l'expérience F-PLATFORM-XL**

Dépendances : T84. Livrables : cellules déclarées comme bras portant chacun sa base ; rapport par cellule ; calcul de E₁ et E₂ du pré-enregistrement avec la correction de Holm ; coût par feature.

Acceptation : `T85.A1` lancé par `bench pilot-conduct --provider claude-cli --live` avec le faux exécutable `claude` sur trois cellules et deux répétitions de P13 à P24, le prompt de chaque session des cellules A·Q+ et A·Q− est identique octet pour octet au prompt du bras A de F-PLATFORM à la même période, et celui de chaque session de B·Q+ au prompt du bras B ; `A2` sur des données fabriquées dont les effets sont connus, le rapport retrouve E₁ = ln(coût A·Q− / coût A·Q+) apparié par répétition, E₂ = ln(coût B·Q+ / coût A·Q+) comparé par t de Welch aux valeurs de ln(B/A sur P13–P24) de l'expérience 1 lues dans `docs/pilot/experience-reel-2026-11-03-f-platform.json`, leurs IC à 95 %, leurs p bruts et ajustés par Holm, et les décisions qui en découlent, tous calculés à la main ; `A3` le rapport donne, par cellule et par période, le coût moyen, minimum et maximum, le coût par clause du ticket, la note de fond et les régressions, ainsi que, par répétition, la pente de ln(jetons par clause) sur les périodes et son IC à 95 %.

Commande : `pnpm verify:task T85`. PostgreSQL, le stockage objet et le faux exécutable `claude` sont requis ; aucun appel réel.
