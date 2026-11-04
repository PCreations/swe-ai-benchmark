# Expérience F-PLATFORM-XL — pré-enregistrement

    statut : PROJET — à valider par le mandant ; rien n'est lancé. Ce texte
             est figé (commit horodaté) avant toute session de l'expérience,
             une fois les points ouverts tranchés.
    rédigé le : 04/11/2026, à la demande du mandant (« Prépare le
             pré-enregistrement de l'option 2 ») ; bras minimal ajouté à sa
             demande (« un bras Sonnet 5.5 sans aucun prompt, juste "vas-y
             implémente ça" », chaque ticket partant du code précédent sans
             l'historique des conversations)
    suite de : experience-f-platform-resultats.md (expérience 1)
    code : à fixer au commit où le chantier ci-dessous est prouvé à HEAD

## Pourquoi cette expérience

L'expérience 1 a montré que, sur 24 périodes, la discipline ATDD + SOLID
double le coût sans améliorer la justesse, et que son surcoût **augmente** au
lieu de s'amortir. Réserve principale : le projet reste petit pour un agent.
À P24, les fichiers du bras A font environ 1 000 lignes, que l'agent relit
d'un bloc. Le bénéfice attendu d'un code structuré (modifier un morceau sans
tout relire) n'avait donc pas lieu d'apparaître.

Cette expérience place l'agent d'emblée dans la situation où il **ne peut
plus tout relire**. Elle sépare aussi deux effets que l'expérience 1
confondait dans le bras B :

1. le coût de **produire** un code de qualité (tests, découpage) ;
2. le bénéfice de **travailler dans** un code de qualité.

## Questions

- **Q1 (qualité héritée).** À consigne égale, un agent qui reprend une
  grosse base bien structurée et testée coûte-t-il moins cher qu'un agent qui
  reprend la même base, de même comportement, mais monolithique et sans
  tests ?
- **Q2 (discipline à l'échelle).** Sur une grosse base, le surcoût de la
  consigne ATDD + SOLID est-il plus faible que sur le petit projet de
  l'expérience 1 ?
- **Q3 (prompt minimal).** Qu'apporte le prompt du bras A par rapport à un
  usage brut, « implémente le ticket », sans aucune autre indication ? On
  mesure son effet sur le coût et sur la justesse.

## Dispositif

### Les deux bases de départ

Les deux bases ont le **même comportement** et environ **40 000 lignes** de
code applicatif. Elles implémentent les périodes P1 à P12 de F-PLATFORM,
au sein d'une plateforme plus large (voir « Le volume » ci-dessous).

| Base | Forme | Cible (calquée sur l'expérience 1) |
|---|---|---|
| **Q+** | modulaire, tests d'acceptation et unitaires | fichiers ≤ 150 lignes en moyenne, couverture ≥ 80 %, complexité moyenne ≤ 5 |
| **Q−** | **dérivée mécaniquement de Q+** : tests supprimés, modules d'un même domaine fusionnés en gros fichiers, commentaires retirés | fichiers ≥ 1 000 lignes en moyenne, 0 test |

Dériver Q− de Q+ par transformation mécanique garantit que les deux bases ne
diffèrent que par la forme, pas par le comportement ni par la qualité des
algorithmes. L'équivalence est vérifiée avant tout pilote. Les deux bases
doivent obtenir 1 sur chaque clause de P1 à P12 (calibration de T77) et sur
chaque clause de fond (voir ci-dessous). Leurs mesures de qualité sont
publiées avec les données.

Environ 40 000 lignes représentent de l'ordre de 500 000 jetons, bien
au-delà de ce que l'agent peut relire en une session. C'est la condition
que l'expérience 1 n'atteignait pas.

### Le volume : des clauses de fond

Le cœur F-PLATFORM de P1 à P12 n'occupe que quelques milliers de lignes. Le
reste de la base est fait de **modules de fond** réalistes :
- back-office ;
- notifications ;
- exports comptables ;
- journal d'audit ;
- imports CSV ;
- messages localisés ;
- rapports internes.

Chacun est décrit par des **clauses de fond**, présentes dans `docs/spec.md`
et `docs/api.md`, actives de P1 à P24, et qui ne changent jamais.

Ces clauses sont recontrôlées **à chaque période**, comme régressions, par des
séquences du banc que le candidat ne voit pas. Sans ce contrôle, l'agent
pourrait alléger la base en supprimant le code qui ne compte pas. Certains
tickets de P13 à P24 touchent ces modules par effet de bord. Par exemple, une
facture de P14 doit apparaître dans l'export comptable. C'est ce qui oblige
l'agent à naviguer dans la base.

### Les cellules

Chaque trajectoire part de la base au début de P13 et reçoit les tickets
**P13 à P24** de F-PLATFORM, inchangés et déjà calibrés. Le modèle, l'effort,
l'outil et l'isolation sont les mêmes que dans l'expérience 1.

| Cellule | Base | Consigne | Rôle |
|---|---|---|---|
| **A·Q+** | Q+ | naturelle (A) | référence |
| **A·Q−** | Q− | naturelle (A) | Q1 |
| **B·Q+** | Q+ | ATDD + SOLID (B, mot pour mot comme dans l'expérience 1) | Q2 |
| **M·Q+** | Q+ | minimale (M) : le prompt entier est `Implémente le ticket docs/tickets/Pnn.md.` | Q3 |

Le prompt de M **remplace** celui de A ; il ne s'y ajoute pas. Il ne
contient ni la présentation du dépôt, ni le renvoi à la spec et au contrat,
ni la consigne « respecte toutes les règles en vigueur, pas seulement les
nouvelles ». Le contenu du dépôt est identique pour toutes les cellules : le
code, `docs/spec.md`, `docs/api.md` et les tickets. Partir d'une base
existante rend ce prompt viable, puisque le protocole d'application est déjà
implémenté.

**Sans historique, dans toutes les cellules.** Chaque période est une session
`claude -p` neuve, lancée avec `--no-session-persistence`. Elle ne voit que le
dépôt laissé par la période précédente, jamais la conversation. C'était déjà
le cas dans l'expérience 1, et c'est maintenu ici à l'identique.

Une cellule supplémentaire **B·Q−** (imposer la discipline sur du code hérité)
est possible. Elle n'est pas proposée par défaut, car elle ne sert aucune
des trois questions (voir point ouvert 1).

Au sein d'une répétition, les cellules partagent la graine des contrôles,
comme les deux bras de l'expérience 1.

## Critères principaux

Coût d'une période : total des jetons de sa session (définition de T76).
Coût d'une trajectoire : somme sur P13 à P24.

**H1 — qualité héritée.** E₁ = ln(coût A·Q− / coût A·Q+), apparié par
répétition. Si un code de qualité réduit le coût du développement futur,
E₁ > 0. Test : t apparié, bilatéral.

**H2 — discipline à l'échelle.** E₂ = ln(coût B·Q+ / coût A·Q+), par
répétition. Elle est comparée aux 10 valeurs de ln(B/A sur P13–P24) de
l'expérience 1. Ces valeurs ont une moyenne de 0,765 (rapport 2,15) et un
écart-type de 0,168. Elles proviennent des données archivées
`experience-reel-2026-11-03-f-platform.json`. Si le surcoût de la discipline
diminue quand le projet grossit, la moyenne de E₂ est inférieure à 0,765.
Test : t de Welch, bilatéral.

**H3 — prompt minimal.** E₃ = ln(coût M·Q+ / coût A·Q+), apparié par
répétition. Test : t apparié, bilatéral. Un coût moindre n'a de sens qu'à
justesse comparable. On donne donc avec E₃, apparié de la même façon, l'écart
de clauses satisfaites à P24 et l'écart de régressions cumulées entre M·Q+ et
A·Q+, avec leur intervalle de confiance. Ces deux écarts servent à la lecture
de H3 et n'entrent pas dans la correction.

Les trois tests (H1, H2, H3) sont corrigés par **Holm** (α global = 0,05). On donne
l'intervalle de confiance à 95 % de chaque effet et, en contrôle, le
rééchantillonnage de T33.

Lecture fixée d'avance :
- **H2 rejetée dans le sens attendu** (E₂ plus petit) : la taille du projet
  explique, au moins en partie, le résultat de l'expérience 1.
- **E₂ < 0** (B·Q+ moins cher que A·Q+) : la discipline paie à cette
  échelle. Ce résultat est rapporté à part, comme constat descriptif.
- **H1 et H2 non rejetées** : l'hypothèse « pas assez complexe » n'est pas
  soutenue à 40 000 lignes.
- **H3 :**
  - si M coûte moins sans perte de justesse, le prompt de A n'apporte rien ;
  - si M coûte moins mais perd des clauses ou fait plus de régressions, le
    prompt de A achète de la justesse, et on rapporte le prix de chaque clause
    gagnée ;
  - si M coûte plus, le prompt de A fait économiser.

## Critères secondaires (descriptifs)

- Clauses de P13 à P24 satisfaites et régressions, par période et par cellule.
- Régressions sur les clauses de fond.
- Évolution des mesures de qualité sous chaque cellule, notamment : A·Q+
  dégrade-t-il la base, et à quelle vitesse ?
- Structure du coût :
  - part des lectures de cache ;
  - nombre de tours ;
  - fichiers lus par session, si la sortie de `claude -p` le permet.
- Coût au tarif public.

## Taille

Avant l'expérience, deux passages qui n'entrent pas dans l'analyse :
1. un **passage court** (1 répétition par cellule), pour mesurer le coût réel
   d'une session sur une base de 40 000 lignes, et vérifier que le prompt de M
   suffit à produire un candidat que le banc peut noter ;
2. un **passage de variance** (3 répétitions par cellule).

R est ensuite fixé par la règle suivante, appliquée avant la première session
de l'expérience :
- R est la plus petite valeur qui donne 80 % de puissance pour détecter
  |E₁| = ln(1,15), soit 15 % d'écart de coût, avec l'écart-type observé ;
- **avec au minimum R = 10** ;
- si la règle demande plus de 20 répétitions, le mandant est consulté avant
  de lancer.

Repères tirés de l'expérience 1 :
- l'écart-type de ln(coût de A sur P13–P24) entre répétitions était de 0,06 ;
- à R = 10, H2 détecterait un recul du rapport B/A de 2,15 à environ 1,72.

Ordre de grandeur, à confirmer par le passage court : 4 cellules × 10
répétitions × 12 périodes = 480 sessions. Sur le petit projet, une session de
P13 à P24 coûtait 0,56 M de jetons. Sur une base de 40 000 lignes, il faut
compter **2 à 5 fois plus**, soit 0,5 à 1,3 milliard de jetons et environ 330 à
870 $ au tarif annoncé par `claude -p`, sur le forfait du mandant.

## Conduite

- `bench pilot-conduct --provider claude-cli --live --mode live`, depuis une
  copie de travail figée au commit fixé plus haut. L'isolation (T78), la
  reprise (T79) et la calibration (T77) restent en vigueur.
- Les sessions interrompues par un redémarrage du conteneur sont rejouées, et
  seule la session persistée est comptée. Le nombre de reprises est rapporté.
- Aucune répétition n'est écartée après coup. Toute déviation à ce document
  est rapportée avec les résultats.

## Ce qu'il faut construire avant (chantier du banc)

Rien de ceci n'existe aujourd'hui. Une trajectoire démarre toujours sur un
dépôt vide à P1 (T48). Le chantier passe par un **ADR-024**, qui doit être
accepté par le mandant, et quatre tâches :

| Tâche | Objet |
|---|---|
| T82 | Démarrer une trajectoire à une période k, depuis une archive de dépôt initiale gelée et identifiée par son empreinte |
| T83 | Clauses de fond : texte, contrat, mise en œuvre dans le modèle attendu, faits gelés calculés à la main, contrôles de régression |
| T84 | Bases Q+ et Q− : construction de Q+, dérivation mécanique de Q−, preuve d'équivalence (calibration P1–P12 et fond, sur les deux) et mesures de qualité |
| T85 | Pilote à cellules (base × consigne) sur P13–P24, dont une consigne qui remplace le prompt entier (M) et dont le prompt envoyé est contrôlé octet pour octet ; rapport par cellule ; calcul de E₁, E₂ et E₃ avec Holm ; comparaison à l'expérience 1 |

La base Q+ (environ 40 000 lignes) est écrite par des agents de ce chantier,
à partir de la spec, et jamais par le modèle candidat. C'est le poste le plus
long et le principal risque. Si la calibration de P1 à P12 ou des clauses de
fond échoue, la base est corrigée avant tout pilote, jamais la source.

## Limites connues d'avance

- **Comparaison entre expériences.** H2 compare à l'expérience 1, faite sur
  une autre version du banc et avec un autre point de départ : le code propre
  à chaque bras, contre une base commune ici.
- **Base écrite par des agents.** La base de départ ressemble à du code écrit
  par des agents, pas à une base humaine vieille de plusieurs années.
- **Q− est une dégradation de forme seulement.** Les gros fichiers et
  l'absence de tests sont représentés, mais pas les incohérences ou le code
  mort d'un vrai code hérité. L'effet mesuré par H1 est donc probablement une
  borne basse.
- **Un seul niveau de taille.** L'expérience ne situe pas le point de
  bascule, s'il existe. Elle dit seulement si, à 40 000 lignes, on est
  au-delà.

## Points ouverts pour le mandant

1. **Ajouter B·Q− ?** Cette cellule coûte un quart de sessions en plus, pour
   une question qui n'est ni Q1, ni Q2, ni Q3.
2. **Taille et composition de la base.** Faut-il confirmer environ 40 000
   lignes et des modules de fond ? Une base plus petite (environ 20 000
   lignes) coûterait moins cher mais resterait proche de la limite de
   relecture.
3. **Base du bras minimal.** M part de Q+, ce qui le compare à A·Q+ ; c'est
   le choix proposé. Faut-il plutôt partir de Q−, ou des deux, ce qui
   ajouterait une cellule ?
4. **ADR-024.** Faut-il l'ouvrir et lancer le chantier T82 à T85 en
   autonomie ?
