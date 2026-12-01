# Banc Indico v1 — rapport du lot principal (30 novembre 2026, révisé le 1er décembre)

15 tâches réelles d'Indico (petits tickets : 2 à 77 lignes de Python dans la PR de référence) × 3 bras × 2
répétitions = 90 runs, Sonnet 5.5 effort medium, ordre mélangé. 90 runs valides ; 4 tentatives invalides, toutes dues au
quota (429), rejouées. Analyse descriptive appariée (même tâche, même répétition), intervalles à 95 % par
rééchantillonnage des tâches (10 000 tirages). Pas de règle à seuils (décision du 30 novembre).

**Révision du 1er décembre** : la relecture aveugle est supprimée de l'étude (décision du propriétaire). Elle n'était
ni aveugle (la méthode de B se voyait dans le code), ni vérifiable (le relecteur ne voyait que le diff), ni calibrée, et
elle dominait l'indicateur. Défauts livrés = tests cachés échoués + régressions.

## Par bras (moyennes par run)

| | A · agent seul | C · contexte | B · contexte + qualité (skills ATDD) |
| --- | --- | --- | --- |
| Coût | 0,095 $ | 0,116 $ | 0,369 $ |
| Durée | 0,3 min | 0,6 min | 2,5 min |
| Livraison complète (tous tests cachés, 0 régression) | 93 % (28/30) | 93 % (28/30) | 100 % (30/30) |
| Défauts livrés (tests cachés échoués + régressions) | 0,067 | 0,067 | 0 |
| dont régressions | 0 | 0 | 0 |
| Défauts trouvés par l'agent lui-même | 0 | 0 | 0,53 |

## Comparaisons appariées

| | Rapport de coût | Défauts livrés évités / paire | Coût par défaut livré évité |
| --- | --- | --- | --- |
| B face à C | ×3,17 [2,78 ; 3,65] | +0,067 [0 ; 0,20] | 3,79 $ (défini dans 64 % des rééchantillonnages) |
| C face à A | ×1,22 [1,16 ; 1,29] | 0 [−0,10 ; +0,10] | non défini |
| B face à A | ×3,86 [3,38 ; 4,42] | +0,067 [0 ; 0,17] | 4,10 $ (défini dans 88 % des rééchantillonnages) |

## Ce que ça dit

1. Sur de petits tickets isolés, les trois bras livrent juste : 2 tâches sur 15 seulement départagent les bras (T06,
   T14), aucune régression dans aucun bras.
2. Le contexte (C face à A) coûte 22 % de plus et ne change rien de mesurable.
3. La qualité imposée par les skills ATDD (B) coûte 3,2 fois plus que C et évite 2 défauts sur 30 paires : environ
   3,8 $ par défaut évité, avec un intervalle qui touche zéro défaut évité.
4. Ces tickets ne permettent pas de conclure sur la valeur de la qualité : trop petits et isolés pour que des tests
   protègent quoi que ce soit. D'où la v2 (gros tickets, fonctionnalité enchaînée, QA par navigateur, bras Q sans les
   skills ATDD).

## Limites

- Les tests cachés de 15 tâches sur 18 ont été écrits par le banc (règle des noms) ; ils acceptent toute solution
  raisonnable, ce qui favorise le plafond.
- L'empreinte du dossier `arms/` a changé en cours de lot (ajout du bras Q pour la v2) ; A, B et C sont inchangés.
- Durées mesurées sur une machine partagée avec la préparation de la v2 en fin de lot.
