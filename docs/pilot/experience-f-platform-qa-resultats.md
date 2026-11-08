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
3. **Critères secondaires non produits.** Trois critères ne figurent pas dans
   ce rapport : les mesures de qualité du code, le coût au tarif public et la
   comparaison feature par feature avec l'expérience 1. Le rapport
   `qa_analysis` du banc (T87) ne les calcule pas. Ils restent à produire et
   ne touchent pas les critères principaux.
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
