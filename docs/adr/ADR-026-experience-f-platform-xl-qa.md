# ADR-026 — F-PLATFORM-XL-QA : la porte de QA sur la grosse base

    statut : ACCEPTÉ — par le mandant le 09/11/2026 (« J'accepte
             l'ADR-026, lance »)
    ouvert : 09/11/2026
    porte  : le rapport de l'expérience XL sous porte de QA (coût de
             livraison verte par cellule, hypothèses, Holm) et la conduite
             d'une campagne qui déclare à la fois `xl_cells` et `qa_gate`
    origine : demande du mandant du 09/11/2026 : « Lance la même expérience QA
              sur la base XL »

## Pourquoi un ADR

Le banc sait déjà faire les deux moitiés :
- partir d'une base gelée à P13 (T82, ADR-024) ;
- bloquer chaque période jusqu'au vert (T86, ADR-025).

Les bases Q+ et Q− sont vertes à P12 : 1 sur chaque clause active, aucune
régression (T84.A1). La porte peut donc s'y appliquer dès P13.

Mais lancer la campagne telle quelle donnerait des chiffres faux :

1. **Le rapport XL (T85) ne compte que la livraison.** Il lit le jeton de la
   ligne notée de chaque période, pas les tours de correction persistés dans
   `bench_qa_gate_turns`. Sous QA, E₁ et E₂ seraient calculés sur un coût qui
   ignore toutes les corrections.
2. **Le rapport QA (T87) ne connaît que les bras A et B, sur P1–P24.** Ses
   tests D et G n'ont pas de sens sur des cellules qui partent de P13.

## Décision proposée

1. **Même dispositif que F-PLATFORM-XL, plus la porte de l'ADR-025.**
   - Trois cellules, de P13 à P24 :
     - A·Q+ : consigne naturelle, base modulaire et testée ;
     - A·Q− : consigne naturelle, base monolithique et sans tests ;
     - B·Q+ : consigne ATDD + SOLID, base Q+.
   - Mêmes prompts octet pour octet, Sonnet 5.5, effort medium.
   - La porte est la même que dans l'expérience F-PLATFORM-QA : rapport avec
     clauses et reproductions, flux de fond compris, session neuve par
     correction, aucun plafond, note de contrôle sur une graine jamais montrée.
   - Les trois cellules d'une même répétition partagent la graine de QA et la
     graine de contrôle.
2. **Coût d'une période : coût de livraison verte**, soit les jetons de la
   livraison et de toutes ses corrections, comme dans l'ADR-025.
3. **Hypothèses, comparées aux mêmes cellules sans QA (expérience XL).**
   - **H1 — la qualité héritée paie-t-elle quand il faut livrer vert ?**
     E₁ᴽ = ln(coût A·Q− / coût A·Q+), apparié par répétition, sur P13–P24.
     Sans QA, E₁ valait −0,358 (Q− 30 % moins cher). Si les tests et le
     découpage de Q+ épargnent des corrections, E₁ᴽ est plus grand que E₁.
     Test : t de Welch, bilatéral, contre les 10 valeurs de E₁ de
     l'expérience XL.
   - **H2 — la discipline paie-t-elle à l'échelle sous QA ?**
     E₂ᴽ = ln(coût B·Q+ / coût A·Q+), par répétition. Sans QA, E₂ valait
     0,290. Test : t de Welch, bilatéral, contre les 10 valeurs de E₂ de
     l'expérience XL.
   - Holm sur les deux tests (α global 0,05). On rapporte aussi le signe de
     E₁ᴽ et de E₂ᴽ eux-mêmes, avec leur IC : E₁ᴽ > 0 voudrait dire que la
     base de qualité devient moins chère, et E₂ᴽ < 0 que la discipline
     devient moins chère.
4. **Critères secondaires**, ceux de l'expérience F-PLATFORM-QA, par
   cellule :
   - tours et part des corrections ;
   - clauses rouges à la livraison ;
   - note de contrôle et écart avec la porte ;
   - coût par feature et comparaison avec l'expérience XL ;
   - coût au tarif public ;
   - qualité du code à P24 ;
   - note de fond.
5. **Taille** : même règle que l'ADR-025.
   - Un passage court (1 répétition par cellule), puis un passage de variance
     (3 répétitions par cellule).
   - R est la plus petite valeur qui donne 80 % de puissance pour un écart de
     ln(1,15) sur H1 et H2, avec un minimum de 10.
   - Au-delà de 20, le mandant est consulté.
6. **Dossiers temporaires du candidat.** Au cours de l'expérience
   F-PLATFORM-QA, le disque s'est rempli de dossiers laissés par les suites
   de tests du candidat. Le banc donnera à chaque session un `TMPDIR` propre
   dans son espace de travail, vidé après la session. Le candidat ne voit
   aucune différence, sinon que ses dossiers temporaires sont ailleurs.

## Spécification des tâches T88 et T89

Format calqué sur le cahier. Chaque bloc est la source verbatim de la carte de
spec de sa tâche, et `bench spec-lint` le vérifie contre ce fichier.

**T88 — Le rapport de l'expérience F-PLATFORM-XL sous porte de QA**

Dépendances : T87. Livrables : conduite d'une campagne dont le manifeste déclare à la fois `xl_cells` et `qa_gate` (porte de QA de T86 et note de contrôle de T87 dans chaque cellule, de `start_period` à P24, depuis la base gelée de chaque cellule) ; rapport `xl_qa_analysis` ; coût de livraison verte par cellule ; calcul de E₁ᴽ et E₂ᴽ du pré-enregistrement avec la correction de Holm ; critères secondaires par cellule.

Acceptation : `T88.A1` lancé par `bench pilot-conduct --provider claude-cli --live` avec le faux exécutable `claude` sur trois cellules qui portent chacune sa base, deux répétitions, `start_period` 13, P13 à P15, avec un manifeste qui déclare `xl_cells` et `qa_gate` et un faux candidat qui casse une clause à la livraison de P14 dans une cellule puis la répare au premier tour de correction, aucune session ne démarre avant P13, la session de P13 de chaque trajectoire part de l'archive de la base de sa cellule, la porte de P14 de cette cellule compte exactement deux tours et joue les flux de fond, aucune session de P15 de cette trajectoire ne démarre avant que la porte de P14 soit verte, les trois cellules d'une même répétition reçoivent la même graine de QA et la même graine de contrôle à chaque période, et le même manifeste sans `qa_gate` produit `xl_analysis` sans `xl_qa_analysis` ; `A2` sur des données fabriquées dont les effets sont connus, le rapport retrouve, le coût d'une période étant la somme des jetons de tous ses tours, E₁ᴽ = ln(coût A·Q− / coût A·Q+) apparié par répétition et E₂ᴽ = ln(coût B·Q+ / coût A·Q+) par répétition sur P13–P24, chacun comparé par t de Welch aux dix valeurs de E₁ et de E₂ de l'expérience XL lues dans `docs/pilot/experience-reel-2026-11-06-f-platform-xl.json`, leurs IC à 95 %, les différences et leurs IC à 95 %, les p bruts et ajustés par Holm, et les décisions qui en découlent, tous calculés à la main ; `A3` le rapport donne, par cellule et par période, le coût de livraison verte moyen, minimum et maximum, le coût de la seule livraison, la part de ce coût passée en corrections, le nombre moyen et maximum de tours, les clauses rouges au tour 0 dont les régressions, la note de contrôle, la note de fond, le coût par clause du ticket et le coût annoncé en dollars de tous les tours, ainsi que, par répétition, la pente de ln(jetons par clause) sur les périodes et son IC à 95 %.

Commande : `pnpm verify:task T88`. PostgreSQL, le stockage objet et le faux exécutable `claude` sont requis ; aucun appel réel.

**T89 — Un dossier temporaire propre à chaque session du candidat**

Dépendances : T88. Livrables : variable `TMPDIR` (et `TMP`, `TEMP`) de chaque session `claude -p` du candidat, livraison et corrections, pointée sur un dossier propre à la session, sous l'espace de travail de la trajectoire et hors de l'arbre suivi par git ; dossier vidé à la fin de la session, qu'elle réussisse ou non ; environnement et prompt inchangés par ailleurs.

Acceptation : `T89.A1` lancé par `bench pilot-conduct --provider claude-cli --live` avec le faux exécutable `claude` et `qa_gate`, un faux candidat qui écrit des fichiers et des dossiers dans `$TMPDIR` à chaque session, livraison et correction, ne laisse aucun de ces fichiers dans le `/tmp` de l'hôte ni dans aucun commit du dépôt du candidat, et le dossier de chaque session est vide ou absent après la session ; `A2` chaque session reçoit un `TMPDIR` distinct, situé sous l'espace de travail de sa trajectoire, et, hors `TMPDIR`, `TMP` et `TEMP`, son environnement et son prompt sont identiques octet pour octet à ceux qu'elle reçoit sans T89 ; `A3` une session qui échoue ou dont le processus est tué laisse elle aussi son dossier vidé avant la session suivante.

Commande : `pnpm verify:task T89`. PostgreSQL, le stockage objet et le faux exécutable `claude` sont requis ; aucun appel réel.

## Coût attendu

- L'expérience XL a coûté 400 M de jetons pour 30 trajectoires de 12
  périodes.
- Dans l'expérience F-PLATFORM-QA, la QA a ajouté de 17 à 44 % selon le bras.
  Sur la grosse base, on peut compter 1,2 à 1,6 fois l'expérience XL, soit
  500 à 650 M de jetons pour R = 10. S'y ajoutent les deux passages préalables
  (environ 150 M) et le risque de longues boucles de correction, puisqu'il n'y
  a pas de plafond.
- Le tout se fait sur le forfait du mandant.

## Hors champ

- **Arrêt de `pilot-conduct` du 07/11 dans l'expérience F-PLATFORM-QA.**
  L'hypothèse est que le candidat a tué un processus du banc. L'isoler
  davantage, par exemple avec un utilisateur distinct, serait un autre ADR.
- **Défaut de sortie standard du candidat.** C'est un comportement du
  candidat, mesuré tel quel.

## Historique

- 09/11/2026 : proposé, puis accepté par le mandant (« J'accepte l'ADR-026,
  lance ») ; tâches T88 et T89.
