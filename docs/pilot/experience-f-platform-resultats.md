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
- Incident corrigé : le rapport final de `bench pilot-conduct`, qui porte le
  rééchantillonnage de T33, n'avait pas été produit à la fin de la campagne.
  Après la dernière période, la lecture de toutes les sessions persistées
  (`readAllClaudeCliPeriods`) passait par `execFileSync('psql')`, dont le
  tampon par défaut est de 1 Mio ; les sorties brutes des 480 sessions en font
  environ 2 Mio. Les données n'étaient pas touchées. ADR-023 (accepté le
  03/11/2026, « Go ») et T81 ont levé ce plafond. Le rapport a ensuite été
  régénéré par `bench pilot-conduct` @ 25c8f9d, relancé sur la campagne
  terminée. Il n'a lancé aucune session : un faux `claude`, placé en tête du
  PATH, n'a reçu aucun appel. Il n'a modifié aucune ligne : l'empreinte md5 de
  chaque table est identique avant et après ; seules deux tables vides de
  contrôle ont été créées. Archive : `experience-reel-2026-11-03-f-platform-rapport-banc.json`.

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
- IC 95 % (t) : [0,032 ; 0,296]. Bootstrap apparié (20 000 tirages, graine
  20261103) : [0,059 ; 0,277].
- Contrôle par le rééchantillonnage de T33 : on applique à D, calculé en
  rapport des moyennes comme le banc (0,168), les 2 000 tirages appariés du
  rapport du banc (série cumulée à P24). La bande ponctuelle va de 0,061 à
  0,277, et 1 tirage sur 2 000 donne D ≤ 0.
- 7 répétitions sur 10 ont D > 0.

D est positif et significatif au seuil pré-enregistré. Le surcoût de B par
rapport à A **augmente** dans la seconde moitié : le rapport B/A passe en
moyenne d'environ 1,8 à environ 2,15, soit +18 % (e^0,164). L'hypothèse selon
laquelle la discipline ATDD + SOLID réduirait le coût des évolutions futures
n'est pas soutenue sur cet horizon. C'est l'effet inverse qui est observé.

## Critères secondaires (descriptifs)

- Rapport B/A cumulé à P24 : moyenne géométrique 2,03, IC 95 % [1,85 ; 2,23],
  min 1,69, max 2,61. Rapport du banc (rapport des moyennes, T33) : 2,048,
  bande [1,893 ; 2,216] ; à P12 : 1,841, bande [1,690 ; 2,001].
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

## Coût en jetons par feature

*Analyse ajoutée après coup, à la demande du mandant (04/11/2026) : elle
n'était pas pré-enregistrée et reste descriptive.*

Chaque période apporte une feature, celle de son ticket. Son coût est le total
des jetons de la session de la période, en moyenne sur les 10 répétitions,
avec le minimum et le maximum. La taille du ticket est mesurée par son nombre
de clauses, nouvelles ou remplacées. Aucune clause n'est retirée sans être
remplacée. C'est une mesure grossière : une clause de P20 (volume) ou de P11
(migration) pèse bien plus qu'une clause de P1. Les clauses actives donnent la
taille de la spécification que le code doit respecter.

| période | feature | clauses du ticket | clauses actives | A : k jetons, moy. (min–max) | B : k jetons, moy. (min–max) | B/A | A : k jetons par clause | B : k jetons par clause |
|---|---|---|---|---|---|---|---|---|
| P1 | Réservation simple | 8 | 8 | 94 (89–129) | 189 (137–272) | 2,02 | 12 | 24 |
| P2 | File d'attente | 4 | 11 | 144 (121–161) | 249 (167–440) | 1,72 | 36 | 62 |
| P3 | Locataires isolés | 3 | 14 | 135 (112–163) | 178 (131–257) | 1,32 | 45 | 59 |
| P4 | Membres et rôles | 4 | 18 | 201 (135–284) | 392 (275–602) | 1,95 | 50 | 98 |
| P5 | Créneaux récurrents | 3 | 21 | 197 (130–255) | 292 (207–413) | 1,48 | 66 | 97 |
| P6 | Réservations de groupe | 4 | 23 | 204 (178–235) | 325 (248–395) | 1,59 | 51 | 81 |
| P7 | Prix et remises | 5 | 28 | 220 (161–266) | 488 (353–737) | 2,21 | 44 | 98 |
| P8 | Portefeuille de crédits | 4 | 30 | 270 (229–315) | 609 (353–931) | 2,26 | 68 | 152 |
| P9 | Annulation, fuseaux | 5 | 33 | 292 (217–331) | 734 (380–892) | 2,51 | 58 | 147 |
| P10 | Absences | 3 | 36 | 226 (159–338) | 589 (216–1 031) | 2,60 | 75 | 196 |
| P11 | Migration : places numérotées | 5 | 39 | 282 (246–315) | 500 (333–1 095) | 1,77 | 56 | 100 |
| P12 | Rapport de bug | 1 | 39 | 361 (303–440) | 293 (196–548) | 0,81 | 361 | 293 |
| P13 | Surréservation | 3 | 41 | 201 (141–285) | 505 (336–666) | 2,51 | 67 | 168 |
| P14 | Factures et avoirs | 6 | 47 | 402 (318–499) | 761 (517–1 036) | 1,89 | 67 | 127 |
| P15 | Multi-devises | 6 | 50 | 326 (245–405) | 655 (502–815) | 2,01 | 54 | 109 |
| P16 | Prix rétroactif | 3 | 53 | 259 (184–363) | 491 (369–688) | 1,90 | 86 | 164 |
| P17 | Fusion de locataires | 4 | 57 | 408 (334–468) | 982 (663–1 367) | 2,41 | 102 | 246 |
| P18 | Effacement RGPD | 3 | 60 | 398 (308–497) | 817 (574–1 151) | 2,05 | 133 | 272 |
| P19 | Rapports | 3 | 63 | 330 (264–417) | 536 (273–1 021) | 1,62 | 110 | 179 |
| P20 | Volume (50 000) | 4 | 67 | 457 (338–606) | 951 (534–1 965) | 2,08 | 114 | 238 |
| P21 | Concurrence | 4 | 69 | 310 (173–501) | 693 (450–1 398) | 2,23 | 78 | 173 |
| P22 | Retraits | 4 | 71 | 436 (308–574) | 1 317 (664–1 988) | 3,02 | 109 | 329 |
| P23 | Transferts | 5 | 75 | 443 (265–607) | 1 114 (478–1 735) | 2,51 | 89 | 223 |
| P24 | Contrat v2 | 4 | 79 | 230 (161–327) | 325 (205–457) | 1,41 | 58 | 81 |

Lecture :
- **Une même feature coûte de plus en plus cher.** Par clause de ticket, le
  coût moyen passe de P1–P12 à P13–P24 :
  - A : de 54 k à 86 k jetons, soit × 1,60 (par répétition, IC 95 % × 1,52
    à × 1,68) ;
  - B : de 99 k à 187 k jetons, soit × 1,88 (IC 95 % × 1,70 à × 2,08).

  La pente est d'environ +5 % par période pour A et +6 % pour B, une fois
  rapportée au nombre de clauses du ticket.
- **Les deux bras renchérissent, B plus vite.** L'écart × 1,60 contre × 1,88
  est celui que mesure le critère principal, D = +0,164.
- **Les features les plus chères** : P17 (fusion de locataires), P20 (volume),
  P22 (retraits) et P23 (transferts). Pour B, P22 coûte 1,3 M de jetons en
  moyenne, trois fois le coût de A. C'est aussi là que les écarts entre
  répétitions sont les plus grands (B de 0,7 à 2,0 M sur P22).
- **Deux exceptions :**
  - à P12 (rapport de bug, une clause remplacée), B coûte moins que A
    (0,81) ;
  - à P24 (contrat v2), les deux bras dépensent peu et l'écart se réduit
    (1,41).

  Ce sont les deux seules périodes où la structure de B semble aider. Ce
  constat n'est pas testé.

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
