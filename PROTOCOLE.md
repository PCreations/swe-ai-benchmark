# Protocole « coût marginal » — v0 (brouillon, non gelé)

Statut : brouillon du 27 novembre 2026. Rien n'est gelé tant que ce fichier ne
porte pas d'empreinte dans `PREREG.md`. Échéances : premières tendances le
2 décembre, étude terminée le 16 décembre.

## 1. Question

Le coût d'une feature **à contenu constant** augmente-t-il avec l'âge du
logiciel, et une discipline de développement (tests d'abord, architecture
modulaire, refactoring) infléchit-elle cette courbe ?

Deux hypothèses, jugées séparément :

- **H-actif** : un dépôt produit sous discipline est moins cher à faire évoluer
  par un agent quelconque. C'est la question de l'asymptote.
- **H-total** : le coût total de possession (développement + corrections +
  défauts subis) est plus bas sous discipline, pour un prix du défaut donné.

## 2. Ce qui change par rapport aux deux études précédentes

| Défaut des études 1 et 2 | Réponse du protocole |
|---|---|
| Oracle parfait, gratuit et immédiat pour tous les bras | L'oracle complet ne sert qu'à mesurer ; l'agent ne reçoit que des retours partiels et tardifs (§5) |
| Coût par ticket confondu avec la difficulté du ticket | Tickets-sondes identiques rejoués sur des instantanés du dépôt (§6) |
| Coût du process confondu avec qualité du code produit | Les sondes sont exécutées par un agent neutre, identique pour tous les bras |
| Traitement non vérifié (« fais de l'ATDD ») | Contrôle de manipulation mesuré à chaque instantané (§4) |
| Spec consolidée, sans ambiguïté, monotone | Tickets rédigés comme par un product owner, pivots scriptés (§3) |
| Qualité finale égale par construction | La qualité devient un résultat mesuré |

Correction d'un point avancé en discussion : la fenêtre de contexte de
Sonnet 5.5 est de 1 M de tokens dans ce runtime. Faire « déborder le contexte »
n'est pas atteignable en construisant un produit en quelques jours. Le
mécanisme visé est donc le volume relu (61 à 66 % des tokens dans l'étude 2),
qui croît avec la taille du code, et non une limite dure.

## 3. Produit et feuille de route

- Une application complète : API REST, PostgreSQL, interface web servie par le
  même service. Pile imposée, identique pour tous les bras.
- Feuille de route figée avant le premier appel modèle, identique entre bras,
  révélée ticket par ticket. L'agent ne voit jamais les tickets futurs.
- Types de tickets : feature, demande de changement qui contredit une règle
  existante, incident, non fonctionnel, et **pivots** (2 ou 3 sur la durée) qui
  invalident une hypothèse structurelle.
- Les tickets sont courts et laissent des trous. L'agent peut interroger un
  product owner (commande `ask-po`), tenu par un agent qui détient la
  spécification privée. Le nombre de questions est mesuré.
- Pas de spécification consolidée réécrite à chaque période : le dépôt de
  l'agent est sa seule mémoire, tickets passés compris.

## 4. Bras

| Bras | Contenu |
|---|---|
| **T** | Consigne de livraison seule |
| **D** | Discipline : tests d'acceptation avant le code, tests unitaires, architecture à ports, étape de refactoring ; le harnais refuse un commit dont la suite de l'agent échoue |

Contrôle de manipulation, à chaque instantané et pour chaque bras : couverture
de la suite de l'agent, score de mutation sur un échantillon, couplage entre
modules, taille. Si D ne se distingue pas de T sur ces mesures, le traitement
n'a pas pris et la comparaison ne dit rien de la discipline.

Étude complète seulement : un bras **Tt** (tests de non-régression sans
contrainte d'architecture) pour séparer l'effet des tests de celui de la
structure, et un second modèle.

## 5. Retours reçus par l'agent

Trois canaux, identiques pour tous les bras à graine égale :

1. **Recette du ticket** : immédiate, ne vérifie que les critères du ticket
   courant. Au plus 3 tours de correction, puis le ticket est livré tel quel.
2. **Incidents utilisateurs** : à chaque période, chaque règle en vigueur que
   l'oracle caché voit échouer est détectée avec une probabilité fixée, tirée
   d'une graine par règle et par période. Le rapport décrit le symptôme en
   termes métier, sans séquence de reproduction. Il devient un ticket de
   correction de la période suivante.
3. **QA exploratoire** : toutes les 5 périodes, un agent QA explore
   l'application par l'interface et l'API avec un budget fixe, sans accès à
   l'oracle. Ses rapports, faux positifs compris, sont transmis tels quels.

L'oracle caché (modèle de référence, toutes les règles en vigueur, par HTTP et
par l'interface) tourne après chaque période. Son résultat n'est jamais
transmis en dehors du canal 2.

## 6. Mesures

### 6.1 Sondes (critère principal)

À des périodes fixées, le dépôt de chaque trajectoire est figé et dupliqué.
Sur chaque copie, un agent neutre (même modèle, consigne nue, session neuve)
réalise un ticket-sonde ; la copie est ensuite jetée.

- Le jeu de sondes est le même à tous les instantanés et pour tous les bras. Il
  ne touche que des fonctions présentes dès le premier instantané.
- Quatre familles : feature locale, feature transversale, changement d'une
  règle existante, correction d'un bug décrit par son symptôme.
- Mesures par sonde : prix jusqu'au vert sur les contrôles de la sonde (tours
  bornés), réussite à la première livraison, nombre de règles qui passaient
  avant et échouent après.

Critères fixés à l'avance :

- pente du logarithme du prix des sondes en fonction de l'instantané, par bras ;
- rapport D/T du prix des sondes au dernier instantané ;
- différence de pente entre D et T.

**Réfutation de H-actif** : au dernier instantané, l'intervalle du rapport D/T
exclut 0,9 par le haut et les pentes ne diffèrent pas. Dans ce cas la
discipline ne rend pas le code moins cher à étendre dans ce régime.

### 6.2 Coût total de possession

Prix de construction + prix des corrections + λ × (défauts × périodes
d'exposition). On ne choisit pas λ : on rapporte la valeur de λ à partir de
laquelle D devient moins cher que T. C'est le prix du défaut qui justifie la
discipline.

### 6.3 Qualité et médiateurs

Part des règles en vigueur satisfaites à chaque période, délai entre
l'introduction d'un défaut et sa correction, et les mesures du contrôle de
manipulation. Une régression « prix de la sonde ~ taille + mesures de
qualité », tous bras confondus, répond à la question même si les bras ne se
distinguent pas.

### 6.4 Comptabilité

Un enregistrement par appel modèle, prix catalogue, rapproché de l'usage
déclaré par le runtime. Les agents product owner, QA et sonde sont comptés à
part du développeur.

## 7. Plan d'exécution

| Étape | Dates | Contenu |
|---|---|---|
| Construction | 27 au 29 novembre | Feuille de route, oracle, sondes, orchestrateur, essai à blanc |
| Pilote | 30 novembre au 1er décembre | 2 bras × 3 répétitions, instantanés à 4 dates, sondes neutres |
| Tendances | 2 décembre | Courbes de sondes, qualité, contrôle de manipulation ; décision de gel |
| Étude | 3 au 13 décembre | Protocole gelé, 6 à 8 répétitions par bras, bras Tt, second modèle |
| Analyse | 14 au 16 décembre | Analyse préenregistrée, rapport |

Le pilote sert à régler le protocole. Ses données ne sont pas réutilisées dans
l'étude gelée.

## 8. Limites connues dès maintenant

- Un seul produit, une seule pile technique.
- Les défauts que ni l'oracle ni les utilisateurs simulés ne voient ne sont pas
  comptés.
- L'agent QA ajoute une variance propre ; elle se moyenne sur les répétitions
  mais élargit les intervalles.
- La même famille de modèles écrit la feuille de route, joue les utilisateurs
  et développe.
