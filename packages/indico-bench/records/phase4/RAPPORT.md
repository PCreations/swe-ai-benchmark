# Banc Indico v1 — rapport du lot principal (30 novembre 2026)

15 tâches réelles d'Indico (petits tickets : 2 à 77 lignes de Python dans la PR de référence) × 3 bras × 2
répétitions = 90 runs, Sonnet 5.5 effort medium, ordre mélangé. 90 runs valides ; 4 tentatives invalides, toutes dues au
quota (429), rejouées. Analyse descriptive appariée (même tâche, même répétition), intervalles à 95 % par
rééchantillonnage des tâches (10 000 tirages). Pas de règle à seuils (décision du 30 novembre).

## Par bras (moyennes par run)

| | A · agent seul | C · contexte | B · contexte + qualité |
| --- | --- | --- | --- |
| Coût | 0,095 $ | 0,116 $ | 0,369 $ |
| Durée | 0,3 min | 0,6 min | 2,5 min |
| Livraison complète (tous tests cachés, 0 régression) | 93 % (28/30) | 93 % (28/30) | 100 % (30/30) |
| Tests cachés échoués | 0,067 | 0,067 | 0 |
| Régressions | 0 | 0 | 0 |
| Défauts trouvés par l'agent lui-même | 0 | 0 | 0,53 |
| Défauts relevés à la relecture | 4,0 | 4,1 | 5,6 |
| Note de relecture /12 | 7,4 | 7,5 | 4,6 |

## Comparaisons appariées

| | Rapport de coût | Défauts testés évités / paire | Défauts livrés évités / paire (avec relecture) | Écart de note de relecture |
| --- | --- | --- | --- | --- |
| B face à C | ×3,17 [2,78 ; 3,65] | +0,067 [0 ; 0,20] | −1,5 [−2,07 ; −0,90] | −2,8 [−3,4 ; −2,3] |
| C face à A | ×1,22 [1,16 ; 1,29] | 0 [−0,10 ; 0,10] | −0,1 [−0,33 ; +0,17] | +0,1 [−0,2 ; +0,4] |
| B face à A | ×3,86 [3,38 ; 4,42] | +0,067 [0 ; 0,17] | −1,6 [−2,17 ; −0,97] | −2,7 [−3,4 ; −2,0] |

Coût par défaut testé évité (B face à C) : 3,79 $ (2 défauts évités sur 30 paires, intervalle compatible avec zéro).
Coût par défaut livré évité, relecture comprise : non défini (B en livre davantage).

## Ce que ça dit

1. Sur de petits tickets isolés, les trois bras livrent juste : 2 tâches sur 15 seulement départagent les bras sur les
   tests (T06, T14). Aucune régression dans aucun bras.
2. Le contexte (C face à A) coûte 22 % de plus et ne change rien de mesurable.
3. La qualité telle qu'imposée (B : skills TypeScript à quatre couches) coûte 3,2 fois plus que C. Elle évite au mieux
   un défaut testé toutes les 15 paires (intervalle compatible avec zéro) et elle est pénalisée à la relecture (périmètre,
   conventions) : l'échafaudage de tests d'acceptation est jugé étranger au projet.
4. Ces tickets ne permettent pas de conclure sur la valeur de la qualité : ils sont trop petits et isolés pour que des
   tests protègent quoi que ce soit. D'où la v2 (gros tickets, fonctionnalité enchaînée, QA par navigateur, bras Q).

## Limites

- Relecture non aveugle pour B (la méthode se voit dans le code).
- Les tests cachés de 15 tâches sur 18 ont été écrits par le banc (règle des noms) ; ils acceptent toute solution
  raisonnable, ce qui favorise le plafond.
- L'empreinte du dossier `arms/` a changé en cours de lot (ajout du bras Q pour la v2) ; A, B et C sont inchangés.
- Durées mesurées sur une machine partagée avec la préparation de la v2 en fin de lot.
