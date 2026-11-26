# ADR-028 — F-PLATFORM-NET : bras Haiku 5.5, tarif par requête et garde-fou par période

    statut : ACCEPTÉ — par le mandant le 26/11/2026 (« J'accepte
             l'ADR-028, effort high »)
    ouvert : 26/11/2026
    porte  : deux bras sur Claude Haiku 5.5 (HK-T et HK-H) comparés au
             témoin T de F-PLATFORM-NET, le tarif de Haiku 5.5 avec son
             palier de contexte long appliqué requête par requête, et un
             garde-fou par période qui arrête une trajectoire trop chère ou
             qui ne converge pas
    origine : demandes du mandant du 26/11/2026 (« comparer aussi avec un
              model genre Haiku 5.5 […] avec un garde-fou […] 1.5 fois le
              coût de T sur chaque période », « un H avec Haiku 5.5 serait
              moins cher qu'un T aussi, à tester »), puis ses réponses :
              consigne de raisonnement abandonnée, arrêt de la trajectoire
              au garde-fou, arrêt de T et H après T rep8

## Pourquoi un ADR

L'expérience F-PLATFORM-NET (ADR-027) a montré, sur 7 paires, que le bras H
(méthode ATDD et hook de tests) coûte environ 1,5 fois le témoin T pour une
qualité finale identique, fixée par la porte de QA. Avec Sonnet 5.5, le
harness ne réduit presque pas les corrections : il paraît redondant avec la
porte.

La porte fixe la qualité ; ce montage mesure donc bien le coût pour
atteindre le vert. Il peut trancher une autre question : **un modèle
beaucoup moins cher atteint-il le même vert pour moins cher que T, et le
harness aide-t-il un modèle plus faible ?**

Le banc sait déjà donner à un bras son propre modèle (extension du bras O).
Il ne sait pas :
- chiffrer Haiku 5.5 : son tarif dépend de la longueur du prompt de chaque
  requête (au-delà de 100 000 jetons, tout est 5 fois plus cher), et la
  table actuelle n'a qu'un tarif par modèle ;
- arrêter une trajectoire : aujourd'hui le budget est illimité et les
  corrections ne sont pas plafonnées, ce qui suffit avec Sonnet (2
  corrections par période au plus) mais pas avec un modèle qui pourrait ne
  jamais converger.

## Décision

### Bras

- **HK-T** : Claude Haiku 5.5, sans consigne de méthode (comme T).
- **HK-H** : Claude Haiku 5.5, avec la consigne de méthode et le hook de
  tests de H, à l'identique.
- Aucune consigne de « réflexion par étape » : Haiku 5.5 raisonne nativement
  (raisonnement adaptatif actif par défaut).
- Effort : `high` pour les deux bras (tranché par le mandant),
  porté par `arms[i].model` ; T reste à `medium`. Le bras Haiku est donc
  « modèle + effort », et c'est ainsi qu'il sera nommé dans le rapport.
- Même scénario, même porte, mêmes graines que T rep1 à rep5 : HK-T rep k et
  HK-H rep k sont appariés à T rep k.

### Tarif

`claude-haiku-5-5`, en dollars par million de jetons, d'après la page des
prix d'Anthropic lue le 26/11/2026 :

| | ≤ 100 000 jetons | > 100 000 jetons |
|---|---|---|
| entrée | 0,10 | 0,50 |
| écriture de cache (1 h) | 0,20 | 1 |
| lecture de cache | 0,01 | 0,05 |
| sortie | 0,50 | 2,50 |

La longueur du prompt d'une requête compte tous ses jetons d'entrée,
lectures et écritures de cache comprises ; chaque requête est chiffrée
seule. Le prix d'une trajectoire est donc la somme, appel par appel, du
grand livre de T90, jamais le tarif appliqué à une somme.

Sur les 2 974 appels de T rep1 à rep8, 1,6 % dépassent 100 000 jetons
(prompt médian 42 000) ; aux tarifs Haiku, les mêmes jetons auraient coûté
5,15 $ au lieu de 78,00 $, soit 15 fois moins.

### Garde-fou

- Par période, deux plafonds ; le premier atteint l'emporte :
  - **coût** : 1,5 × le coût moyen de T sur cette période (livraison et
    corrections, tarif Sonnet), moyenne sur T rep1 à rep8, figé dans un
    fichier dont l'empreinte sha256 est portée par le manifeste ;
  - **corrections** : 10 au plus.
- Le plafond est vérifié **entre deux sessions** (livraison, puis chaque
  correction) : une session n'est jamais interrompue en cours ; son
  dépassement éventuel est compté à son coût réel.
- Plafond atteint : la trajectoire s'arrête à cette période, avec une
  marque persistée qui nomme la période et le plafond (coût ou
  corrections) ; ses périodes suivantes ne sont pas jouées ; la conduite
  passe à la trajectoire suivante.

### Critères (pré-enregistrés à part, avant toute session)

- Taux d'achèvement de chaque bras Haiku (trajectoires arrivées à P24 sans
  garde-fou).
- E₆ = ln(prix HK-T / prix T), E₇ = ln(prix HK-H / prix HK-T),
  E₈ = ln(prix HK-H / prix T), appariés par répétition, sur les paires
  complètes, t apparié bilatéral et Holm sur la famille des trois.
- Descriptifs : corrections par période, pente du prix par feature, part des
  requêtes au-delà de 100 000 jetons, raisons d'arrêt.

### Tâche

**T96 — Bras Haiku 5.5 : tarif par requête et garde-fou par période**

Dépendances : T95. Livrables : tarif `claude-haiku-5-5` à deux paliers
appliqué requête par requête ; manifeste `arms[i].guardrail` (`caps_file`,
`caps_sha256`, `max_corrections`) ; vérification entre deux sessions,
arrêt de la trajectoire et marque persistée ; rapport `net_analysis` qui
rend les bras Haiku, leur taux d'achèvement et leurs raisons d'arrêt.

Acceptation : `T96.A1` sur des appels fabriqués de part et d'autre de
100 000 jetons de prompt, lectures et écritures de cache comprises, le prix
d'une trajectoire Haiku est celui calculé à la main appel par appel, et un
modèle absent de la table reste une erreur ; `A2` lancé par
`bench pilot-conduct --provider claude-cli --live` avec le faux exécutable
`claude`, une trajectoire dont le coût dépasse le plafond de sa période
après une session, ou qui atteint `max_corrections`, s'arrête à cette
période avec une marque qui nomme la période et le plafond, n'en joue
aucune autre, et la trajectoire suivante démarre ; une trajectoire sous les
plafonds se déroule exactement comme sans garde-fou ; `A3` un fichier de
plafonds dont l'empreinte diffère du manifeste, ou auquel manque une
période, fait refuser la campagne avant toute session, et le rapport rend
pour chaque bras Haiku son taux d'achèvement et, pour chaque trajectoire
arrêtée, la période et le plafond atteint.

Commande : `pnpm verify:task T96`. PostgreSQL, le stockage objet et le faux
exécutable `claude` sont requis ; aucun appel réel.

## Coût attendu

À jetons égaux, Haiku coûte environ 15 fois moins que T (environ 0,65 $ au
lieu de 9,75 $ par trajectoire). Si Haiku consomme 2 à 3 fois plus de
jetons que T, une trajectoire coûte de l'ordre de 1,5 à 2 $, soit 15 à 20 $
pour 5 répétitions de chaque bras. Le garde-fou borne le pire cas à
1,5 × le coût de T par période, soit environ 15 $ par trajectoire. La durée
d'une trajectoire Haiku est inconnue.

## Questions tranchées

1. Effort des bras Haiku : `high`, tranché par le mandant à l'acceptation
   (`xhigh` écarté).
2. Nombre de répétitions : 5 par bras, comme proposé par cet ADR accepté ;
   une extension à 10 demanderait une nouvelle décision du mandant.

## Hors champ

- Les bras M et A, reportés depuis le 24/11, et les répétitions 8 à 10 de H.
- Une QA échantillonnée ou retirée, pour mesurer les défauts que seul le
  harness attraperait : un ADR ultérieur si le mandant le souhaite.
