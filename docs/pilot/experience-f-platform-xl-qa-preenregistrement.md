# Expérience F-PLATFORM-XL-QA — pré-enregistrement

    statut : PROJET — conception arrêtée par le mandant le 09/11/2026
             (« J'accepte l'ADR-026, lance ») ; ADR-026 accepté. Sera figé
             avant la première session de l'expérience, une fois R fixé.
    rédigé le : 09/11/2026, à la demande du mandant (« Lance la même
             expérience QA sur la base XL »)
    suite de : experience-f-platform-xl-resultats.md (expérience XL) et
             experience-f-platform-qa-resultats.md (expérience QA)
    code : à fixer au gel (T88 et T89 prouvées à HEAD)
    R : à fixer (voir « Taille »)

## Pourquoi cette expérience

L'expérience XL a donné deux résultats :
- sur une base de 40 000 lignes, la base monolithique et sans tests (Q−)
  coûte 30 % de moins que la base modulaire et testée (Q+), à consigne égale ;
- la consigne ATDD + SOLID y coûte 34 % de plus, contre 115 % sur le petit
  projet.

Mais dans cette expérience, chaque livraison était acceptée telle quelle. À
P24, il restait 12 à 14 régressions en moyenne dans chaque cellule. Le
raccourci pris sur Q− n'était donc jamais payé.

L'expérience QA a montré, sur le petit projet, que la porte de QA fait payer
les corrections : +44 % pour le bras A, +17 % pour le bras B. Sur la grosse
base, les tests de Q+ et la discipline de B pourraient éviter davantage de
corrections.

Cette expérience refait l'expérience XL à l'identique, avec la porte de QA
de l'ADR-025.

## Questions

- **Q1 (qualité héritée sous QA).** Quand il faut livrer vert, l'avantage de
  coût de la base Q− sur Q+ diminue-t-il, voire s'inverse-t-il ?
- **Q2 (discipline à l'échelle sous QA).** Quand il faut livrer vert, le
  surcoût de la consigne ATDD + SOLID sur la grosse base diminue-t-il ?

## Dispositif

Identique à l'expérience XL :
- trois cellules, de P13 à P24 :
  - A·Q+ : consigne naturelle, base Q+ ;
  - A·Q− : consigne naturelle, base Q− ;
  - B·Q+ : consigne ATDD + SOLID, base Q+ ;
- bases gelées `q-plus.tar` (5446fed6…) et `q-minus.tar` (3c3a48fa…), vertes
  à P12 sur chaque clause active ;
- modules de fond et flux de fond gelés (T83) ;
- prompts identiques octet pour octet à ceux de F-PLATFORM ;
- Sonnet 5.5, effort medium, `claude -p` sans historique, isolation T78.

S'y ajoute la porte de QA de l'ADR-025, comme dans l'expérience QA :
- rapport avec clauses et reproductions, flux de fond compris ;
- session de correction neuve ;
- pas de plafond sur le nombre de corrections ;
- note de contrôle sur une graine jamais montrée.

Les trois cellules d'une même répétition partagent la graine de QA et la
graine de contrôle. Chaque session reçoit un dossier temporaire propre, vidé
après elle (T89).

## Critères principaux

Coût d'une période : coût de livraison verte, soit le total des jetons de la
livraison et de toutes ses corrections, sur P13–P24.

**H1 — la qualité héritée paie-t-elle sous QA ?**
E₁ᴽ = ln(coût A·Q− / coût A·Q+), apparié par répétition. Il est comparé aux 10
valeurs de E₁ de l'expérience XL (moyenne −0,358), lues dans
`experience-reel-2026-11-06-f-platform-xl.json`. Si la QA fait payer à Q− ses
raccourcis, E₁ᴽ est plus grand que E₁. Test : t de Welch, bilatéral.

**H2 — la discipline paie-t-elle à l'échelle sous QA ?**
E₂ᴽ = ln(coût B·Q+ / coût A·Q+), par répétition. Il est comparé aux 10 valeurs
de E₂ de l'expérience XL (moyenne 0,290). Si les tests de B lui épargnent des
corrections que A paie, E₂ᴽ est plus petit que E₂. Test : t de Welch,
bilatéral.

Les deux tests sont corrigés par Holm (α global = 0,05). On donne l'IC à 95 %
de chaque effet et de chaque différence, et, en contrôle, le rééchantillonnage
de T33.

Lecture fixée d'avance :
- **E₁ᴽ significativement plus grand que E₁** : la QA réduit l'avantage de la
  base sans qualité. Si en plus **E₁ᴽ > 0** (IC entièrement au-dessus de 0), la
  base de qualité devient la moins chère.
- **E₂ᴽ significativement plus petit que E₂** : la QA réduit le surcoût de la
  discipline à l'échelle. Si en plus **E₂ᴽ < 0**, la discipline devient la
  moins chère.
- **H1 et H2 non rejetées** : la porte de QA ne change pas le verdict de
  l'expérience XL.

## Critères secondaires (descriptifs)

Par cellule et par période :
- coût de livraison verte et coût de la seule livraison ;
- nombre de tours, part du coût passée en corrections ;
- clauses rouges à la livraison, dont les régressions ;
- note de contrôle (graine non montrée) et écart avec la porte ;
- note de fond ;
- coût par clause du ticket, pente de ln(jetons par clause) ;
- comparaison ticket par ticket avec l'expérience XL ;
- coût au tarif annoncé par `claude -p` ;
- qualité du code à P24 ;
- périodes ayant demandé le plus de tours, et ce qui bloquait.

## Taille

Avant l'expérience, deux passages qui n'entrent pas dans l'analyse :
1. un **passage court** (1 répétition par cellule) ;
2. un **passage de variance** (3 répétitions par cellule).

R est ensuite fixé par la règle suivante, appliquée avant la première session
de l'expérience :
- R est la plus petite valeur qui donne 80 % de puissance pour détecter un
  écart de ln(1,15) sur E₁ᴽ et sur E₂ᴽ, avec les écarts-types observés et
  ceux de l'expérience XL, comme dans l'expérience QA (seuil 0,05, et pour
  information seuil 0,025) ;
- **avec au minimum R = 10** ;
- si la règle demande plus de 20 répétitions, le mandant est consulté.

Ordre de grandeur : l'expérience XL a coûté 400 M de jetons. Avec la porte,
il faut compter 1,2 à 1,6 fois plus, soit 500 à 650 M pour R = 10, plus
environ 150 M pour les deux passages, sur le forfait du mandant.

## Conduite

- `bench pilot-conduct --provider claude-cli --live --mode live`, depuis une
  copie de travail figée au commit fixé au gel. L'isolation (T78), la reprise
  (T79) et la calibration (T77) restent en vigueur.
- Un tour interrompu par un redémarrage du conteneur est rejoué, et seul le
  tour persisté est compté. Le nombre de reprises est rapporté.
- Au-delà de 10 corrections pour une période, l'orchestrateur prévient le
  mandant, sans arrêter la trajectoire.
- Aucune répétition n'est écartée après coup. Toute déviation est rapportée.

## Limites connues d'avance

- **Défaut de sortie du candidat.** Dans l'expérience QA, des sorties
  standard tronquées au hasard ont provoqué de longues boucles de
  correction. C'est un comportement du candidat, mesuré tel quel. Sans
  plafond, une boucle peut coûter cher.
- **Isolation.** L'arrêt de `pilot-conduct` du 07/11 laisse soupçonner que le
  candidat peut atteindre le processus du banc. Ce point n'est pas traité ici.
- **QA parfaite et séquences du banc montrées.** Mêmes limites que
  l'expérience QA.
- **Comparaison à une autre campagne.** H1 et H2 comparent cette campagne à
  l'expérience XL, conduite trois jours plus tôt avec le même modèle et les
  mêmes bases. Une dérive du modèle entre les deux campagnes ne serait pas
  distinguable de l'effet de la QA.

## Historique

- 09/11/2026 : projet, d'après la demande du mandant et l'ADR-026 accepté.
