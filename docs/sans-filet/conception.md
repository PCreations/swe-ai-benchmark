# Expérience « sans filet » — conception et interfaces

Référence de travail pour la construction. Le protocole est dans
`PROTOCOLE.md` à la racine. Ce fichier fixe ce que les trois lots doivent
partager ; chaque lot documente le reste dans son propre dossier.

## Règles pour tout le monde

- Cette expérience s'ajoute au banc F-PLATFORM-NET sans le modifier. Ne pas
  toucher à `acceptance/reference*`, `packages/oracle`, `packages/scenario`,
  ni aux clauses : leur empreinte de calibration doit rester valide.
- La gouvernance du cahier (`bench resume`, `verification/tasks.json`,
  `acceptance/T*.spec.ts`, règle des deux clés, branches `-ledger`) ne
  s'applique pas à ce travail. Ne pas enregistrer de tâche, ne pas lancer
  `bench resume`.
- Aucun appel réel à un modèle pendant la construction. Les essais passent par
  le faux exécutable `acceptance/fixtures/claude-cli/bin/claude` et par le
  service de référence.
- Code en TypeScript ESM, mêmes versions que le dépôt, sans nouvelle dépendance
  hormis `playwright` (déjà installé globalement, version 1.63.0, Chromium
  sous `/opt/pw-browsers`) et, pour l'interface de référence, React et Vite.
- Textes destinés au candidat en français, comme le reste du scénario.

## Ce que le candidat doit construire

Le service F-PLATFORM-NET (API REST, PostgreSQL, Kafka), plus une interface
web servie par le même service sous `/app/`.

- Interface imposée : application monopage React + TypeScript, construite par
  Vite. Après le premier chargement, aucune navigation pleine page ; les
  routes passent par l'API History ; un lien profond rechargé doit fonctionner.
- Lancement par le banc, dans cet ordre : `npm ci`, `npm run build` s'il
  existe, `npm start`. Prêt quand `GET /health` répond 200.
- L'interface n'a pas d'autre source de vérité que l'API du même service.
- L'horloge reste l'en-tête `X-Request-Time` ; le navigateur du banc l'ajoute
  à toutes les requêtes, l'application n'a rien à faire.
- Contexte de session : un sélecteur de locataire et d'acteur, conservé après
  rechargement, qui fixe le locataire des chemins et l'en-tête `X-Actor`.

## La carte d'interface (`ui-map`)

Une donnée unique, versionnée par période comme le contrat OpenAPI, dont
dérivent trois choses : le document `docs/ui.md` remis au candidat, le pilote
Playwright de l'oracle, et l'interface de référence.

Pour chaque opération HTTP du contrat de la période (les deux opérations sur
topic n'ont pas d'écran) :

- la page de ressource qui la porte (route sous `/app/`) et comment on y
  arrive depuis l'accueil ;
- les champs du formulaire : libellé accessible, argument de l'opération,
  type, obligatoire ou non ;
- le nom accessible du bouton d'envoi ; s'il y a un dialogue de confirmation
  (`role=dialog`), son titre et ses boutons ;
- le résultat affiché en cas de succès : une région `role=status` et les
  champs montrés (libellé, chemin dans la réponse, format) ;
- la vue de détail de la ressource, qui doit se mettre à jour sans
  rechargement après une action qui la modifie.

Règles communes :

- une erreur du service s'affiche dans une région `role=alert` avec un message
  fixé par code d'erreur (table code → message, en français) ;
- le bouton d'envoi est désactivé tant qu'un champ obligatoire est vide ;
- formats d'affichage fixés et inversibles : montants en `fr-FR` avec devise,
  instants dans le fuseau du site au format long, listes en tableaux
  (`role=table`) aux en-têtes fixés ;
- les éléments sont désignés par rôle et nom accessible, jamais par un
  identifiant technique imposé.

L'interface doit demander un vrai travail de frontend : état partagé entre
vues, rafraîchissement après mutation, dialogues, validation, formats. Une
suite de formulaires rendus côté serveur ne doit pas pouvoir passer l'oracle.

## Interfaces entre lots

### Lot A — socle et mesures de durée

`tools/sans-filet/` : scripts qui mettent en route PostgreSQL et Kafka dans ce
conteneur et prouvent que la porte NET existante tourne ici contre le service
de référence. Livre les durées mesurées de la porte par période.

### Lot B — oracle d'interface (`packages/ui-oracle`)

```ts
// Rejoue par l'interface des séquences produites par le modèle de référence.
playUiSequences(input: {
  baseUrl: string            // service du candidat déjà démarré
  periodIndex: number
  sequences: UiSequence[]    // étapes F-PLATFORM + réponse attendue du modèle
  restart?: () => Promise<void>  // redémarrage du service entre deux étapes
}): Promise<UiVerdict[]>

interface UiVerdict {
  clause: string             // Pn.Rk
  passed: boolean
  failedStep?: number
  symptom?: string           // phrase en français, vue de l'utilisateur :
                             // écran, action, attendu, observé — sans sélecteur
  kind?: 'action' | 'result' | 'detail' | 'navigation' | 'crash'
}

renderUiDoc(periodIndex: number): string   // contenu de docs/ui.md
```

Livre aussi `acceptance/reference-ui/` : l'interface de référence, branchée
sur `servePlatformNet`, et la preuve de calibration (référence verte à chaque
période, mutants du modèle détectés par l'interface).

### Lot C — conducteur (`packages/sans-filet`)

Boucle d'une trajectoire selon `PROTOCOLE.md` : documents de période sans
spécification consolidée, suivi de tickets en lecture sous `tracker/`
(tickets tels qu'émis, incidents, rapports de QA), session du candidat, QA
exploratoire en parallèle sur la version livrée à la période précédente, recette sur les clauses du
ticket (HTTP et interface), mesure complète non transmise, tirage des
incidents, QA exploratoire, instantanés et sondes de dette. Persistance,
reprise après arrêt, plusieurs trajectoires en parallèle, sauvegarde des
données sur une branche `sans-filet-data`.

Le lot C appelle le lot B par l'interface ci-dessus et peut travailler avec un
bouchon tant que B n'est pas livré.
