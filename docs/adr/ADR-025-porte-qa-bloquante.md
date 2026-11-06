# ADR-025 — Porte de QA bloquante : on ne passe au ticket suivant qu'au vert

    statut : PROPOSÉ — en attente du mandant
    ouvert : 06/11/2026
    porte  : la conduite d'une période dans `bench pilot-conduct` (F-PLATFORM),
             le rapport de QA remis au candidat, le coût d'une période et le
             rapport de l'expérience
    origine : lecture des résultats F-PLATFORM-XL par le mandant (06/11/2026) :
              « L'agent ne doit PAS pouvoir avancer s'il y a des clauses qui ne
              fonctionnent plus. Il faut voir le contrôle du banc comme une
              sorte de QA, si c'est rouge => on doit corriger pour tout
              repasser au vert avant. »

## Ce que les expériences 1 et XL ne mesurent pas

Dans les deux expériences, le candidat livre une période et le banc la note
en silence. La période suivante part du dépôt laissé, clauses cassées
comprises, et le candidat n'en sait rien. À P24, 12 à 14 clauses en moyenne
ont régressé dans chaque bras ou cellule. Le coût mesuré est donc celui d'un
agent qui livre **sans QA**. Ce n'est pas le coût du développement réel, où
une livraison rouge revient au développeur.

Ce manque peut changer les conclusions. Dans l'expérience XL, la base Q− coûte
30 % de moins que Q+ à justesse égale, parce que l'agent y va au plus court.
Si chaque livraison doit être verte, ce raccourci se paie en corrections, et
les tests et le découpage de Q+ peuvent devenir rentables.

## Décision

Décisions du mandant du 06/11/2026 : rapport « clauses + reproduction »,
« sans plafond », « session neuve », « expérience 1 seulement » d'abord.

1. **Une porte de QA après chaque livraison.** Après la session d'une
   période, le banc exécute le contrôle complet de cette période :
   - les séquences ciblées de toutes les clauses en vigueur ;
   - les flux différentiels ;
   - les flux de fond, quand le scénario en a.

   Le contrôle est joué avec la graine de QA de la période. La porte est
   **verte** si tout est satisfait, **rouge** sinon.
2. **Rouge : rapport de QA et session de correction.** Le banc écrit un
   rapport de QA dans le dépôt de travail, hors de l'historique git. Le
   candidat ne peut pas le committer, et il n'entre pas dans la notation.
   Pour chaque clause en échec, le rapport donne :
   - l'identifiant et le texte de la clause, tels que `docs/spec.md` les
     donne ;
   - une séquence qui échoue, reproductible : les requêtes du protocole dans
     l'ordre, jusqu'au pas en échec compris, avec, pour ce pas, la réponse
     attendue et la réponse reçue.

   Le banc lance ensuite une **session `claude -p` neuve**
   (`--no-session-persistence`, sans la conversation précédente), avec la
   même configuration que la livraison :
   - même modèle, même effort, même isolation ;
   - pour le bras B, la même consigne de méthode.

   Son prompt dit que la QA a trouvé des clauses en échec, nomme le rapport et
   demande de corriger. Le ticket reste celui de la période.
3. **Pas de plafond (décision du mandant).** On recommence le contrôle, et une
   session de correction si c'est encore rouge, jusqu'au vert. La période
   suivante ne démarre qu'à ce moment. Garde-fou de surveillance, sans arrêt :
   au-delà de 10 corrections pour une même période, l'orchestrateur prévient
   le mandant.
4. **Le coût d'une période est le coût de la livraison verte** : somme des
   jetons de la session de livraison et de toutes ses sessions de correction.
   Le banc enregistre chaque session séparément, avec :
   - le numéro du tour : 0 pour la livraison, puis 1, 2, … ;
   - les clauses rouges à l'entrée du tour ;
   - le commit laissé.
5. **Une note de contrôle indépendante.** Le candidat voit des séquences de la
   graine de QA ; il pourrait corriger les reproductions sans corriger la
   règle. Une fois la porte verte, le banc note donc la période une seconde
   fois avec une graine jamais montrée, comme il le fait aujourd'hui. Cette
   note ne bloque rien. Elle est rapportée comme mesure de justesse « hors
   QA ».
6. **La reprise reste sans trou (T79).** Un redémarrage du conteneur au
   milieu d'un tour rejoue ce tour. Les tours déjà persistés sont gardés, et
   la boucle reprend au premier tour non persisté.
7. **Rapport.** Par bras ou cellule et par période, le rapport donne :
   - le coût de livraison verte, ventilé en livraison et corrections ;
   - le nombre de tours ;
   - les clauses rouges au tour 0, dont les régressions ;
   - la note de contrôle.

   Les critères de l'expérience se calculent sur le coût de livraison verte.

## Ce qui ne change pas

Le cahier, les racines gelées et les tickets restent intacts. Les séquences
du contrôle sont celles que le banc génère déjà. La porte ne fait que les
rejouer plus tôt et en montrer certaines au candidat. Les expériences 1 et XL
gardent leurs résultats : elles mesuraient le coût d'un agent qui livre sans
QA.

## Tâches (spécifiées à l'acceptation)

| Tâche | Objet |
|---|---|
| T86 | Porte de QA dans `bench pilot-conduct` : contrôle après livraison, rapport de QA (clauses + reproduction), session de correction neuve, boucle jusqu'au vert, enregistrement par tour, reprise sans trou |
| T87 | Note de contrôle sur graine non montrée, et rapport : coût de livraison verte, tours, clauses rouges au tour 0, critères du pré-enregistrement |

## Historique

- 06/11/2026 : projet, d'après la demande du mandant et ses quatre
  décisions (rapport avec reproduction, sans plafond, session neuve,
  expérience 1 d'abord).
