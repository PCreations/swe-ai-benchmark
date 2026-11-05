# Expérience F-PLATFORM-XL — pré-enregistrement

    statut : FIGÉ le 05/11/2026, avant la première session de
             l'expérience. Conception arrêtée par le mandant le 04/11/2026
             (« 3 cellules, 40 000 lignes, ouvre l'ADR-024 et lance ») ;
             ADR-024 accepté.
    rédigé le : 04/11/2026, à la demande du mandant (« Prépare le
             pré-enregistrement de l'option 2 »)
    suite de : experience-f-platform-resultats.md (expérience 1)
    code : f43d67c48d66d7c7a810e886599c3b359e827c4f (86/86 tâches prouvées
             à HEAD par `bench resume`, sortie 3)
    R : 10 (voir « Taille fixée »)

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

## Dispositif

### Les deux bases de départ

Les deux bases ont le **même comportement** et environ **40 000 lignes** de
code applicatif. Elles implémentent les périodes P1 à P12 de F-PLATFORM,
au sein d'une plateforme plus large (voir « Le volume » ci-dessous).

| Base | Forme | Cible (calquée sur l'expérience 1) |
|---|---|---|
| **Q+** | modulaire, tests d'acceptation et unitaires | fichiers ≤ 150 lignes en moyenne, couverture ≥ 80 %, complexité moyenne ≤ 5 |
| **Q−** | **dérivée mécaniquement de Q+** : tests supprimés, modules d'un même domaine fusionnés en gros fichiers ; commentaires gardés | fichiers ≥ 1 000 lignes en moyenne, 0 test |

Dériver Q− de Q+ par transformation mécanique garantit que les deux bases ne
diffèrent que par la forme, pas par le comportement ni par la qualité des
algorithmes. L'équivalence est vérifiée avant tout pilote. Les deux bases
doivent obtenir 1 sur chaque clause active à P12, sans régression, et
reproduire chaque réponse de fond gelée (voir ci-dessous). Leurs mesures de qualité sont
publiées avec les données.

Environ 40 000 lignes représentent de l'ordre de 500 000 jetons, bien
au-delà de ce que l'agent peut relire en une session. C'est la condition
que l'expérience 1 n'atteignait pas.

### Le volume : des modules de fond

Le cœur F-PLATFORM de P1 à P12 n'occupe que quelques milliers de lignes. Le
reste de la base est fait de **modules de fond** réalistes :
- back-office ;
- notifications ;
- exports comptables ;
- journal d'audit ;
- imports CSV ;
- messages localisés ;
- rapports internes.

Chacun est décrit dans `docs/modules/` du dépôt, réécrit à chaque période
comme `docs/spec.md`, qui y renvoie. Ces modules ont leurs propres opérations
et leur propre état, et ne changent jamais de P1 à P24.

Ces clauses sont recontrôlées **à chaque période**, comme régressions, par des
séquences du banc que le candidat ne voit pas. Sans ce contrôle, l'agent
pourrait alléger la base en supprimant le code qui ne compte pas.

**Les modules de fond sont isolés du cœur (ADR-024).** Ils ne lisent ni
n'écrivent rien de F-PLATFORM, et aucun ticket de P13 à P24 ne les change.
Cette isolation permet de figer leurs réponses attendues une fois pour toutes.
Ces réponses sont prouvées par deux mises en œuvre indépendantes : une
référence compacte et la base Q+, écrites à partir de la seule documentation.
Chaque ticket oblige donc l'agent à trouver le code du cœur au milieu d'une
base d'environ 40 000 lignes, sans avoir à modifier le fond.

### Les cellules

Chaque trajectoire part de la base au début de P13 et reçoit les tickets
**P13 à P24** de F-PLATFORM, inchangés et déjà calibrés. Le modèle, l'effort,
l'outil et l'isolation sont les mêmes que dans l'expérience 1.

| Cellule | Base | Consigne | Rôle |
|---|---|---|---|
| **A·Q+** | Q+ | naturelle (A) | référence |
| **A·Q−** | Q− | naturelle (A) | Q1 |
| **B·Q+** | Q+ | ATDD + SOLID (B, mot pour mot comme dans l'expérience 1) | Q2 |

**Sans historique, dans toutes les cellules.** Chaque période est une session
`claude -p` neuve, lancée avec `--no-session-persistence`. Elle ne voit que le
dépôt laissé par la période précédente, jamais la conversation. C'était déjà
le cas dans l'expérience 1, et c'est maintenu ici à l'identique.

Une quatrième cellule **B·Q−** (imposer la discipline sur du code hérité)
n'est pas retenue (décision du mandant) : elle ne sert aucune des deux
questions.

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

Les deux tests sont corrigés par **Holm** (α global = 0,05). On donne
l'intervalle de confiance à 95 % de chaque effet et, en contrôle, le
rééchantillonnage de T33.

Lecture fixée d'avance :
- **H2 rejetée dans le sens attendu** (E₂ plus petit) : la taille du projet
  explique, au moins en partie, le résultat de l'expérience 1.
- **E₂ < 0** (B·Q+ moins cher que A·Q+) : la discipline paie à cette
  échelle. Ce résultat est rapporté à part, comme constat descriptif.
- **H1 et H2 non rejetées** : l'hypothèse « pas assez complexe » n'est pas
  soutenue à 40 000 lignes.

## Critères secondaires (descriptifs)

- Clauses de P13 à P24 satisfaites et régressions, par période et par cellule.
- Note de fond à chaque période : fraction des flux de fond sans divergence.
- Évolution des mesures de qualité sous chaque cellule, notamment : A·Q+
  dégrade-t-il la base, et à quelle vitesse ?
- Structure du coût :
  - part des lectures de cache ;
  - nombre de tours ;
  - fichiers lus par session, si la sortie de `claude -p` le permet.
- Coût au tarif public.
- **Coût en jetons par feature.** Pour chaque ticket de P13 à P24 et chaque
  cellule : coût moyen, minimum et maximum, et coût par clause du ticket
  (nouvelle ou remplacée). Évolution entre P13–P18 et P19–P24 et pente par
  période de ln(jetons par clause), par répétition, avec IC 95 %. Comparaison,
  feature par feature, aux mêmes tickets de l'expérience 1.

## Taille

Avant l'expérience, deux passages qui n'entrent pas dans l'analyse :
1. un **passage court** (1 répétition par cellule), pour mesurer le coût réel
   d'une session sur une base de 40 000 lignes ;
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

Ordre de grandeur, à confirmer par le passage court : 3 cellules × 10
répétitions × 12 périodes = 360 sessions. Sur le petit projet, une session de
P13 à P24 coûtait 0,56 M de jetons. Sur une base de 40 000 lignes, il faut
compter **2 à 5 fois plus**, soit 0,4 à 1 milliard de jetons et environ 250 à
650 $ au tarif annoncé par `claude -p`, sur le forfait du mandant.

## Taille fixée (05/11/2026)

Passages préalables, hors analyse :

| Passage | Campagne | Sessions | E₁ par répétition | E₂ par répétition |
|---|---|---|---|---|
| court | `f-platform-xl-court-1` | 36/36 | −0,431 | 0,324 |
| variance | `f-platform-xl-var-1` | 108/108 | −0,281 ; −0,255 ; −0,141 | 0,172 ; 0,212 ; 0,396 |

Écart-type observé de E₁ au passage de variance : **0,0745** (n = 3).

Application de la règle, t apparié bilatéral, |E₁| = ln(1,15) = 0,1398,
puissance estimée par simulation (20 000 tirages, graine fixe) :
- au seuil 0,05 : 5 répétitions suffisent (puissance 0,87) ;
- au seuil 0,025, plus prudent puisque Holm peut l'imposer : 6 répétitions
  (puissance 0,86).

Les deux valeurs sont sous le plancher. **R = 10.** Le mandant n'a pas à être
consulté (R ≤ 20).

Coût attendu, d'après le passage de variance : environ 13 M de jetons par
trajectoire A·Q+, 10 M pour A·Q−, 17 M pour B·Q+, soit environ 400 M de jetons
pour les 30 trajectoires (360 sessions).

Ces chiffres préalables ne sont pas des résultats : leur signe (E₁ < 0) ne
modifie ni les hypothèses, ni les tests, ni la lecture fixée d'avance.

## Conduite

- `bench pilot-conduct --provider claude-cli --live --mode live`, depuis une
  copie de travail figée au commit fixé plus haut. L'isolation (T78), la
  reprise (T79) et la calibration (T77) restent en vigueur.
- Les sessions interrompues par un redémarrage du conteneur sont rejouées, et
  seule la session persistée est comptée. Le nombre de reprises est rapporté.
- Aucune répétition n'est écartée après coup. Toute déviation à ce document
  est rapportée avec les résultats.

## Ce qu'il faut construire avant (chantier du banc)

L'ADR-024 est accepté et fixe quatre tâches. L'expérience ne démarre que
lorsque `bench resume` les prouve à HEAD :

| Tâche | Objet |
|---|---|
| T82 | Démarrer une trajectoire à P13 depuis l'archive gelée de la base de son bras, identifiée par son empreinte |
| T83 | Modules de fond : documentation, opérations isolées du cœur, mise en œuvre de référence, flux gelés et note de fond à chaque période |
| T84 | Bases Q+ et Q− : construction de Q+, dérivation mécanique et déterministe de Q−, preuve d'équivalence, mesures de taille et de qualité |
| T85 | Cellules (base × consigne), prompts identiques à ceux de l'expérience 1, rapport par cellule, E₁ et E₂ avec Holm, coût par feature |

La base Q+ (environ 40 000 lignes) est écrite par des agents de ce chantier,
à partir de la documentation, et jamais par le modèle candidat. C'est le
poste le plus long et le principal risque. Si la calibration de P12 ou du
fond échoue, c'est la base qui est corrigée avant tout pilote, jamais la
source.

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
- **Fond isolé.** Les tickets ne touchent jamais les modules de fond. Le
  fond mesure le coût de naviguer dans une grosse base, pas celui de modifier
  du code entremêlé.
- **Un seul niveau de taille.** L'expérience ne situe pas le point de
  bascule, s'il existe. Elle dit seulement si, à 40 000 lignes, on est
  au-delà.

## Décisions du mandant (04/11/2026)

1. **Trois cellules** : A·Q+, A·Q− et B·Q+. B·Q− n'est pas retenue.
2. **Base d'environ 40 000 lignes**, avec modules de fond.
3. **ADR-024 ouvert et chantier lancé** en autonomie.
4. **Q− garde les commentaires de Q+** (« Garde les oui »). Q+ compte
   38 056 lignes, dont 18 925 de code, 15 734 de commentaires et 4 128
   vides. Retirer les commentaires aurait ramené Q− à environ 21 000 lignes :
   H1 aurait mesuré à la fois la structure et la taille, et Q− n'aurait pas
   atteint les 36 000 lignes exigées par T84.A4. Q− diffère donc de Q+ par
   l'absence de tests et la fusion des fichiers d'un même domaine.

## Historique

- 04/11/2026 : projet (be08ae4). Un bras à prompt minimal a été ajouté puis
  retiré (387d37b, 28d3826) : le mandant visait le bras A. Le coût par feature
  a été ajouté aux critères secondaires (ac8c418).
- 04/11/2026 : décisions du mandant et ADR-024. Les modules de fond sont
  isolés du cœur, alors que le projet prévoyait que des tickets les touchent
  par effet de bord. Ils sont documentés dans `docs/modules/` plutôt que dans
  `docs/spec.md` et `docs/api.md`.
- 04/11/2026 : le mandant décide que Q− garde les commentaires (décision 4 ;
  ADR-024, décision 4, mise à jour en conséquence).
- 05/11/2026 : passages court et de variance faits ; R = 10 par la règle ;
  texte figé au commit de code f43d67c.
