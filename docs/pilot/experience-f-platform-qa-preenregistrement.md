# Expérience F-PLATFORM-QA — pré-enregistrement

    statut : FIGÉ le 06/11/2026, avant la première session de
             l'expérience. Conception arrêtée par le mandant le 06/11/2026
             (« Ok j'accepte l'ADR-025, lance ») ; ADR-025 accepté.
    rédigé le : 06/11/2026, à la suite de la demande du mandant : « L'agent ne
             doit PAS pouvoir avancer s'il y a des clauses qui ne fonctionnent
             plus »
    suite de : experience-f-platform-resultats.md (expérience 1) et
             experience-f-platform-xl-resultats.md
    code : 673ed599016696738709c628c0cc931c67af2e91 (88/88 tâches prouvées
             à HEAD par `bench resume`, sortie 3)
    R : 26, choisi par le mandant (« Va pour 26, lance ») ; voir « Taille
             fixée »

## Pourquoi cette expérience

Dans l'expérience 1, le candidat livre chaque période sans retour. À P24, il
a laissé environ 13 régressions, et la période suivante part de ce dépôt
cassé. Le coût mesuré est celui d'un agent sans QA.

Cette expérience refait l'expérience 1 à l'identique, avec une seule
différence : une **porte de QA bloquante** (ADR-025). Une période n'est
terminée que lorsque toutes les clauses en vigueur passent. Le coût d'une
période devient le **coût de livraison verte** : la livraison plus toutes
les corrections nécessaires.

## Questions

- **Q1.** Quand il faut livrer vert, la discipline ATDD + SOLID finit-elle
  par payer au fil des périodes ? Dans l'expérience 1, son surcoût
  augmentait.
- **Q2.** La porte de QA réduit-elle le surcoût global de la discipline ?
  Les tests du bras B peuvent lui épargner des corrections que le bras A
  paiera.

## Dispositif

Identique à l'expérience 1 :
- scénario F-PLATFORM, P1 à P24, dépôt-projet vierge au départ ;
- bras A (consigne naturelle) et B (« développe en ATDD et respecte les
  principes SOLID », mot pour mot) ;
- Sonnet 5.5, effort medium, `claude -p` sans historique, isolation T78.

S'y ajoute la porte de QA de l'ADR-025 :
- rapport avec clauses et reproductions ;
- session de correction neuve ;
- **pas de plafond** sur le nombre de corrections (décision du mandant) ;
- note de contrôle sur une graine jamais montrée.

Au sein d'une répétition, les deux bras partagent la graine de QA et la graine
de contrôle.

## Critères principaux

Coût d'une période : coût de livraison verte, soit le total des jetons de la
livraison et de toutes ses corrections.

**H1 — la discipline paie-t-elle sous QA ?**
D = ln(B/A sur P13–P24) − ln(B/A sur P1–P12), apparié par répétition, comme
dans l'expérience 1. Si la discipline réduit le coût des évolutions futures,
D < 0. Test : t apparié, bilatéral.

**H2 — la QA réduit-elle le surcoût de la discipline ?**
G = ln(B/A cumulé sur P1–P24), par répétition, comparé aux 10 valeurs de
ln(B/A cumulé) de l'expérience 1, lues dans
`experience-reel-2026-11-03-f-platform.json` (rapport moyen 2,03). Si les
tests de B lui épargnent des corrections, G est inférieur. Test : t de Welch,
bilatéral.

Les deux tests sont corrigés par Holm (α global = 0,05). On donne l'IC à 95 %
de chaque effet et, en contrôle, le rééchantillonnage de T33.

Lecture fixée d'avance :
- **D < 0 et significatif** : sous QA, la discipline devient rentable avec le
  temps. Le résultat de l'expérience 1 tenait à l'absence de QA.
- **G plus petit et significatif** : la QA fait payer au bras A une partie de
  ce que B payait d'avance.
- **B/A < 1 à P24** : la discipline est moins chère au total. Ce constat est
  rapporté à part.
- **H1 et H2 non rejetées** : la porte de QA ne change pas le verdict de
  l'expérience 1.

## Critères secondaires (descriptifs)

- Par bras et par période :
  - nombre de tours de correction ;
  - part du coût passée en corrections ;
  - clauses rouges à la livraison (tour 0), dont les régressions.
- Note de contrôle (graine non montrée) : clauses satisfaites et régressions.
  L'écart avec la porte mesure les corrections faites « pour la QA » plutôt
  que pour la règle.
- Coût en jetons par feature : coût moyen, minimum et maximum par ticket, coût
  par clause du ticket, pente de ln(jetons par clause), comparaison feature
  par feature avec l'expérience 1.
- Mesures de qualité du code, structure du coût, coût au tarif public.
- Période ayant demandé le plus de tours, et ce qui bloquait.

## Taille

Avant l'expérience, deux passages qui n'entrent pas dans l'analyse :
1. un **passage court** (1 répétition par bras), qui mesure le nombre réel de
   tours et le coût d'une livraison verte ;
2. un **passage de variance** (3 répétitions par bras).

R est ensuite fixé par la règle suivante, appliquée avant la première session
de l'expérience :
- R est la plus petite valeur qui donne 80 % de puissance pour détecter
  |D| = ln(1,15), avec l'écart-type observé ;
- **avec au minimum R = 10** ;
- si la règle demande plus de 20 répétitions, le mandant est consulté.

Ordre de grandeur : l'expérience 1 a coûté 208 M de jetons (A 68 M, B 140 M).
Avec les corrections, il faut compter 1,5 à 3 fois plus, soit 300 à 600 M de
jetons, sur le forfait du mandant. Sans plafond, une période bloquée peut
coûter beaucoup plus. Au-delà de 10 corrections pour une période,
l'orchestrateur prévient le mandant, sans arrêter la trajectoire.

## Taille fixée (06/11/2026)

Passages préalables, hors analyse :

| Passage | Campagne | Sessions de livraison | D par répétition | G par répétition |
|---|---|---|---|---|
| court | `f-platform-qa-court-1` | 48/48 | −0,131 | 0,592 |
| variance | `f-platform-qa-var-1` | 144/144 | 0,023 ; −0,460 ; −0,311 | 0,921 ; 0,641 ; 0,616 |

Corrections : 1 à 4 par trajectoire, et jamais plus de 2 tours pour une
période. Coût moyen d'une trajectoire au passage de variance : 7,9 M de
jetons pour A, 16,4 M pour B.

Écart-type observé de D au passage de variance : **0,247** (n = 3), trois fois
celui de l'expérience XL.

Application de la règle, t apparié bilatéral, |D| = ln(1,15) = 0,1398,
puissance estimée par simulation (20 000 tirages, graine fixe) :
- au seuil 0,05 : 26 répétitions (puissance 0,804) ;
- au seuil 0,025, plus prudent puisque Holm peut l'imposer : 32 répétitions
  (puissance 0,806).

La règle demande plus de 20 répétitions, donc le mandant a été consulté. On
lui a présenté 10, 20, 26 et 32 répétitions, avec le coût et la puissance de
chaque option. Il a retenu **R = 26** (« Va pour 26, lance »). Au seuil 0,025,
la puissance pour |D| = ln(1,15) est donc un peu inférieure à 80 %.

Coût attendu : environ 24 M de jetons par répétition (A et B), soit environ
630 M de jetons pour les 52 trajectoires (1 248 livraisons, plus les
corrections).

Ces chiffres préalables ne sont pas des résultats : leur signe (D < 0) ne
modifie ni les hypothèses, ni les tests, ni la lecture fixée d'avance.

## Conduite

- `bench pilot-conduct --provider claude-cli --live --mode live`, depuis une
  copie de travail figée au commit fixé plus haut. L'isolation (T78), la
  reprise (T79) et la calibration (T77) restent en vigueur.
- Un tour interrompu par un redémarrage du conteneur est rejoué, et seul le
  tour persisté est compté. Le nombre de reprises est rapporté.
- Aucune répétition n'est écartée après coup. Toute déviation est rapportée.

## Limites connues d'avance

- **La QA montre des séquences du banc.** Le candidat peut corriger la
  reproduction sans corriger la règle. La note de contrôle mesure cet effet,
  mais elle ne l'empêche pas.
- **Une QA parfaite.** Le contrôle rejoue chaque clause en vigueur, ce
  qu'aucune QA réelle ne fait. Le coût mesuré est celui d'une livraison
  vraiment verte, pas celui d'une QA humaine.
- **Petit projet.** Ce sont les conditions de l'expérience 1. La même porte
  sur la base XL est une étape suivante possible.

## Historique

- 06/11/2026 : projet, d'après la demande du mandant et ses décisions du
  même jour (rapport avec reproduction, sans plafond, session neuve,
  expérience 1 d'abord).
- 06/11/2026 : ADR-025 accepté par le mandant ; tâches T86 et T87.
- 06/11/2026 : passages court et de variance faits ; la règle demande R = 26
  (seuil 0,05) ou 32 (seuil 0,025) ; le mandant, consulté, retient R = 26 ;
  texte figé au commit de code 673ed59.
