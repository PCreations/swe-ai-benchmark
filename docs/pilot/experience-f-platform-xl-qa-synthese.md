# Expérience F-PLATFORM-XL-QA — le rapport en langage simple

    rédigé le 13/11/2026 à la demande du mandant
    rapport technique : experience-f-platform-xl-qa-resultats.md
    données : experience-reel-2026-11-12-f-platform-xl-qa.json

## En une phrase

Même quand on oblige l'agent à livrer du code juste à chaque étape, **reprendre
une base « propre » (bien découpée et testée) lui coûte plus cher que reprendre
une base « sale »**. Lui demander de travailler avec méthode (tests d'abord,
principes SOLID) lui coûte toujours environ **un tiers de plus**. Le contrôle
qualité, lui, coûte peu et rend le code juste.

## La question posée

On voulait savoir si deux choses réputées « payantes à long terme » font
vraiment économiser du travail à un agent de code (Claude Sonnet 5.5) :

1. **Hériter d'une base de bonne qualité.** Un agent qui reprend un code bien
   découpé et couvert de tests travaille-t-il pour moins cher qu'un agent qui
   reprend le même logiciel, écrit en gros fichiers et sans aucun test ?
2. **Travailler avec méthode.** Si on demande à l'agent d'écrire les tests
   d'abord et de respecter les principes SOLID, cette discipline se paie-t-elle
   en économies sur la durée ?

« Moins cher » veut dire ici : moins de jetons consommés, c'est-à-dire moins
de texte lu et écrit par le modèle. C'est ce qui se facture.

## Pourquoi refaire l'expérience

Une première expérience sur la même grosse base (l'expérience XL) avait donné
deux résultats contre-intuitifs :

- la base « sale » coûtait **30 % de moins** que la base « propre » ;
- la méthode coûtait **34 % de plus** que de laisser l'agent faire.

Mais dans cette expérience, on acceptait chaque livraison telle quelle, même
fausse. À la fin, il restait en moyenne une douzaine de fonctionnalités
cassées dans chaque groupe. On pouvait donc penser que la base « sale » était
moins chère parce que l'agent y prenait des raccourcis qu'on ne lui faisait
jamais payer.

Cette fois, on a ajouté une **porte de contrôle qualité** : après chaque
livraison, des tests automatiques vérifient tout ce qui est demandé, y compris
les fonctions plus anciennes. Si quelque chose est faux, l'agent reçoit le
rapport d'erreurs et doit corriger, autant de fois que nécessaire, jusqu'à ce
que tout soit vert. Les raccourcis se paient donc désormais en corrections.

## Comment l'expérience s'est déroulée

- **Le logiciel :** une plateforme de gestion de clubs (adhérents, réservations,
  factures, imports…) d'environ 40 000 lignes, déjà construite jusqu'à l'étape
  12.
- **Le travail demandé :** 12 nouvelles demandes de fonctionnalités, les
  étapes 13 à 24, livrées une à une.
- **Trois groupes comparés :**
  - **A·Q+ :** l'agent travaille librement, sur la base propre ;
  - **A·Q− :** l'agent travaille librement, sur la base sale (même
    comportement, mais en gros fichiers et sans tests) ;
  - **B·Q+ :** l'agent doit suivre la méthode (tests d'abord, SOLID), sur la
    base propre.
- **Répétitions :** chaque groupe a été rejoué 10 fois, parce que l'agent ne
  fait jamais exactement la même chose. Cela fait 360 livraisons en tout, plus
  96 corrections.
- **Contrôle final :** à la fin, on vérifie le code avec une deuxième série de
  tests, que l'agent n'a jamais vue. Cela permet de s'assurer que la porte a
  vraiment rendu le code juste.

Toutes les règles d'analyse ont été écrites et figées **avant** de lancer
l'expérience. On ne peut donc pas avoir ajusté la méthode pour obtenir un
résultat.

## Les résultats

### 1. La base « sale » reste moins chère

| | coût moyen pour les 12 étapes |
|---|---|
| base propre (A·Q+) | 14,3 millions de jetons |
| base sale (A·Q−) | 10,6 millions de jetons |

Sur la base sale, l'agent dépense **26 % de moins**, et c'est le cas dans les
10 répétitions sur 10. Avant la porte de contrôle, l'écart était de 30 %. La
porte rapproche donc un peu les deux bases, mais l'écart restant est trop
petit pour être distingué du hasard.

Ce qu'on attendait, c'est que la base sale casse plus souvent et que l'agent
paie des corrections. **Ce n'est pas le cas.** Sur la base sale, l'agent casse
même un peu moins de fonctions anciennes : 8,5 régressions en 12 étapes, contre
12,8 sur la base propre.

L'avantage de la base sale se retrouve **sur chacune des 12 étapes**, et il
atteint 30 à 41 % sur les étapes les plus lourdes.

### 2. La méthode coûte toujours un tiers de plus

| | coût moyen pour les 12 étapes |
|---|---|
| agent libre (A·Q+) | 14,3 millions de jetons |
| agent avec méthode (B·Q+) | 19,8 millions de jetons |

Avec la méthode, l'agent dépense **38 % de plus** (34 % avant la porte). On
espérait que ses tests écrits d'abord lui évitent des corrections. **Ce n'est
pas le cas** : il fait autant d'allers-retours de correction que l'agent libre.
Ses livraisons sont simplement plus chères, parce qu'il écrit environ
100 tests de plus.

### 3. Le contrôle qualité coûte peu et fonctionne

- La porte n'ajoute que **9 à 15 %** au coût total. Les corrections
  représentent environ 10 % des jetons. Sur le petit projet de l'expérience
  QA, elles en représentaient 30 %.
- La façon de livrer ne change pas : la première livraison coûte exactement
  autant qu'avant. Tout le surcoût vient des corrections.
- **Le code devient juste.** Au contrôle final, sur des tests que l'agent n'a
  jamais vus, **29 parcours sur 30 réussissent les 79 vérifications.** Sans
  porte, ils en réussissaient 63 à 66.
- Les corrections sont rapides : jamais plus de 3 tentatives pour une même
  étape.
- Le surcoût se concentre sur trois étapes, surtout l'étape 21, qui coûte deux
  fois plus. L'agent y oublie presque toujours la même règle : un import
  envoyé deux fois ne doit pas être traité deux fois. Sans porte, cette erreur
  passait inaperçue.

### 4. La forme du code ne bouge pas

La porte change la justesse du code, pas sa forme. Taille des fichiers,
complexité, couverture de tests : tout est identique à l'expérience sans porte.
Sur la base sale, l'agent ne se met pas à écrire des tests pour se protéger. Il
corrige ce qui est signalé, sans remettre la base en état.

## Ce qu'on peut en conclure

1. **Pour un agent comme celui-ci, une base « propre » n'est pas moins chère à
   faire évoluer. Elle l'est même nettement plus.** La raison la plus probable :
   l'agent lit et parcourt plus de fichiers, et il fait tourner ou entretient
   les tests existants. Le dispositif ne permet pas de le prouver, mais c'est
   cohérent avec le nombre d'actions par session, plus élevé sur la base
   propre.
2. **Imposer une méthode de développement à l'agent coûte environ un tiers de
   plus, sans gain mesurable en justesse ni en corrections évitées.** Son seul
   effet visible est une base mieux testée.
3. **Ce qui rend le code juste, c'est le contrôle automatique à la livraison,
   pas la qualité de la base ni la méthode.** Pour 9 à 15 % de coût en plus, on
   passe d'environ 80 % de fonctionnalités justes à presque 100 %.
4. Autrement dit, **le meilleur investissement mesuré ici est une bonne suite
   de tests de recette avec renvoi automatique des erreurs**, plutôt que des
   consignes de méthode données à l'agent.

## Les limites à garder en tête

- **Un seul modèle, un seul logiciel.** Ces résultats valent pour Claude
  Sonnet 5.5 sur cette plateforme. Un autre modèle, ou un code très différent,
  pourrait se comporter autrement.
- **Une fenêtre de 12 étapes.** Sur une durée bien plus longue, une base sale
  pourrait finir par devenir ingérable. Rien ne l'annonce ici, mais on ne l'a
  pas mesuré.
- **Une porte parfaite.** Ici, les tests de contrôle savent exactement ce qui
  est attendu. Dans la vraie vie, une suite de tests a des trous.
- **Une comparaison entre deux campagnes.** L'expérience sans porte a été
  faite six jours plus tôt. Si le modèle a changé entre-temps, on ne pourrait
  pas le distinguer d'un effet de la porte. Les écarts étant faibles, cela ne
  change pas la conclusion.
- **Seul le coût en jetons est mesuré.** Le temps humain de relecture ou de
  maintenance d'une base sale n'entre pas dans le calcul.

## Coulisses : ce qu'il a fallu pour obtenir ces chiffres

- **Coût :** environ 450 millions de jetons pour l'expérience, soit environ
  215 $ au tarif annoncé, sur votre forfait.
- **Une campagne perdue :** une première campagne, presque terminée (26 parcours
  sur 30), a été perdue quand l'environnement de calcul a été remplacé. Ses
  résultats n'avaient jamais été regardés. Elle a été relancée à l'identique,
  avec une sauvegarde automatique toutes les 30 minutes.
- **Deux interruptions** de la campagne relancée ont été rattrapées
  automatiquement, sans perte de données.
- Le réglage de la campagne a dû être reconstitué après la perte de
  l'environnement. Il est équivalent à l'original, mais on ne peut pas le
  vérifier à l'identique.
