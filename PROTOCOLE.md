# Protocole « sans filet » — v0.2 (brouillon, non gelé)

Statut : brouillon du 27 novembre 2026, révisé après lecture des six
expériences de la branche `claude/gallant-fermi-51jlsx`. Rien n'est gelé.
Échéances : premières tendances le 2 décembre, étude terminée le 16 décembre.

## 1. Ce que les expériences passées ont déjà établi

| Expérience | Résultat |
|---|---|
| SlopCodeBench, ATDD imposé | Justesse inchangée, coût × 1,7 à 4,1 |
| F-PLATFORM, sans porte | Méthode × 2, justesse inchangée |
| F-PLATFORM-QA et NET, porte bloquante | Méthode × 1,46 en tokens, autant de corrections |
| F-PLATFORM-XL, base de 40 000 lignes | Base « sale » 26 à 30 % moins chère que la base « propre », avec ou sans porte |

L'idée d'une base propre moins chère à faire évoluer a donc déjà été testée, et
réfutée dans ce cadre. Le protocole ne la rejoue pas.

## 2. Ce que ces six expériences ont en commun

Trois choses qui n'existent pas dans un vrai projet, et qui rendent les tests
et la structure redondants par construction :

1. **Une spécification consolidée, complète et à jour, réécrite à chaque
   période.** L'agent n'a jamais besoin de retrouver dans le code ou dans les
   tests ce que le logiciel est censé faire : on le lui redonne. Or c'est le
   premier rôle d'une suite de tests dans la durée.
2. **Un retour parfait ou nul.** Soit une porte qui rejoue toutes les règles et
   fournit la reproduction, soit aucun retour. Jamais un retour partiel, tardif
   et sans reproduction.
3. **Un désordre fabriqué.** La base « sale » de XL est la base propre dont on a
   fusionné les fichiers et retiré les tests : même logique, mêmes noms, mêmes
   commentaires. Les 40 000 lignes sont des modules de fond qu'aucun ticket ne
   touche. Ce n'est ni de la duplication, ni de l'incohérence, ni des défauts
   latents ; et de gros fichiers coûtent moins d'appels de lecture à un agent.

## 3. Question

Quand le code est la seule mémoire du produit et que les défauts ne reviennent
qu'en partie et en retard, la discipline réduit-elle le stock de défauts et le
coût de remise en état, assez pour payer son surcoût ?

- **H-dette** : au même âge, un dépôt construit sous discipline coûte moins
  cher à remettre entièrement au vert.
- **H-total** : construction + corrections + remise au vert est plus bas sous
  discipline.
- **Réfutation** : rapport D/T de la dette à P24 dont l'intervalle exclut 0,9
  par le haut, et stock de défauts non inférieur en D. Ce serait la septième
  réponse dans le même sens, obtenue cette fois sans filet.

## 4. Dispositif du pilote

Scénario, modèle de référence, porte, comptabilité par appel et isolation des
sessions : ceux de F-PLATFORM-NET, sans changement. Trois modifications.

### 4.1 Plus de mémoire fournie

- `docs/spec.md` n'est plus écrit. L'agent reçoit le ticket de la période, le
  contrat OpenAPI et la note de lancement.
- Le ticket de la période précédente est retiré du dépôt au début de la
  suivante. Ce que l'agent veut retenir, il doit l'écrire lui-même : tests,
  notes ou code.

### 4.2 Retour partiel et tardif

- **Recette** : immédiate, sur les seules clauses qui entrent à cette période.
  Trois tours de correction au plus, puis la période est close telle quelle.
- **Incidents** : la porte complète tourne à chaque période, en mesure
  seulement. Chaque clause en échec est signalée avec une probabilité de 0,25
  par période, tirée d'une graine par clause et par période, identique entre
  bras. Le signalement donne le texte de la règle et le symptôme, sans séquence
  de reproduction. Il s'ajoute au ticket de la période suivante.

### 4.3 Dette mesurée en dollars

À P6, P12, P18 et P24, le dépôt de chaque trajectoire est copié. Sur la copie,
un agent neutre (consigne du bras T, session neuve) dispose de la porte
complète bloquante et doit tout remettre au vert. Le prix de cette remise au
vert est la dette du dépôt à cet âge. La copie est jetée.

À P6, P12 et P18, une seconde copie reçoit le ticket suivant, avec la même
porte : c'est le coût marginal d'une feature identique sur les deux dépôts.

### 4.4 Bras

| Bras | Contenu |
|---|---|
| **T** | Consigne de livraison seule |
| **D** | Consigne ATDD + SOLID de l'étude NET, octet pour octet |

Sonnet 5.5, effort medium, 3 répétitions par bras pour le pilote.

### 4.5 Mesures

- Stock de défauts par période : clauses en vigueur en échec à la porte complète.
- Âge des défauts : périodes entre l'apparition et la disparition d'un échec.
- Prix par période, séparé en construction, recette et incidents.
- Dette et coût marginal aux quatre instantanés.
- Contrôle de manipulation : nombre de tests, couverture, taille des fichiers.
- Ce que l'agent écrit pour se souvenir : volume des notes et des tests.

## 5. Étude complète (3 au 13 décembre), à trancher le 2 décembre

Selon ce que montre le pilote :

- 8 répétitions par bras, protocole gelé et préenregistré ;
- un bras qui tient des notes sans écrire de tests, pour séparer la mémoire de
  la vérification ;
- deux probabilités de signalement (0,1 et 0,5), pour savoir à partir de quelle
  qualité de retour la discipline devient inutile ;
- un second modèle ;
- interface web et agent de QA exploratoire : seulement si le pilote montre que
  le canal de retour est le facteur qui compte, car leur construction prend
  plusieurs jours.

## 6. Limites connues

- Même scénario et même horizon de 24 périodes que l'étude NET ; aucun scénario
  plus long n'existe et en écrire un ne tient pas dans le délai du pilote.
- Les clauses de latence et de concurrence ne sont pas exercées par la porte.
- La remise au vert par un agent neutre mesure la dette visible par la porte,
  pas la dette de structure.
- Le coût humain de relecture n'est pas mesuré.
