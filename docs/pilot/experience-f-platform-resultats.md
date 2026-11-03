# Expérience F-PLATFORM — résultats

    campagne : f-platform-exp-1 (base bench_f_platform_exp_1), du 02/11/2026
               14:05 au 03/11/2026 04:35 UTC
    code : claude/gallant-fermi-51jlsx @ 12082f0 (copie de travail figée)
    pré-enregistrement : experience-f-platform-preenregistrement.md
    données : experience-reel-2026-11-03-f-platform.json (480 périodes notées)

## Conduite

- 2 bras × 10 répétitions × 24 périodes = 480 sessions `claude -p`
  (Sonnet 5.5, effort medium), toutes notées : 24 lignes par trajectoire, et
  chaque ligne porte le commit de la session persistée de sa période (480/480).
- Deux redémarrages du conteneur (02/11 vers 23:15 et 03/11 vers 01:15). La
  session en cours a été rejouée par la reprise du banc (T79) ; seuls les
  jetons de la session persistée sont comptés.
- Aucune répétition écartée.
- Écart au pré-enregistrement : le rapport final de `bench pilot-conduct`,
  qui porte le rééchantillonnage de T33, n'a pas été produit. Après la
  dernière période, la lecture de toutes les sessions persistées
  (`readAllClaudeCliPeriods`) passe par `execFileSync('psql')`, dont le tampon
  par défaut est de 1 Mo ; les sorties brutes des 480 sessions en font
  environ 2 Mo. Les données ne sont pas touchées (la notation de chaque période
  était déjà persistée). Le contrôle par rééchantillonnage est remplacé ici par
  un bootstrap apparié sur les répétitions (20 000 tirages, graine 20261103).

## Critère principal

D = ln(B/A sur P13–P24) − ln(B/A sur P1–P12), par répétition.

| rép. | jetons A | jetons B | B/A cumulé | B/A P1–P12 | B/A P13–P24 | D |
|---|---|---|---|---|---|---|
| 1 | 6 956 825 | 12 750 700 | 1,83 | 1,87 | 1,81 | −0,030 |
| 2 | 6 706 280 | 17 485 857 | 2,61 | 2,05 | 2,94 | 0,358 |
| 3 | 7 582 317 | 18 174 253 | 2,40 | 2,36 | 2,42 | 0,022 |
| 4 | 6 496 539 | 12 629 691 | 1,94 | 1,66 | 2,14 | 0,253 |
| 5 | 6 755 942 | 14 595 732 | 2,16 | 1,76 | 2,43 | 0,323 |
| 6 | 6 987 679 | 14 645 618 | 2,10 | 1,94 | 2,19 | 0,120 |
| 7 | 6 613 632 | 12 907 031 | 1,95 | 1,78 | 2,06 | 0,148 |
| 8 | 6 847 224 | 11 579 700 | 1,69 | 1,71 | 1,68 | −0,016 |
| 9 | 6 644 811 | 12 109 081 | 1,82 | 1,86 | 1,80 | −0,029 |
| 10 | 6 703 101 | 12 975 922 | 1,94 | 1,41 | 2,31 | 0,491 |

- Moyenne de D : **+0,164** (écart-type 0,185), t(9) = 2,80, **p = 0,021**
  (bilatéral).
- IC 95 % (t) : [0,032 ; 0,296]. Bootstrap apparié : [0,059 ; 0,277].
- 7 répétitions sur 10 ont D > 0.

D est positif et significatif au seuil pré-enregistré. Le surcoût de B par
rapport à A **augmente** dans la seconde moitié : le rapport B/A passe en
moyenne d'environ 1,8 à environ 2,15, soit +18 % (e^0,164). L'hypothèse selon
laquelle la discipline ATDD + SOLID réduirait le coût des évolutions futures
n'est pas soutenue sur cet horizon. C'est l'effet inverse qui est observé.

## Critères secondaires (descriptifs)

- Rapport B/A cumulé à P24 : moyenne géométrique 2,03, IC 95 % [1,85 ; 2,23],
  min 1,69, max 2,61.
- Jetons totaux : A 68,3 M, B 139,9 M. Coût annoncé par `claude -p` : A
  52,50 $, B 77,71 $ (B lit davantage depuis le cache).
- Clauses satisfaites à P24, ciblées cumulées sur 144 à 148 selon la graine :
  - A : 129, 132, 139, 141, 148, 136, 146, 137, 122, 130 (moyenne 136,0) ;
  - B : 126, 125, 139, 124, 145, 142, 143, 144, 121, 136 (moyenne 134,5).
- Régressions à P24 :
  - A : 13, 12, 5, 5, 0, 8, 1, 6, 15, 11 (moyenne 7,6) ;
  - B : 13, 17, 5, 19, 3, 3, 4, 0, 18, 7 (moyenne 8,9).
- Qualité du code à P24 (moyennes) :

| | A | B |
|---|---|---|
| tests écrits | 0 | 91,2 |
| couverture | 0 | 0,89 |
| taille moyenne des fichiers (lignes) | 1 025 | 80 |
| complexité moyenne | 10,7 | 4,8 |
| taille moyenne des fonctions | 13,0 | 8,4 |
| duplication | 0 | 0,001 |

- B/A par période (moyenne géométrique sur les répétitions) : 2,00 1,65 1,30
  1,94 1,47 1,58 2,20 2,17 2,47 2,42 1,68 0,78 | 2,50 1,87 2,00 1,91 2,38 2,03
  1,53 1,98 2,18 2,95 2,40 1,39.

## Lecture

B produit un code nettement meilleur selon toutes les mesures de structure :
des tests, une couverture de 89 %, des fichiers 13 fois plus petits et une
complexité divisée par deux. En revanche, il ne livre ni plus de clauses
satisfaites ni moins de régressions, et son coût relatif croît avec le temps.
Sur 24 périodes, avec ce modèle et cet effort, la qualité structurelle ne se
traduit ni par un coût moindre ni par une meilleure justesse. Le coût
supplémentaire de B est en partie celui de l'entretien de sa propre suite de
tests, qui grossit avec le projet.

Limites : un seul scénario et un seul modèle ; un horizon de 24 périodes ; un
coût mesuré en jetons de session, sans le temps humain ; une justesse mesurée
par les seules clauses du scénario.
