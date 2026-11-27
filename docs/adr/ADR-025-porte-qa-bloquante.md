# ADR-025 — Porte de QA bloquante : on ne passe au ticket suivant qu'au vert

    statut : ACCEPTÉ — par le mandant le 06/11/2026 (« Ok j'accepte
             l'ADR-025, lance »), en réponse au projet de pré-enregistrement
             docs/pilot/experience-f-platform-qa-preenregistrement.md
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

## Spécification des tâches T86 et T87

Format calqué sur le cahier. Chaque bloc est la source verbatim de la carte de
spec de sa tâche, et `bench spec-lint` le vérifie contre ce fichier.

**T86 — La porte de QA bloquante**

Dépendances : T85. Livrables : champ de manifeste `qa_gate` ; contrôle complet de la période après chaque livraison (séquences ciblées de toutes les clauses en vigueur, flux différentiels, flux de fond s'il y en a) joué avec la graine de QA de la période ; rapport de QA écrit dans l'espace de travail hors de l'historique git ; session de correction `claude -p` neuve ; boucle jusqu'au vert sans plafond ; chaque tour persisté avec son numéro, les clauses rouges à son entrée, son commit et ses jetons ; reprise au premier tour non persisté.

Acceptation : `T86.A1` lancé par `bench pilot-conduct --provider claude-cli --live` avec le faux exécutable `claude` sur F-PLATFORM, deux bras et les périodes P1 à P3, avec un manifeste qui déclare `qa_gate` et un faux candidat qui casse une clause à la livraison de P2 puis la répare au deuxième tour de correction, P2 compte exactement trois sessions (tours 0, 1 et 2), aucune session de P3 ne démarre avant que le contrôle de P2 soit vert, chaque tour est persisté avec son numéro, les clauses rouges à son entrée, son commit et ses jetons, et le même faux candidat sans `qa_gate` donne une seule session par période ; `A2` le rapport de QA remis au tour 1 nomme exactement les clauses rouges du contrôle du tour 0, donne pour chacune son texte tel que `docs/spec.md` le donne et une séquence qui, rejouée seule par le banc contre le commit du tour 0, échoue au pas indiqué avec la réponse reçue indiquée, et ce rapport n'apparaît dans aucun commit du dépôt du candidat ni dans aucune notation ; `A3` le prompt de chaque session de correction est le prompt de livraison du même bras et de la même période, consigne de méthode comprise, suivi du texte de correction fixé qui nomme le rapport, et la session est lancée sans reprise de conversation, avec `--no-session-persistence` et l'isolation de T78 ; `A4` le processus de `bench pilot-conduct` tué pendant le tour 1 de P2 puis relancé garde le tour 0, rejoue le tour 1, ne laisse aucune période non notée, et le coût de P2 est la somme des jetons des tours persistés.

Commande : `pnpm verify:task T86`. PostgreSQL, le stockage objet et le faux exécutable `claude` sont requis ; aucun appel réel.

**T87 — La note de contrôle et le rapport de l'expérience F-PLATFORM-QA**

Dépendances : T86. Livrables : note de contrôle de chaque période, sur une graine jamais montrée au candidat, après la porte verte ; rapport par bras et par période ; calcul de D et G du pré-enregistrement avec la correction de Holm ; coût par feature.

Acceptation : `T87.A1` lancé par `bench pilot-conduct --provider claude-cli --live` avec le faux exécutable `claude` et `qa_gate`, la graine de contrôle de chaque période diffère de sa graine de QA, aucune séquence de la graine de contrôle n'apparaît dans un rapport de QA ni dans un prompt, et la note de contrôle de la période est celle du commit du dernier tour, celui qui a rendu la porte verte ; `A2` sur des données fabriquées dont les effets sont connus, le rapport retrouve D = ln(B/A sur P13–P24) − ln(B/A sur P1–P12) apparié par répétition, G = ln(B/A cumulé sur P1–P24) comparé par t de Welch aux valeurs de ln(B/A cumulé) de l'expérience 1 lues dans `docs/pilot/experience-reel-2026-11-03-f-platform.json`, leurs IC à 95 %, leurs p bruts et ajustés par Holm, et les décisions qui en découlent, tous calculés à la main, le coût d'une période étant la somme des jetons de tous ses tours ; `A3` le rapport donne, par bras et par période, le coût de livraison verte moyen, minimum et maximum, la part de ce coût passée en corrections, le nombre moyen et maximum de tours, les clauses rouges au tour 0 dont les régressions, et la note de contrôle, ainsi que le coût par clause du ticket et, par répétition, la pente de ln(jetons par clause) sur les périodes et son IC à 95 %.

Commande : `pnpm verify:task T87`. PostgreSQL, le stockage objet et le faux exécutable `claude` sont requis ; aucun appel réel.

## Historique

- 06/11/2026 : projet, d'après la demande du mandant et ses quatre
  décisions (rapport avec reproduction, sans plafond, session neuve,
  expérience 1 d'abord).
- 06/11/2026 : accepté par le mandant ; spécification de T86 et T87.
