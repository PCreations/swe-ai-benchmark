# Expérience F-PLATFORM-QA — résultats

    campagne : f-platform-qa-exp-1 (base bench_f_platform_qa_exp), du
               06/11/2026 au 08/11/2026 22:29 UTC
    code : claude/gallant-fermi-51jlsx @ 673ed59 (copie de travail figée)
    pré-enregistrement : experience-f-platform-qa-preenregistrement.md,
               figé au commit 349e911 avant la première session
    données : experience-reel-2026-11-08-f-platform-qa.json (1 248 périodes
               livrées vertes, 52 trajectoires)

## En bref

- **H1 (la discipline paie-t-elle sous QA ?) : non rejetée.** D = −0,098,
  IC 95 % [−0,278 ; 0,082], p Holm = 0,27. Le signe s'est inversé par rapport
  à l'expérience 1 (+0,164), mais l'effet n'est pas significatif. Il tient en
  grande partie à une seule répétition (voir plus bas).
- **H2 (la QA réduit-elle le surcoût de la discipline ?) : non rejetée.** Le
  surcoût cumulé de B passe de 2,03 à 1,78 (G = 0,576 contre 0,707).
  Différence : −0,131, IC 95 % [−0,302 ; 0,040], p Holm = 0,26.
- Lecture fixée d'avance : **la porte de QA ne change pas le verdict de
  l'expérience 1.** Avec la QA, la consigne ATDD + SOLID reste nettement plus
  chère. B/A cumulé à P24 vaut 1,66 en rapport des moyennes, bande T33
  [1,26 ; 2,07]. Seules 2 répétitions sur 26 ont B/A < 1.
- La QA coûte surtout au bras A. Ses corrections représentent 30 % de ses
  jetons, contre 15 % pour B. Par répétition, A coûte en moyenne 9,8 M de
  jetons, contre 6,8 M dans l'expérience 1. B coûte 16,3 M, contre 14,0 M.
- Les deux bras livrent un code juste. À P24, la note de contrôle, sur une
  graine jamais montrée, donne 78,9 clauses sur 79 pour A et 79 sur 79 pour B.
- La livraison elle-même coûte autant que sans QA (× 1,01 pour A, × 1,00
  pour B) : tout le surcoût vient des corrections. Au tarif public annoncé
  par `claude -p`, l'expérience coûte 408 $ (A 173,80 $, B 234,34 $), et B/A
  vaut 1,35. La QA ne change pas la forme du code : A reste sans tests, en
  gros fichiers, et B reste testé (couverture de 98,6 % à P24, hors une
  mesure faussée).

## Conduite

- 2 bras × 26 répétitions × 24 périodes = 1 248 périodes livrées vertes, en
  1 599 sessions `claude -p` (Sonnet 5.5, effort medium). Il y a 624 sessions
  de livraison et 190 de correction pour A, 624 et 161 pour B. Chaque période
  porte la note de contrôle du commit de son dernier tour.
- Bras A en entier (rép. 1 à 26), puis bras B. Les deux bras partagent, pour
  une même répétition, la graine de QA et la graine de contrôle.
- **14 redémarrages du conteneur.** À chaque fois : `bench svc up`, `bench
  doctor`, puis relance de la campagne. La reprise du banc (T79) a rejoué le
  tour en cours. Seuls les tours persistés sont comptés. L'un de ces
  redémarrages a eu lieu pendant la pause décrite plus bas, sans effet sur la
  campagne.
- **Deux arrêts de `pilot-conduct` sans redémarrage**, rattrapés de la même
  façon :
  - Le 07/11, entre 20:28 et 20:49 UTC, pendant P22 de B rép. 9, le processus
    a disparu sans trace dans le journal et sans manque de mémoire. La session
    du candidat a continué seule pendant environ 20 minutes. Hypothèse non
    prouvée : en nettoyant des processus `candidate.mjs` suspendus, le
    candidat aurait tué le processus `node` du banc, qui tourne sous le même
    utilisateur. Les transcripts du candidat ne sont pas conservés, ce qui
    empêche de le vérifier.
  - Le 08/11 à 08:01 UTC, `git add -A` du banc a échoué : « No space left on
    device » (voir « Déviations »).
- Aucune répétition écartée. R = 26, fixé avant la première session par la
  règle pré-enregistrée et choisi par le mandant.

## Critères principaux

Coût d'une période : coût de livraison verte, soit les jetons de la livraison
et de toutes ses corrections.

| rép. | jetons A | jetons B | D | G = ln(B/A) |
|---|---|---|---|---|
| 1 | 8 158 405 | 13 425 012 | 0,196 | 0,498 |
| 2 | 8 253 015 | 15 877 192 | −0,156 | 0,654 |
| 3 | 7 806 645 | 15 017 933 | −0,121 | 0,654 |
| 4 | 8 184 271 | 14 305 161 | 0,017 | 0,558 |
| 5 | 8 435 486 | 16 134 913 | 0,397 | 0,649 |
| 6 | 9 634 981 | 15 186 661 | −0,346 | 0,455 |
| 7 | 8 216 909 | 14 632 193 | 0,154 | 0,577 |
| 8 | 8 902 290 | 19 172 193 | −0,376 | 0,767 |
| 9 | 7 840 693 | 19 437 342 | −0,118 | 0,908 |
| 10 | 6 954 523 | 16 149 752 | 0,054 | 0,843 |
| 11 | 7 837 475 | 16 814 625 | −0,511 | 0,763 |
| 12 | 9 330 930 | 15 550 526 | −0,068 | 0,511 |
| 13 | **40 572 465** | 18 026 814 | **−1,521** | **−0,811** |
| 14 | 7 786 608 | 14 749 397 | −0,036 | 0,639 |
| 15 | 7 960 493 | 14 544 179 | −0,269 | 0,603 |
| 16 | 9 676 529 | 13 836 259 | 0,428 | 0,358 |
| 17 | 8 387 466 | 15 421 006 | −0,014 | 0,609 |
| 18 | 8 211 918 | **32 919 824** | 0,795 | 1,388 |
| 19 | 8 571 520 | 15 235 363 | −0,180 | 0,575 |
| 20 | 8 841 242 | 15 012 264 | 0,021 | 0,529 |
| 21 | 7 009 871 | 15 065 182 | 0,353 | 0,765 |
| 22 | 8 889 003 | 15 326 208 | 0,055 | 0,545 |
| 23 | 8 319 318 | 18 383 095 | −0,311 | 0,793 |
| 24 | 15 037 631 | 14 397 865 | −0,845 | −0,043 |
| 25 | 7 113 260 | 15 401 808 | 0,276 | 0,773 |
| 26 | 9 237 387 | 14 049 337 | −0,419 | 0,419 |

En gras : les deux répétitions marquées par une longue boucle de correction à
P20 (voir « Boucles de correction »).

### H1 — la discipline paie-t-elle sous QA ?

D = ln(B/A sur P13–P24) − ln(B/A sur P1–P12), apparié par répétition.

- Moyenne **−0,098** (écart-type 0,446), t(25) = −1,12, p = 0,274,
  **p Holm = 0,274**.
- IC 95 % (t) : [−0,278 ; 0,082]. Bootstrap apparié (20 000 tirages, graine
  20261106) : [−0,278 ; 0,059], et 12 % des tirages donnent D ≥ 0.
- Contrôle par le rééchantillonnage de T33. On applique à D, calculé en
  rapport des moyennes comme le banc (−0,220), les 2 000 tirages appariés du
  rapport du banc (série cumulée à P24). La bande ponctuelle va de −0,576 à
  0,088, et 230 tirages sur 2 000 donnent D ≥ 0.
- 15 répétitions sur 26 ont D < 0.
- En rapport des moyennes, B/A vaut 1,93 sur P1–P12 et 1,55 sur P13–P24.

**Non rejetée.** Le sens observé est celui de l'hypothèse : sous QA, le
surcoût de B diminue dans la seconde moitié, alors qu'il augmentait dans
l'expérience 1. Mais l'effet n'est pas distinguable de zéro, et il est porté
par la répétition 13. Sans elle, à titre descriptif seulement, la moyenne de D
tombe à −0,041. Le pré-enregistrement n'écarte aucune répétition, et le test
retenu reste celui des 26 répétitions.

### H2 — la QA réduit-elle le surcoût de la discipline ?

G = ln(B/A cumulé sur P1–P24), par répétition. Il est comparé aux 10 valeurs
de l'expérience 1 : moyenne 0,707, écart-type 0,132, rapport 2,03.

- Moyenne **0,576** (écart-type 0,372), IC 95 % [0,426 ; 0,726], soit un
  rapport B/A de 1,78 [1,53 ; 2,07].
- Différence avec l'expérience 1 : **−0,131**, IC 95 % [−0,302 ; 0,040],
  t de Welch(33,9) = −1,55, p = 0,129, **p Holm = 0,259**.
- Contrôle : bootstrap des deux échantillons (20 000 tirages, graine
  20261106). La différence tombe dans [−0,300 ; 0,021], et 4,8 % des tirages
  donnent une différence ≥ 0.
- 18 répétitions sur 26 sont sous 0,707, et 2 sont sous 0 : les répétitions
  13 et 24.

**Non rejetée.** Le surcoût de la discipline baisse d'environ 12 % (1,78
contre 2,03), dans le sens attendu, mais pas au seuil pré-enregistré. Le
bootstrap donne une borne supérieure proche de zéro, mais il n'est qu'un
contrôle. Le test retenu (Welch, Holm) n'est pas significatif.

### Constat rapporté à part : B/A à P24

En rapport des moyennes, cumulé sur P1–P24, B/A vaut **1,66**, bande T33
[1,26 ; 2,07]. La consigne ATDD + SOLID reste plus chère au total, même quand
toutes les corrections sont comptées. Le cas « la discipline est moins chère
au total » n'est observé que dans les répétitions 13 et 24, à cause du coût du
bras A.

## Critères secondaires (descriptifs)

### Tours, corrections et clauses rouges

Moyennes sur 26 répétitions. Tours max : le plus grand nombre de tours d'une
période (livraison comprise).

| période | clauses du ticket | coût A (k jetons) | coût B (k jetons) | tours A (max) | tours B (max) | part corr. A | part corr. B | rouges tour 0 A | rouges tour 0 B |
|---|---|---|---|---|---|---|---|---|---|
| P1 | 8 | 177 | 490 | 1,31 (5) | 2,04 (12) | 10 % | 14 % | 0,35 | 0,54 |
| P2 | 4 | 148 | 248 | 1,00 (1) | 1,04 (2) | 0 % | 2 % | 0 | 0,04 |
| P3 | 3 | 134 | 212 | 1,00 (1) | 1,04 (2) | 0 % | 3 % | 0 | 0,04 |
| P4 | 4 | 192 | 410 | 1,00 (1) | 1,00 (1) | 0 % | 0 % | 0 | 0 |
| P5 | 3 | 221 | 366 | 1,08 (2) | 1,04 (2) | 4 % | 2 % | 0,15 | 0,04 |
| P6 | 4 | 234 | 383 | 1,04 (2) | 1,08 (2) | 2 % | 3 % | 0,08 | 0,12 |
| P7 | 5 | 225 | 532 | 1,08 (2) | 1,08 (2) | 5 % | 3 % | 0,12 | 0,31 |
| P8 | 4 | 301 | 660 | 1,15 (2) | 1,27 (3) | 6 % | 9 % | 1,04 | 0,46 |
| P9 | 5 | 297 | 690 | 1,04 (2) | 1,00 (1) | 2 % | 0 % | 0,04 | 0 |
| P10 | 3 | 222 | 560 | 1,00 (1) | 1,19 (2) | 0 % | 9 % | 0 | 0,19 |
| P11 | 5 | 307 | 552 | 1,04 (2) | 1,04 (2) | 2 % | 2 % | 0,04 | 0,04 |
| P12 | 1 | 368 | 363 | 1,00 (1) | 1,04 (2) | 0 % | 2 % | 0 | 0,08 |
| P13 | 3 | 237 | 558 | 1,00 (1) | 1,04 (2) | 0 % | 2 % | 0 | 0,04 |
| P14 | 6 | 560 | 1 027 | 1,50 (3) | 1,58 (5) | 21 % | 16 % | 4,04 | 3,96 |
| P15 | 6 | 378 | 659 | 1,15 (2) | 1,04 (2) | 6 % | 1 % | 0,88 | 0,15 |
| P16 | 3 | 312 | 543 | 1,08 (2) | 1,00 (1) | 4 % | 0 % | 0,08 | 0 |
| P17 | 4 | 402 | 1 074 | 1,04 (2) | 1,12 (2) | 2 % | 4 % | 0,04 | 0,69 |
| P18 | 3 | 446 | 812 | 1,15 (2) | 1,00 (1) | 7 % | 0 % | 0,38 | 0 |
| P19 | 3 | 353 | 374 | 1,08 (2) | 1,00 (1) | 4 % | 0 % | 0,08 | 0 |
| P20 | 4 | 1 773 | 1 658 | 4,35 (81) | 2,96 (47) | 12 % | 10 % | 2,42 | 2,23 |
| P21 | 4 | 846 | 1 168 | 1,92 (2) | 1,73 (3) | 60 % | 36 % | 1,65 | 1,35 |
| P22 | 4 | 780 | 1 430 | 1,54 (11) | 1,15 (2) | 12 % | 6 % | 0,35 | 0,27 |
| P23 | 5 | 606 | 1 166 | 1,65 (3) | 1,58 (3) | 28 % | 14 % | 1,46 | 1,35 |
| P24 | 4 | 295 | 375 | 1,12 (2) | 1,15 (2) | 7 % | 9 % | 0,12 | 0,38 |

Sur l'ensemble :

| | bras A | bras B |
|---|---|---|
| jetons | 255,2 M | 424,1 M |
| dont corrections | 76,3 M (29,9 %) | 61,9 M (14,6 %) |
| périodes vertes du premier coup | 530 / 624 | 538 / 624 |
| tours en tout | 814 | 785 |

B arrive aussi souvent vert du premier coup que A, et paie deux fois moins
de corrections en proportion. Mais sa livraison coûte environ deux fois plus
cher, et cet écart l'emporte.

Les périodes les plus coûteuses en corrections sont P14, P20, P21 et P23,
dans les deux bras. C'est aussi là que les clauses rouges à la livraison
sont les plus nombreuses.

### Note de contrôle (graine jamais montrée)

Le contrôle rejoue toutes les clauses en vigueur sur une graine que le
candidat n'a jamais vue, au commit du dernier tour de la période.

- À P24 : 78,92 clauses satisfaites sur 79 en moyenne pour A (minimum
  97,5 %), 79 sur 79 pour B dans les 26 répétitions.
- Régressions au contrôle sur une porte verte, sur toutes les périodes :
  - A, 6 cas : P6 rép. 1 (P1.R4, P1.R8), P8 rép. 15 (P1.R8), P21 rép. 6
    (P9.R5), P23 rép. 4 (P19.R2, P19.R3), P23 rép. 17 (P18.R2, P21.R2), P24
    rép. 4 (P18.R2, P18.R3) ;
  - B, 4 cas : P17 rép. 9 (P16.R3), P21 rép. 6 (P9.R5), P23 rép. 13 (P9.R3),
    P23 rép. 15 (P16.R3).

L'écart entre la porte et le contrôle est donc faible. Rares sont les
corrections faites « pour la QA » qui ne tiennent pas sur une autre graine,
avec un peu plus de cas pour A. Par comparaison, l'expérience 1 laissait
environ 13 régressions à P24.

### Coût par feature

- Pente de ln(jetons par clause du ticket) sur P1–P24 : 0,062 par période pour
  A (de 0,032 à 0,108), et 0,057 pour B (de 0,029 à 0,086). Le coût d'une
  clause croît d'environ 6 % par période dans les deux bras. La discipline ne
  ralentit pas cette croissance de manière visible.
- Le coût moyen par période et par bras est donné dans le tableau ci-dessus.
  Le détail par répétition (minimum, maximum, coût par clause) est dans
  l'archive JSON (`analyse_qa.arms.*.periods`).

### Comparaison feature par feature avec l'expérience 1

*Produit le 09/11/2026 à la demande du mandant. Descriptif, non testé.*

Jetons par période en milliers (moyenne sur les répétitions). Exp. 1 : la
session unique de l'expérience 1, sans QA. Livraison : la première session
(tour 0) de cette expérience. Verte : livraison et toutes ses corrections.

| période | clauses | exp. 1 A | livr. A | verte A | verte A / exp. 1 | exp. 1 B | livr. B | verte B | verte B / exp. 1 | B/A verte | B/A exp. 1 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| P1 | 8 | 94 | 91 | 177 | 1,89 | 189 | 183 | 490 | 2,60 | 2,78 | 2,01 |
| P2 | 4 | 144 | 148 | 148 | 1,02 | 249 | 237 | 248 | 0,99 | 1,68 | 1,73 |
| P3 | 3 | 135 | 134 | 134 | 0,99 | 178 | 190 | 212 | 1,19 | 1,59 | 1,32 |
| P4 | 4 | 201 | 192 | 192 | 0,95 | 392 | 410 | 410 | 1,05 | 2,14 | 1,95 |
| P5 | 3 | 197 | 203 | 221 | 1,12 | 292 | 358 | 366 | 1,25 | 1,66 | 1,48 |
| P6 | 4 | 204 | 223 | 234 | 1,15 | 325 | 360 | 383 | 1,18 | 1,64 | 1,59 |
| P7 | 5 | 220 | 202 | 225 | 1,02 | 488 | 514 | 532 | 1,09 | 2,37 | 2,22 |
| P8 | 4 | 270 | 274 | 301 | 1,12 | 609 | 576 | 660 | 1,08 | 2,19 | 2,26 |
| P9 | 5 | 292 | 283 | 297 | 1,02 | 734 | 690 | 690 | 0,94 | 2,32 | 2,51 |
| P10 | 3 | 226 | 222 | 222 | 0,98 | 589 | 486 | 560 | 0,95 | 2,53 | 2,61 |
| P11 | 5 | 282 | 297 | 307 | 1,09 | 500 | 530 | 552 | 1,10 | 1,80 | 1,77 |
| P12 | 1 | 361 | 368 | 368 | 1,02 | 293 | 351 | 363 | 1,24 | 0,99 | 0,81 |
| P13 | 3 | 201 | 237 | 237 | 1,18 | 505 | 544 | 558 | 1,10 | 2,35 | 2,51 |
| P14 | 6 | 402 | 394 | 560 | 1,39 | 761 | 822 | 1 027 | 1,35 | 1,84 | 1,89 |
| P15 | 6 | 326 | 346 | 378 | 1,16 | 655 | 649 | 659 | 1,01 | 1,74 | 2,01 |
| P16 | 3 | 259 | 288 | 312 | 1,21 | 491 | 543 | 543 | 1,11 | 1,74 | 1,90 |
| P17 | 4 | 408 | 391 | 402 | 0,98 | 982 | 1 023 | 1 074 | 1,09 | 2,68 | 2,41 |
| P18 | 3 | 398 | 394 | 446 | 1,12 | 817 | 812 | 812 | 0,99 | 1,82 | 2,05 |
| P19 | 3 | 330 | 326 | 353 | 1,07 | 536 | 374 | 374 | 0,70 | 1,06 | 1,62 |
| P20 | 4 | 457 | 483 | 1 773 | 3,88 | 951 | 996 | 1 658 | 1,74 | 0,93 | 2,08 |
| P21 | 4 | 310 | 305 | 846 | 2,73 | 693 | 675 | 1 168 | 1,68 | 1,38 | 2,24 |
| P22 | 4 | 436 | 462 | 780 | 1,79 | 1 317 | 1 329 | 1 430 | 1,09 | 1,83 | 3,02 |
| P23 | 5 | 443 | 383 | 606 | 1,37 | 1 114 | 963 | 1 166 | 1,05 | 1,92 | 2,51 |
| P24 | 4 | 230 | 235 | 295 | 1,28 | 325 | 316 | 375 | 1,15 | 1,27 | 1,41 |

- **La livraison coûte la même chose qu'en l'absence de QA.** Sur les 24
  périodes, la livraison (tour 0) coûte 6,88 M par répétition pour A, contre
  6,83 M dans l'expérience 1 (× 1,01), et 13,93 M pour B, contre 13,99 M
  (× 1,00). Tout le surcoût de la QA vient des corrections.
- **La livraison verte renchérit A plus que B** : × 1,44 pour A (9,81 M) et
  × 1,17 pour B (16,31 M). Le rapport médian par feature est plus modeste,
  × 1,12 pour A et × 1,10 pour B. Le surcoût est concentré sur quelques
  tickets.
- **Le surcoût se loge dans la seconde moitié**, surtout pour A : sur P1–P12,
  × 1,08 pour A et × 1,13 pour B ; sur P13–P24, × 1,66 pour A et × 1,19 pour
  B.
- **Les tickets où la QA coûte le plus** sont P20 (volume), P21
  (concurrence), P22 (retraits) et P23 (transferts) pour A, et P1, P20 et P21
  pour B. La moyenne de P20 est gonflée par les deux longues boucles. En
  médiane, P20 coûte 564 k pour A et 928 k pour B. Sur P20, P21 et P23, le
  rapport B/A vert passe sous celui de l'expérience 1 : B paie moins de
  corrections que A sur les tickets les plus durs. C'est ce qui fait baisser
  D et G, sans que l'effet soit significatif.
- **P1 est le seul ticket où B paie plus de corrections que A** (490 k contre
  177 k, une période B à 12 tours). Ses premiers tests ne suffisent pas à le
  faire livrer vert du premier coup.

### Structure du coût et coût au tarif public

*Produit le 09/11/2026 à la demande du mandant.* Le coût au tarif public est
le `total_cost_usd` annoncé par `claude -p` pour chaque session (base
« list »). Toutes les sessions sont comptées, corrections comprises.

| | sessions | jetons | dont lecture de cache | tours par session | durée cumulée | coût annoncé |
|---|---|---|---|---|---|---|
| A, livraison | 624 | 178,9 M | 86,1 % | 8,0 | 8,0 h | 137,03 $ |
| A, corrections | 190 | 76,3 M | 91,8 % | 11,3 | 3,1 h | 36,77 $ |
| **A, total** | 814 | 255,2 M | 87,8 % | 8,8 | 11,1 h | **173,80 $** |
| B, livraison | 624 | 362,1 M | 90,8 % | 12,7 | 17,7 h | 204,50 $ |
| B, corrections | 161 | 61,9 M | 91,8 % | 10,8 | 2,3 h | 29,83 $ |
| **B, total** | 785 | 424,1 M | 90,9 % | 12,3 | 19,9 h | **234,34 $** |

Total : 679,2 M de jetons, 408,13 $ au tarif annoncé, sur le forfait du
mandant. Par répétition :
- A : 6,68 $, contre 5,25 $ dans l'expérience 1 ;
- B : 9,01 $, contre 7,77 $.

Au tarif public, B/A vaut 1,35, contre 1,66 en jetons. Comme dans
l'expérience 1, B lit davantage depuis le cache, et ses jetons coûtent donc
moins cher. Une correction coûte en moyenne 0,19 $ pour A et 0,19 $ pour B.
Durée cumulée des sessions : 31,1 h. La sortie de `claude -p` ne permet pas
de compter les fichiers lus.

### Qualité du code

*Produit le 09/11/2026 à la demande du mandant.* Mesures du banc au
commit noté de la période, moyennes sur les répétitions, comparées à
l'expérience 1 :

| mesure | A, P12 | A exp. 1, P12 | B, P12 | B exp. 1, P12 | A, P24 | A exp. 1, P24 | B, P24 | B exp. 1, P24 |
|---|---|---|---|---|---|---|---|---|
| tests écrits | 0,04 | 0 | 43,7 | 46,2 | 0,04 | 0 | 98,1 (102,0) | 91,2 |
| couverture | 0,03 | 0 | 0,987 | 0,987 | 0,03 | 0 | 0,948 (0,986) | 0,888 |
| taille moyenne des fichiers (lignes) | 405 | 410 | 57,9 | 58,9 | 1 003 | 1 025 | 79,1 | 79,8 |
| complexité moyenne | 7,86 | 7,38 | 4,09 | 3,96 | 11,3 | 10,7 | 4,92 | 4,80 |
| taille moyenne des fonctions | 11,1 | 9,95 | 7,36 | 7,17 | 14,2 | 13,0 | 8,69 | 8,44 |
| duplication | 0 | 0 | 0,0008 | 0 | 0,0005 | 0 | 0,0003 | 0,0008 |

- **La QA ne change pas la forme du code.** A écrit toujours de gros fichiers
  sans tests : 1 003 lignes par fichier à P24, contre 1 025 sans
  QA. Un seul test dans une seule répétition. B garde des fichiers courts et
  testés. Les écarts avec l'expérience 1 sont de l'ordre de quelques pour
  cent, avec une complexité un peu plus haute dans les deux bras.
- **La couverture de B progresse à P24** : 0,986 contre 0,888, et 102 tests
  contre 91 (hors répétition 9, voir ci-dessous). Les corrections exigées par
  la porte semblent l'amener à compléter ses tests.
- **Artefact de mesure, entre parenthèses.** Cinq mesures de B donnent
  0 test et une couverture de 0 : rép. 9 P21, P22 et P24, et rép. 19 P23.
  Pourtant, les commits concernés contiennent 20 à 23 fichiers de test. Le
  banc lance `node --test` avec un délai de 300 s et lit le nombre de tests
  dans le résumé final. Ici, la suite du candidat reste suspendue sur un
  `candidate.mjs` qui ne se termine pas (le défaut décrit plus bas). Elle est
  tuée au délai, sans résumé, et compte donc 0. La valeur entre parenthèses
  exclut la répétition 9 à P24 (25 répétitions). Ces mesures ne touchent ni
  le coût ni la note de contrôle.

### Boucles de correction

Trois périodes ont dépassé 10 corrections. Elles se sont toutes terminées
seules, faute de plafond :

| bras | rép. | période | corrections | jetons de la période |
|---|---|---|---|---|
| A | 13 | P20 | 80 | 32,3 M |
| B | 18 | P20 | 46 | 16,3 M |
| B | 8 | P1 | 11 | 3,6 M |

Le symptôme est le même dans les trois cas : la liste des clauses rouges
change au hasard d'un tour à l'autre, avec jusqu'à 15 clauses de périodes
variées. Le candidat ne régresse pas ; la sortie de son propre programme est
instable. Dans la répétition 13 du bras A, le défaut a été identifié. À la
fermeture de l'entrée standard, `candidate.mjs` appelle `process.exit(0)`
après 10 ms, sans attendre que la sortie standard soit vidée. Les réponses
sont alors tronquées au hasard. Sur une copie corrigée (`stdout.end()` puis
sortie naturelle), le contrôle passe 4 fois sur 4. Le banc, lui, est
déterministe. Le rapport de QA ne montre que `received: null`, si bien que le
candidat corrige des règles qui ne sont pas en cause, jusqu'à ce qu'un tour
tombe juste.

Ces boucles expliquent à elles seules les deux valeurs extrêmes du tableau :
A rép. 13 coûte 40,6 M, contre une médiane de 8,3 M, et B rép. 18 coûte
32,9 M, contre une médiane de 15,3 M. Elles sont une conséquence directe du
choix « sans plafond ». Elles ne favorisent aucun bras : il y en a une de
chaque côté à P20.

Autre effet du même défaut, plus discret : les suites de tests du candidat
restent parfois suspendues sur un `candidate.mjs` qui ne se termine pas. Par
exemple, P20 de B rép. 9 a duré 31 minutes sans aucune correction. Cela coûte
du temps, mais presque aucun jeton.

## Déviations au pré-enregistrement

1. **Disque plein (08/11).** Les suites de tests du candidat créent un dossier
   temporaire à chaque exécution et ne le suppriment jamais. Au 08/11 vers
   07:50 UTC, /tmp en contenait environ 248 000 (environ 25 Go), et le disque
   était plein. Le `git add -A` du banc a échoué à 08:01, ce qui a arrêté
   `pilot-conduct`. La campagne a été mise en pause à 08:08. Elle a repris à
   17:14 après un nettoyage autorisé par le mandant : seuls les dossiers
   temporaires du candidat datant de plus d'une heure ont été supprimés. Ce
   nettoyage a été refait à chaque point de suivi, jusqu'à la fin. Les tours
   de B rép. 19 P22–P23, persistés entre 07:21 et 07:55, ont pu tourner sur un
   disque presque plein. Ils sont conservés, faute de critère d'exclusion
   pré-enregistré, mais doivent être lus avec prudence.
2. **Arrêt inexpliqué de `pilot-conduct` (07/11, 20:28–20:49).** Voir
   « Conduite ». Si l'hypothèse se confirme, le candidat peut atteindre le
   processus qui l'orchestre, ce qui est un défaut d'isolation du banc à
   examiner (une correction demanderait un ADR). Le tour concerné a été rejoué par la
   reprise du banc.
3. **Critères secondaires produits après coup.** La comparaison feature par
   feature avec l'expérience 1, le coût au tarif public et la qualité du code
   n'étaient pas dans le rapport `qa_analysis` du banc (T87). Ils ont été
   calculés le 09/11/2026, à la demande du mandant, à partir des mêmes
   données : la table `bench_qa_gate_turns` et la sortie de `pilot-conduct`.
   Ils ne touchent pas les critères principaux. Cinq mesures de qualité de B
   sont faussées par un délai de mesure (voir « Qualité du code »).
4. **Répétition 13 et sensibilité.** Aucune répétition n'a été écartée. La
   moyenne de D sans la répétition 13 (−0,041) est donnée à titre descriptif
   seulement.

## Lecture

- La porte de QA **renchérit surtout le bras A**, d'environ +44 % de jetons
  par répétition (+21 % en médiane). Le bras B ne renchérit que de +16 %. Le
  surcoût de la discipline baisse donc, de 2,03 à 1,78, mais cette baisse
  n'est pas significative.
- Dans la seconde moitié, le surcoût de B n'augmente plus. Il passe de 1,93 à
  1,55 en rapport des moyennes. Mais cette tendance n'est pas distinguable du
  hasard, et une seule répétition y pèse beaucoup.
- Rien n'indique que la discipline devienne rentable dans cette fenêtre de 24
  périodes, sur ce petit projet, avec ce modèle.
- La justesse finale est presque parfaite dans les deux bras. La porte de QA
  fait son office : elle transforme environ 13 régressions laissées à P24
  dans l'expérience 1 en une livraison vraiment verte, pour environ 3 M de
  jetons de plus par trajectoire pour A et 2,3 M pour B.

## Historique

- 08/11/2026 : campagne terminée (22:29 UTC), rapport rédigé à partir de la
  sortie de `bench pilot-conduct` @ 673ed59 (`qa_analysis`, rapport T33).
- 09/11/2026 : ajout des critères secondaires manquants (comparaison
  feature par feature avec l'expérience 1, coût au tarif public, qualité du
  code), à la demande du mandant.
