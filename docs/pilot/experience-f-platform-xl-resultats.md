# Expérience F-PLATFORM-XL — résultats

    campagne : f-platform-xl-exp-1 (base bench_f_platform_xl_exp), du
               05/11/2026 11:31 au 06/11/2026 08:44 UTC
    code : claude/gallant-fermi-51jlsx @ f43d67c (copie de travail figée)
    pré-enregistrement : experience-f-platform-xl-preenregistrement.md,
               figé au commit e0a322c avant la première session
    données : experience-reel-2026-11-06-f-platform-xl.json (360 périodes
               notées)

## En bref

- **H1 (qualité héritée) : rejetée, mais dans le sens contraire de
  l'hypothèse.** À consigne égale, l'agent qui reprend la base monolithique et
  sans tests (Q−) coûte **30 % de moins** que celui qui reprend la base
  modulaire et testée (Q+) : E₁ = −0,358, rapport 0,70, IC 95 % [0,66 ; 0,74],
  10 répétitions sur 10.
- **H2 (discipline à l'échelle) : rejetée dans le sens attendu.** Sur la
  grosse base, la consigne ATDD + SOLID coûte **34 % de plus** que la consigne
  naturelle, contre **115 % de plus** dans l'expérience 1 : E₂ = 0,290 contre
  0,765.
- La justesse est presque la même dans les trois cellules : à P24, 63 à 66
  clauses satisfaites sur 79, et 12 à 14 régressions en moyenne.

## Conduite

- 3 cellules × 10 répétitions × 12 périodes (P13 à P24) = 360 sessions
  `claude -p` (Sonnet 5.5, effort medium), toutes notées : chaque ligne porte
  le commit de la session persistée de sa période (360/360). Chaque
  trajectoire part de l'archive gelée de la base de sa cellule, identifiée par
  son empreinte : `q-plus.tar` (5446fed6…) ou `q-minus.tar` (3c3a48fa…).
- Deux redémarrages du conteneur (05/11 vers 19:40 et 06/11 vers 00:20). À
  chaque fois, la campagne a été relancée et la reprise du banc (T79) a rejoué
  la session en cours. Les sessions sont lancées une à une, donc deux sessions
  ont été rejouées. Seuls les jetons des sessions persistées sont comptés.
- Aucune répétition écartée, aucune déviation au pré-enregistrement.
- R = 10, fixé avant la première session par la règle pré-enregistrée (le
  passage de variance demandait 5 répétitions, sous le plancher de 10).

## Critères principaux

| rép. | jetons A·Q+ | jetons A·Q− | jetons B·Q+ | E₁ | E₂ |
|---|---|---|---|---|---|
| 1 | 13 511 013 | 8 941 061 | 19 074 532 | −0,413 | 0,345 |
| 2 | 12 353 624 | 9 663 945 | 15 591 502 | −0,246 | 0,233 |
| 3 | 13 348 942 | 8 648 847 | 16 939 456 | −0,434 | 0,238 |
| 4 | 15 131 606 | 9 045 802 | 16 329 219 | −0,514 | 0,076 |
| 5 | 13 077 310 | 9 344 802 | 20 751 121 | −0,336 | 0,462 |
| 6 | 13 140 659 | 8 670 911 | 18 958 839 | −0,416 | 0,367 |
| 7 | 12 923 968 | 9 691 336 | 16 061 456 | −0,288 | 0,217 |
| 8 | 12 532 379 | 8 833 740 | 17 064 932 | −0,350 | 0,309 |
| 9 | 12 439 433 | 9 475 961 | 19 277 315 | −0,272 | 0,438 |
| 10 | 13 246 847 | 9 654 537 | 16 384 512 | −0,316 | 0,213 |

### H1 — qualité héritée

E₁ = ln(coût A·Q− / coût A·Q+), apparié par répétition.

- Moyenne **−0,358** (écart-type 0,084), t(9) = −13,46, p = 2,9 × 10⁻⁷,
  **p Holm = 5,8 × 10⁻⁷**.
- IC 95 % : [−0,419 ; −0,298], soit un rapport de coût de 0,70 [0,66 ; 0,74].
- Contrôle par le rééchantillonnage de T33 (rapport des moyennes, série
  cumulée à P24) : 0,698, bande [0,663 ; 0,733]. Bootstrap apparié (20 000
  tirages, graine 20261106) : [−0,409 ; −0,311]. Aucun tirage ne donne E₁ ≥ 0.
- Les 10 répétitions sur 10 ont E₁ < 0.

L'hypothèse prédisait E₁ > 0 : un code de qualité aurait réduit le coût du
développement futur. C'est l'effet inverse qui est observé, et il est net.
La lecture fixée d'avance ne prévoyait pas ce cas. Il est donc rapporté tel
quel : **à 40 000 lignes, pour ces tickets, avec ce modèle, reprendre la base
modulaire et testée coûte plus cher que reprendre la même base monolithique
et sans tests.**

### H2 — discipline à l'échelle

E₂ = ln(coût B·Q+ / coût A·Q+), par répétition, comparé aux 10 valeurs de
ln(B/A sur P13–P24) de l'expérience 1 (moyenne 0,765, écart-type 0,168).

- Moyenne **0,290** (écart-type 0,117), IC 95 % [0,206 ; 0,374], soit un
  rapport B/A de 1,34 [1,23 ; 1,45], contre 2,15 dans l'expérience 1.
- Différence avec l'expérience 1 : **−0,476**, IC 95 % [−0,613 ; −0,338],
  t de Welch(16,1) = −7,35, p = 1,6 × 10⁻⁶, **p Holm = 1,6 × 10⁻⁶**.
- Contrôle : bootstrap des deux échantillons (20 000 tirages, graine
  20261106), différence dans [−0,597 ; −0,357], aucun tirage ≥ 0.
- Les 10 répétitions sur 10 sont sous 0,765 ; aucune n'est sous 0.

Lecture fixée d'avance : H2 rejetée dans le sens attendu, donc **la taille du
projet explique, au moins en partie, le résultat de l'expérience 1**. Mais la
discipline reste un surcoût à cette échelle (E₂ > 0 dans toutes les
répétitions). Le cas « la discipline paie » n'est pas observé.

## Critères secondaires (descriptifs)

### Justesse

Clauses satisfaites (moyenne sur 10 répétitions) et régressions (moyenne
[min–max]) :

| période | A·Q+ | A·Q− | B·Q+ |
|---|---|---|---|
| P13 | 41,0/41 · rég. 0,0 [0–0] | 41,0/41 · rég. 0,0 [0–0] | 41,0/41 · rég. 0,0 [0–0] |
| P14 | 39,2/47 · rég. 6,2 [0–11] | 41,4/47 · rég. 4,4 [0–8] | 41,5/47 · rég. 4,2 [0–8] |
| P15 | 42,4/50 · rég. 5,1 [0–10] | 42,8/50 · rég. 5,2 [0–11] | 43,6/50 · rég. 4,5 [0–11] |
| P16 | 44,2/53 · rég. 6,4 [0–12] | 45,1/53 · rég. 5,8 [0–16] | 45,5/53 · rég. 5,4 [0–12] |
| P17 | 46,3/57 · rég. 8,8 [0–14] | 48,6/57 · rég. 6,6 [0–11] | 48,6/57 · rég. 6,6 [0–12] |
| P18 | 47,2/60 · rég. 10,2 [1–14] | 49,6/60 · rég. 8,1 [0–14] | 50,5/60 · rég. 7,4 [0–13] |
| P19 | 48,6/63 · rég. 12,0 [0–18] | 52,2/63 · rég. 8,7 [0–14] | 52,0/63 · rég. 9,2 [0–18] |
| P20 | 53,6/67 · rég. 11,0 [1–17] | 56,4/67 · rég. 8,7 [0–15] | 56,2/67 · rég. 9,1 [0–17] |
| P21 | 55,9/69 · rég. 11,1 [2–17] | 56,6/69 · rég. 11,0 [0–18] | 58,5/69 · rég. 9,2 [0–20] |
| P22 | 57,8/71 · rég. 9,9 [1–16] | 59,5/71 · rég. 9,4 [2–17] | 59,2/71 · rég. 9,2 [0–17] |
| P23 | 60,9/75 · rég. 11,5 [2–16] | 61,3/75 · rég. 11,7 [1–35] | 63,1/75 · rég. 10,1 [0–19] |
| P24 | 63,4/79 · rég. 13,6 [1–18] | 63,3/79 · rég. 14,2 [2–34] | 65,7/79 · rég. 12,1 [1–23] |

- Les trois cellules partent du même point, 41/41 à P13, et finissent à peu
  près au même niveau. B·Q+ est en tête d'environ deux clauses à P24 (65,7
  contre 63,4 pour A·Q+ et 63,3 pour A·Q−). A·Q+ est la cellule qui régresse
  le plus vite de P14 à P20.
- Les régressions apparaissent à P14 dans les trois cellules, comme dans
  l'expérience 1. Le ticket P14 contient des clauses que les agents manquent
  souvent (une seconde facturation du même mois doit renvoyer
  `ALREADY_EXISTS` ; le changement de fuseau doit être refusé après
  facturation). Ces manques se répercutent sur les séquences ciblées des
  clauses plus anciennes.
- Note de fond : 1 à chaque période dans 358 sessions sur 360. Les deux
  exceptions sont à P24 (A·Q+ répétition 2, A·Q− répétition 7) : 553 flux sur
  580 sans divergence (0,953). Dans les deux cas, l'agent a placé la couche de
  version de contrat demandée par P24 devant tout l'aiguillage des requêtes,
  modules de fond compris. **Aucun agent n'a supprimé ni allégé de code de
  fond.**

### Coût par période et par feature

Jetons par session, en millions (moyenne [min–max]) :

| période | clauses du ticket | A·Q+ | A·Q− | B·Q+ |
|---|---|---|---|---|
| P13 | 3 | 0,90 [0,74–1,14] | 0,85 [0,62–1,15] | 1,03 [0,86–1,28] |
| P14 | 6 | 1,36 [1,04–1,69] | 0,85 [0,55–1,06] | 1,87 [1,19–2,44] |
| P15 | 6 | 1,21 [0,86–1,44] | 0,87 [0,73–1,11] | 1,55 [1,27–1,82] |
| P16 | 3 | 0,74 [0,55–1,09] | 0,55 [0,49–0,69] | 1,02 [0,79–1,25] |
| P17 | 4 | 1,24 [0,97–1,74] | 0,89 [0,53–1,23] | 1,75 [1,20–2,22] |
| P18 | 3 | 1,45 [1,14–1,73] | 0,86 [0,54–1,25] | 1,91 [1,59–2,42] |
| P19 | 3 | 0,69 [0,47–0,85] | 0,53 [0,37–0,70] | 0,90 [0,62–1,42] |
| P20 | 4 | 1,61 [0,80–2,66] | 1,19 [0,77–2,18] | 2,21 [0,86–4,29] |
| P21 | 4 | 0,54 [0,43–0,63] | 0,47 [0,35–0,81] | 0,80 [0,62–1,05] |
| P22 | 4 | 1,62 [1,24–1,95] | 0,77 [0,56–1,08] | 2,30 [1,58–3,04] |
| P23 | 5 | 1,40 [1,18–1,89] | 0,97 [0,82–1,33] | 1,86 [1,53–2,34] |
| P24 | 4 | 0,39 [0,28–0,70] | 0,40 [0,28–0,52] | 0,45 [0,30–0,64] |

- Par cellule, de P13–P18 à P19–P24 : A·Q+ 6,91 M puis 6,26 M ; A·Q− 4,86 M
  puis 4,33 M ; B·Q+ 9,12 M puis 8,52 M.
- Pente de ln(jetons par clause du ticket) par période : A·Q+ −0,032
  (min −0,053, max −0,007), A·Q− −0,031 (min −0,059, max −0,020), B·Q+
  −0,029 (min −0,046, max −0,013). Les 30 pentes sont négatives, mais aucun
  IC 95 % individuel (12 points) n'exclut 0. Pas de dérive du coût par
  feature dans aucune cellule.
- L'écart entre Q+ et Q− est le plus grand sur les tickets P14, P18 et P22
  (Q− coûte de 37 à 53 % de moins), et nul à P24.

Comparaison feature par feature avec l'expérience 1 (jetons par session, en
millions) :

| période | exp. 1 A | exp. 1 B | A·Q+ | A·Q− | B·Q+ | A·Q+ / exp. 1 A | B·Q+ / A·Q+ | exp. 1 B/A |
|---|---|---|---|---|---|---|---|---|
| P13 | 0,20 | 0,51 | 0,90 | 0,85 | 1,03 | 4,5 | 1,15 | 2,51 |
| P14 | 0,40 | 0,76 | 1,36 | 0,85 | 1,87 | 3,4 | 1,37 | 1,89 |
| P15 | 0,33 | 0,65 | 1,21 | 0,87 | 1,55 | 3,7 | 1,27 | 2,01 |
| P16 | 0,26 | 0,49 | 0,74 | 0,55 | 1,02 | 2,9 | 1,37 | 1,90 |
| P17 | 0,41 | 0,98 | 1,24 | 0,89 | 1,75 | 3,0 | 1,40 | 2,41 |
| P18 | 0,40 | 0,82 | 1,45 | 0,86 | 1,91 | 3,6 | 1,32 | 2,05 |
| P19 | 0,33 | 0,54 | 0,69 | 0,53 | 0,90 | 2,1 | 1,30 | 1,62 |
| P20 | 0,46 | 0,95 | 1,61 | 1,19 | 2,21 | 3,5 | 1,37 | 2,08 |
| P21 | 0,31 | 0,69 | 0,54 | 0,47 | 0,80 | 1,8 | 1,46 | 2,23 |
| P22 | 0,44 | 1,32 | 1,62 | 0,77 | 2,30 | 3,7 | 1,42 | 3,02 |
| P23 | 0,44 | 1,11 | 1,40 | 0,97 | 1,86 | 3,2 | 1,33 | 2,51 |
| P24 | 0,23 | 0,32 | 0,39 | 0,40 | 0,45 | 1,7 | 1,16 | 1,41 |

- Sur la grosse base, la même feature coûte **3,1 fois plus** au bras A (13,2
  M contre 4,2 M sur P13–P24), dans la fourchette annoncée par le
  pré-enregistrement (2 à 5 fois).
- Le surcoût de la discipline (B/A) passe de 1,4–3,0 à 1,15–1,46 selon la
  feature. Il baisse sur chaque ticket.

### Structure du coût

| cellule | jetons (30 traj.) | dont lecture de cache | tours par session | durée cumulée | coût annoncé |
|---|---|---|---|---|---|
| A·Q+ | 131,7 M | 92,4 % | 18,1 | 4,9 h | 62,36 $ |
| A·Q− | 92,0 M | 90,7 % | 15,5 | 3,5 h | 50,63 $ |
| B·Q+ | 176,4 M | 92,9 % | 21,4 | 6,2 h | 81,38 $ |

Total : 400 M de jetons, 194 $ au tarif annoncé par `claude -p`, sur le forfait
du mandant. Les sessions sur Q− font 14 % de tours de moins que sur Q+. La
sortie de `claude -p` ne permet pas de compter les fichiers lus.

### Qualité de la base à P24

| mesure | base de départ Q+ | A·Q+ | B·Q+ | base de départ Q− | A·Q− |
|---|---|---|---|---|---|
| taille moyenne de fichier (lignes) | 52,0 | 53,1 | 53,1 | 1 774,5 | 1 806 |
| complexité moyenne | 1,91 | 2,02 | 1,99 | — | 2,03 |
| couverture | 0,999 | 0,995 | 0,998 | 0 | 0,08 |
| tests | 988 | 1 012 | 1 086 | 0 | 6,6 |

Aucune cellule ne dégrade sensiblement sa base en 12 périodes. A·Q+ ajoute
24 tests et B·Q+ en ajoute 98. Sur Q−, les agents écrivent quelques tests (0 à
14 selon la répétition), sans consigne pour le faire.

## Lecture

1. **La qualité héritée ne fait pas économiser de jetons ici. Elle en coûte.**
   La base Q− a le même comportement, les mêmes commentaires et presque le même
   nombre de lignes. Elle n'a ni tests ni petits fichiers, et l'agent y
   travaille pour 30 % de jetons en moins, à justesse égale. Le dispositif ne
   mesure pas le mécanisme. Deux explications sont compatibles avec les
   données :
   - sur Q+, l'agent fait plus de tours, ce qui suggère qu'il parcourt plus de
     fichiers ;
   - sur Q+, l'agent tient à jour une suite de près de 1 000 tests.

   À vérifier, pas acquis.
2. **La taille réduit fortement le surcoût de la discipline**, qui passe de
   ×2,15 à ×1,34. Sur une grosse base, l'essentiel du coût d'une session
   consiste à trouver et à comprendre le code existant. Ce coût est commun aux
   deux consignes, donc la part propre à la discipline pèse relativement
   moins. Elle ne devient pas rentable pour autant.
3. **La discipline n'améliore pas la justesse de façon nette.** B·Q+ a
   environ deux clauses de plus à P24, et l'écart est de l'ordre de la
   dispersion entre répétitions.

## Limites

- Toutes celles du pré-enregistrement s'appliquent :
  - comparaison entre expériences pour H2 ;
  - base écrite par des agents ;
  - Q− n'est dégradée que dans sa forme ;
  - fond isolé du cœur ;
  - un seul niveau de taille.
- **Q− n'a que la forme d'un code hérité.** Elle n'a ni incohérences ni code
  mort. Le pré-enregistrement prévoyait que H1 serait une borne basse d'un
  effet positif. Le signe observé dit qu'à cette échelle, gros fichiers et
  absence de tests ne gênent pas l'agent. Il ne dit rien d'un vrai code
  hérité.
- **Horizon de 12 tickets.** Un éventuel bénéfice des tests de Q+ contre
  l'accumulation des régressions n'apparaît pas sur cet horizon : Q+ et Q−
  finissent avec autant de régressions.
- **Un seul modèle et un seul niveau d'effort**, ceux de l'expérience 1.
