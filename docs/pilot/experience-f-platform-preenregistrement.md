# Expérience F-PLATFORM — pré-enregistrement

    fixé le : 02/11/2026, avant toute session de l'expérience
    mandat : « Fais tout en autonomie » (02/11/2026), dans le cadre de
             l'ADR-021 (décision 5) et de l'ADR-022
    code : claude/gallant-fermi-51jlsx @ 12082f0, 81/81 tâches prouvées à HEAD

## Question

La qualité du code que produit un modèle change-t-elle le coût de son
développement futur ? Bras A (naturel) : ticket, spécification et contrat.
Bras B (discipline) : la même chose, plus « développe en ATDD et respecte les
principes SOLID ». Développeur : Sonnet 5.5, effort medium, `claude -p`
headless, forfait du mandant. Scénario F-PLATFORM, 24 périodes, dépôt-projet.

## Données préalables (pas incluses dans l'expérience)

- Passage court (1 répétition par bras) :
  `pilote-reel-2026-11-02-f-platform-court.json`.
- Passage de variance (3 répétitions par bras) :
  `pilote-reel-2026-11-02-f-platform-variance.json`.

| répétition | coût A (jetons) | coût B | B/A cumulé | B/A P1–P12 | B/A P13–P24 | ln(tardif) − ln(précoce) |
|---|---|---|---|---|---|---|
| 1 | 6 536 788 | 12 455 927 | 1,91 | 1,66 | 2,05 | 0,210 |
| 2 | 6 815 553 | 12 615 121 | 1,85 | 1,50 | 2,10 | 0,338 |
| 3 | 7 035 325 | 13 316 754 | 1,89 | 1,83 | 1,92 | 0,050 |

Écart-type entre répétitions : 0,015 sur ln(B/A cumulé), 0,144 sur
ln(tardif) − ln(précoce).

## Critère principal

D = ln(B/A sur P13–P24) − ln(B/A sur P1–P12), apparié par répétition (les
deux bras d'une même répétition partagent la graine des contrôles), où le
coût d'une période est le total des jetons de sa session (définition de
T76). Si la qualité du code de B réduit le coût de ses évolutions futures
par rapport à A, D est négatif. Test : t apparié sur les répétitions,
bilatéral, α = 0,05 ; intervalle de confiance à 95 % de D, et rééchantillonnage
de T33 en contrôle.

## Critères secondaires (descriptifs)

Rapport B/A cumulé à P24 ; clauses satisfaites et régressions par période ;
mesures de qualité du code (complexité, taille des fonctions et des fichiers,
tests écrits, couverture) ; coût au tarif public.

## Taille

R = 10 répétitions par bras (480 sessions). Avec l'écart-type observé
(0,144), la plus petite différence détectable sur D à 80 % de puissance est
0,143, soit un déplacement d'environ 13 % du rapport B/A entre les deux
moitiés (t à 9 degrés de liberté). Les passages préalables n'entrent pas dans
l'analyse.

## Conduite

- `bench pilot-conduct --provider claude-cli --live --mode live`, depuis une
  copie de travail figée au commit ci-dessus ; isolation du candidat par le
  banc (T78) ; reprise sans période non notée (T79) ; calibration en vigueur
  (T77).
- Les sessions interrompues par un redémarrage du conteneur sont rejouées ;
  leurs jetons ne sont pas comptés (seule la session persistée l'est). Le
  nombre de reprises est rapporté.
- Aucune répétition n'est écartée après coup.
