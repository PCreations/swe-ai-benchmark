# Expérience F-PLATFORM-XL-QA — résultats

    campagne : f-platform-xl-qa-exp2 (base bench_f_platform_xl_qa_exp2), du
               11/11/2026 11:49 au 12/11/2026 15:47 UTC
    code : claude/gallant-fermi-51jlsx @ 39a6a48 (copie de travail figée)
    pré-enregistrement : experience-f-platform-xl-qa-preenregistrement.md,
               figé au commit e188831 avant la première session
    données : experience-reel-2026-11-12-f-platform-xl-qa.json (360 périodes
               livrées vertes, 30 trajectoires)

## En bref

- **H1 (la qualité héritée paie-t-elle sous QA ?) : non rejetée.** Sous la
  porte de QA, la base sans qualité (Q−) reste nettement moins chère :
  E₁ᴽ = −0,299, soit un rapport de 0,74 (IC 95 % [0,70 ; 0,79]), 10
  répétitions sur 10. Sans la porte, l'écart était de −0,358 (rapport 0,70).
  La différence (+0,060, IC 95 % [−0,021 ; 0,141], p Holm = 0,28) va dans le
  sens de l'hypothèse, mais elle est faible et non significative.
- **H2 (la discipline paie-t-elle à l'échelle sous QA ?) : non rejetée.** La
  consigne ATDD + SOLID coûte toujours environ 38 % de plus : E₂ᴽ = 0,320,
  rapport 1,38 (IC 95 % [1,23 ; 1,54]), contre 0,290 sans la porte. La
  différence (+0,030, IC 95 % [−0,103 ; 0,163], p Holm = 0,64) est nulle en
  pratique, et de signe contraire à l'hypothèse.
- Lecture fixée d'avance : **la porte de QA ne change pas le verdict de
  l'expérience XL.** Q− reste la moins chère, et la discipline garde son
  surcoût.
- **Sur la grosse base, la QA coûte peu et rend le code juste.** Les
  corrections représentent 9 à 12 % des jetons, contre 30 % pour le bras A du
  petit projet. Le coût total augmente de 9 % (A·Q+) à 15 % (A·Q−) par rapport
  à l'expérience XL. En échange, à P24, 29 trajectoires sur 30 satisfont les
  79 clauses de la note de contrôle, sur une graine jamais montrée, contre 63
  à 66 sans la porte.

## Conduite

- 3 cellules × 10 répétitions × 12 périodes (P13 à P24) = 360 périodes, toutes
  livrées vertes, plus 96 tours de correction. Sessions `claude -p`
  (Sonnet 5.5, effort medium), candidat isolé (T78). Bases gelées
  `q-plus.tar` (5446fed6…) et `q-minus.tar` (3c3a48fa…), empreintes vérifiées
  au lancement.
- R = 10, fixé avant la première session par la règle pré-enregistrée. Le
  passage de variance demandait 6 répétitions, sous le plancher de 10.
- Environ 447 M de jetons en tout ; au tarif annoncé par `claude -p`, environ
  215 $ (69 $ pour A·Q+, 56 $ pour A·Q−, 89 $ pour B·Q+).
- Aucune période n'a dépassé 3 tours. L'alerte à 10 corrections n'a jamais
  été déclenchée.

### Déviations et incidents

- **Première campagne perdue.** Une première campagne, `f-platform-xl-qa-exp`,
  a été lancée le 10/11 à 13:15. Le 11/11 à 10:36, le conteneur a été remplacé
  par un conteneur neuf : la base Postgres et le stockage S3 locaux ont été
  perdus, avec 26 trajectoires terminées sur 30. Ses résultats n'avaient
  jamais été lus, seulement son avancement. Le mandant a choisi de relancer à
  l'identique, avec une sauvegarde de la base toutes les 30 min sur la branche
  `claude/gallant-fermi-51jlsx-data`. Seule la seconde campagne est analysée.
- **Manifeste reconstitué.** Le manifeste de campagne n'était pas versionné et
  a été perdu avec le conteneur. Il a été reconstitué à partir de la suite
  T88, des archives des expériences précédentes et des empreintes des bases :
  mêmes cellules, même consigne B, même modèle et même effort, mêmes périodes,
  même R, porte de QA. Il est recopié tel quel dans l'archive JSON.
- **Deux reprises.** Deux redémarrages de session ont tué la campagne, le
  12/11 à 00:39 (A·Q− répétition 6, P20) et à 13:35 (B·Q+ répétition 9, P15).
  La reprise du banc (T79) a rejoué la session en cours, et seuls les tours
  persistés sont comptés. Plus tôt, trois redémarrages avaient touché la
  campagne perdue.
- Aucune répétition écartée.

## Critères principaux

Coût d'une trajectoire : jetons de toutes les livraisons et corrections, de
P13 à P24.

| rép. | jetons A·Q+ | jetons A·Q− | jetons B·Q+ | E₁ᴽ | E₂ᴽ |
|---|---|---|---|---|---|
| 1 | 14 804 705 | 11 344 374 | 19 624 425 | −0,266 | 0,282 |
| 2 | 12 901 851 | 11 487 966 | 15 609 139 | −0,116 | 0,190 |
| 3 | 13 513 948 | 10 057 677 | 22 772 543 | −0,295 | 0,522 |
| 4 | 14 147 819 | 11 203 957 | 20 687 779 | −0,233 | 0,380 |
| 5 | 15 075 307 | 11 336 545 | 19 886 925 | −0,285 | 0,277 |
| 6 | 15 450 464 | 10 795 144 | 18 131 784 | −0,359 | 0,160 |
| 7 | 13 993 904 | 10 014 687 | 20 777 216 | −0,335 | 0,395 |
| 8 | 13 389 890 | 9 955 122 | 24 885 261 | −0,296 | 0,620 |
| 9 | 15 983 633 | 10 184 511 | 17 944 349 | −0,451 | 0,116 |
| 10 | 13 869 445 | 9 769 969 | 17 896 298 | −0,350 | 0,255 |

### H1 — qualité héritée sous QA

E₁ᴽ = ln(coût A·Q− / coût A·Q+), apparié par répétition.

- E₁ᴽ : moyenne **−0,299** (écart-type 0,088), IC 95 % [−0,362 ; −0,236]. En
  rapport : 0,74 [0,70 ; 0,79]. Négatif dans les 10 répétitions.
- Comparaison à E₁ de l'expérience XL (−0,358, écart-type 0,084, n = 10) :
  différence **+0,060**, IC 95 % [−0,021 ; 0,141], t de Welch = 1,55
  (ddl 18,0), p = 0,138, **p Holm = 0,275**. Non rejetée.
- Contrôle par permutation (20 000 tirages) : p = 0,136.

### H2 — discipline à l'échelle sous QA

E₂ᴽ = ln(coût B·Q+ / coût A·Q+), par répétition.

- E₂ᴽ : moyenne **0,320** (écart-type 0,160), IC 95 % [0,205 ; 0,434]. En
  rapport : 1,38 [1,23 ; 1,54]. Positif dans les 10 répétitions.
- Comparaison à E₂ de l'expérience XL (0,290, écart-type 0,117, n = 10) :
  différence **+0,030**, IC 95 % [−0,103 ; 0,163], t de Welch = 0,48
  (ddl 16,5), p = 0,639, **p Holm = 0,639**. Non rejetée.
- Contrôle par permutation (20 000 tirages) : p = 0,640.

### Lecture fixée d'avance

Ni H1 ni H2 n'est rejetée : **la porte de QA ne change pas le verdict de
l'expérience XL.** Même quand chaque livraison doit être verte, l'agent qui
reprend la base monolithique et sans tests coûte un quart de moins que celui
qui reprend la base modulaire et testée. La consigne ATDD + SOLID coûte
toujours environ un tiers de plus.

Au seuil 0,05, la puissance prévue pour un écart de ln(1,15) était d'au moins
80 % pour chaque hypothèse. Au seuil 0,025 que Holm peut imposer, elle était
un peu en dessous pour H2. Un effet de la taille prévue sur E₂ était donc
probablement détectable. L'IC de la différence pour H1, [−0,021 ; 0,141],
n'exclut pas un effet de la taille prévue (0,140) ; il exclut seulement un
effet plus grand.

## Critères secondaires (descriptifs)

Moyennes par trajectoire (P13 à P24, 10 répétitions par cellule) :

| | A·Q+ | A·Q− | B·Q+ |
|---|---|---|---|
| coût de livraison verte | 14,31 M | 10,61 M | 19,82 M |
| coût des seules livraisons | 12,94 M | 9,35 M | 17,91 M |
| part du coût en corrections | 9,6 % | 11,9 % | 9,4 % |
| tours (12 livraisons + corrections) | 15,3 | 14,9 | 15,4 |
| clauses rouges à la livraison (cumul) | 18,1 | 16,2 | 14,3 |
| dont régressions | 12,8 | 8,5 | 12,0 |
| note de contrôle à P24 | 79/79 (9 sur 10), 78/79 (1) | 79/79 (10 sur 10) | 79/79 (10 sur 10) |
| note de fond | 1 partout | 1 partout | 1 partout |
| pente moyenne de ln(jetons par clause) | −0,012 | −0,015 | −0,008 |
| coût au tarif annoncé | 6,93 $ | 5,63 $ | 8,91 $ |

Comparaison avec l'expérience XL (sans porte), en coût moyen par
trajectoire :

| | XL | XL-QA | écart |
|---|---|---|---|
| A·Q+ | 13,17 M | 14,31 M | +8,7 % |
| A·Q− | 9,20 M | 10,61 M | +15,4 % |
| B·Q+ | 17,64 M | 19,82 M | +12,4 % |

Ce que l'on peut en lire, à titre descriptif :

- **La QA fait bien payer Q− un peu plus**, de 15 % contre 9 % pour A·Q+.
  C'est la seule trace du mécanisme visé par H1. Elle reste trop petite pour
  effacer l'avantage de Q−, qui coûte un quart de moins à la livraison
  elle-même.
- **Q− ne produit pas plus de régressions** : 8,5 par trajectoire, contre 12,8
  pour A·Q+ et 12,0 pour B·Q+. Elle a même un peu moins de clauses rouges à la
  livraison que A·Q+. L'hypothèse selon laquelle une base sans tests casserait
  davantage ne se vérifie pas ici.
- **La discipline ne fait pas économiser de corrections** : B·Q+ a autant de
  tours que A·Q+ et une part de correction identique (9,4 % contre 9,6 %). Ses
  tests écrits d'abord réduisent un peu les clauses rouges (14,3 contre 18,1),
  mais pas les régressions (12,0 contre 12,8).
- **La QA rend le code juste pour un coût modéré.** Sans la porte, il restait
  à P24 de 63 à 66 clauses satisfaites sur 79 et de 12 à 14 régressions. Avec
  la porte, 29 trajectoires sur 30 satisfont les 79 clauses de la note de
  contrôle, sur une graine différente de celle de la porte. La seule
  exception (A·Q+, répétition 10) laisse une régression. La porte et le
  contrôle sont donc presque toujours d'accord.
- **Les corrections sont courtes.** Aucune période n'a demandé plus de 3
  tours. Les deux périodes à 3 tours sont A·Q− répétition 4 en P15 et B·Q+
  répétition 3 en P23. Les 96 corrections se concentrent sur trois périodes :
  P21 (27), P14 (23) et P23 (18). P14 est la période où les régressions
  apparaissent dans l'expérience XL. On n'a pas vu ici les longues boucles de
  correction de l'expérience QA, causées par des sorties tronquées.
- **Pas de dérive du coût par clause** : les pentes de ln(jetons par clause)
  sont toutes proches de zéro.

### Comparaison ticket par ticket avec l'expérience XL

*Produit le 13/11/2026 à la demande du mandant.* Coût moyen de livraison
verte par période, en M de jetons (10 répétitions). QA/XL est le rapport entre
les deux campagnes.

| période | clauses | A·Q+ XL | A·Q+ QA | QA/XL | A·Q− XL | A·Q− QA | QA/XL | B·Q+ XL | B·Q+ QA | QA/XL | Q−/Q+ XL | Q−/Q+ QA | B/A XL | B/A QA |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| P13 | 3 | 0,90 | 0,91 | 1,01 | 0,85 | 0,76 | 0,89 | 1,03 | 1,19 | 1,15 | 0,94 | 0,83 | 1,15 | 1,31 |
| P14 | 6 | 1,36 | 1,53 | 1,12 | 0,85 | 1,05 | 1,23 | 1,87 | 1,93 | 1,04 | 0,62 | 0,69 | 1,37 | 1,27 |
| P15 | 6 | 1,21 | 1,21 | 1,00 | 0,87 | 0,88 | 1,02 | 1,55 | 1,64 | 1,06 | 0,71 | 0,73 | 1,27 | 1,35 |
| P16 | 3 | 0,74 | 0,76 | 1,02 | 0,55 | 0,70 | 1,26 | 1,02 | 1,07 | 1,05 | 0,74 | 0,92 | 1,37 | 1,41 |
| P17 | 4 | 1,24 | 1,25 | 1,01 | 0,89 | 0,94 | 1,06 | 1,75 | 1,77 | 1,01 | 0,71 | 0,75 | 1,40 | 1,41 |
| P18 | 3 | 1,45 | 1,52 | 1,05 | 0,86 | 0,99 | 1,15 | 1,91 | 2,00 | 1,04 | 0,59 | 0,65 | 1,32 | 1,32 |
| P19 | 3 | 0,69 | 0,66 | 0,96 | 0,53 | 0,58 | 1,09 | 0,90 | 0,92 | 1,02 | 0,77 | 0,88 | 1,30 | 1,39 |
| P20 | 4 | 1,61 | 1,58 | 0,98 | 1,19 | 1,21 | 1,01 | 2,21 | 1,90 | 0,86 | 0,74 | 0,77 | 1,37 | 1,21 |
| P21 | 4 | 0,54 | 1,13 | 2,07 | 0,47 | 0,99 | 2,10 | 0,80 | 1,75 | 2,20 | 0,87 | 0,88 | 1,46 | 1,55 |
| P22 | 4 | 1,62 | 1,63 | 1,01 | 0,77 | 0,97 | 1,26 | 2,30 | 2,58 | 1,12 | 0,47 | 0,59 | 1,42 | 1,58 |
| P23 | 5 | 1,40 | 1,65 | 1,18 | 0,97 | 1,14 | 1,18 | 1,86 | 2,55 | 1,37 | 0,69 | 0,69 | 1,33 | 1,54 |
| P24 | 4 | 0,39 | 0,48 | 1,24 | 0,40 | 0,41 | 1,04 | 0,45 | 0,53 | 1,18 | 1,02 | 0,85 | 1,16 | 1,10 |

- **La porte ne change pas la façon de livrer.** Si l'on ne compte que la
  livraison, sans les corrections, le coût par trajectoire est le même que
  dans l'expérience XL : 0,98 fois pour A·Q+, 1,02 pour A·Q− et B·Q+. Tout le
  surcoût de la QA vient des corrections.
- **Le surcoût se concentre sur trois tickets.**
  - **P21 coûte deux fois plus dans les trois cellules** (2,07 à 2,20). Dans
    l'expérience XL, c'était l'un des tickets les moins chers. La clause bloquante est
    presque toujours P21.R2 (idempotence de l'import sous rejeux), rouge à la
    livraison dans 18 trajectoires sur 30 : sans porte, elle restait fausse
    sans rien coûter.
  - **P14 et P23** suivent. En P14, les clauses rouges sont une régression
    (P9.R1, fuseau du site) et deux clauses du ticket lui-même (P14.R3 et
    P14.R6, contenu des factures et rapprochement du portefeuille). En P23,
    c'est surtout une régression de P18.R1 (effacement d'un membre).
  - Les autres tickets coûtent à peu près comme dans l'expérience XL (rapport
    entre 0,96 et 1,26).
- **L'avantage de Q− tient ticket par ticket.** Q−/Q+ reste sous 1 sur 11
  tickets sur 12 dans l'expérience XL, et sur 12 sur 12 avec la porte. Sur les
  tickets les plus chers, P14, P18 et P22, Q− coûte toujours de 30 à 41 % de
  moins.
- **Le surcoût de B tient lui aussi ticket par ticket.** B/A se situe entre
  1,10 et 1,58 avec la porte, contre 1,15 à 1,46 sans. Il monte surtout sur
  P22 et P23. Ce n'est pas un effet des corrections, dont la part est même un
  peu plus faible pour B sur P23 (12 % contre 15 %). Ce sont les livraisons
  elles-mêmes de B qui y coûtent plus cher : 2,49 M contre 1,63 M sur P22,
  2,24 M contre 1,37 M sur P23.

### Qualité du code à P24

*Produit le 13/11/2026 à la demande du mandant.* Mesures du banc au commit
noté de P24, moyennes sur les 10 répétitions, comparées à l'expérience XL et
à la base de départ.

| mesure | base Q+ | A·Q+ XL | A·Q+ QA | B·Q+ XL | B·Q+ QA | base Q− | A·Q− XL | A·Q− QA |
|---|---|---|---|---|---|---|---|---|
| taille moyenne de fichier (lignes) | 52,0 | 53,1 | 53,1 | 53,1 | 53,2 | 1 774,5 | 1 806 | 1 800 |
| complexité moyenne | 1,91 | 2,02 | 2,03 | 1,98 | 1,99 | — | 2,03 | 2,04 |
| taille moyenne de fonction | — | 6,46 | 6,46 | 6,38 | 6,38 | — | 6,47 | 6,48 |
| couverture | 0,999 | 0,995 | 0,995 | 0,998 | 0,997 | 0 | 0,08 | 0,06 |
| tests | 988 | 1 012 | 1 013 | 1 086 | 1 093 | 0 | 6,6 | 5,8 |
| duplication | — | 0,028 | 0,028 | 0,028 | 0,028 | — | 0,027 | 0,027 |

- **La QA ne change pas la forme du code.** Toutes les mesures sont égales à
  celles de l'expérience XL, au centième près. Sur Q+, A ajoute environ
  25 tests et B environ 105, comme sans la porte.
- **Sur Q−, les corrections ne font pas écrire de tests.** On compte de 0 à
  16 tests selon la répétition (moyenne 5,8 contre 6,6 sans la porte). Quatre
  répétitions n'en ont aucun, et la couverture reste sous 0,1. La porte
  corrige les clauses fautives, mais elle n'entraîne aucune remise en état de
  la base.
- Aucune mesure aberrante (0 test sur Q+, ou couverture nulle) n'apparaît
  ici, contrairement à l'expérience QA. La plus petite valeur sur Q+ est de
  1 008 tests, avec une couverture de 0,994.

## Limites

- **Comparaison entre deux campagnes.** H1 et H2 comparent cette campagne à
  l'expérience XL, conduite six jours plus tôt avec le même modèle et les
  mêmes bases. Une dérive du modèle entre les deux ne se distinguerait pas
  d'un effet de la QA. Comme les deux effets sont faibles, cette limite ne
  change pas la conclusion.
- **Manifeste reconstitué** (voir « Déviations ») : son contenu est
  équivalent à l'original, mais on ne peut pas le vérifier octet pour octet.
- **Isolation.** Le soupçon noté au pré-enregistrement, que le candidat
  puisse atteindre le processus du banc, n'a pas été traité. Rien dans cette
  campagne ne l'a confirmé.
- **QA parfaite et séquences du banc montrées.** Mêmes limites que
  l'expérience QA.
