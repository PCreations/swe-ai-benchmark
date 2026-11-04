# Plateforme de réservation (F-PLATFORM) et modules de fond

Application Node 22 sans dépendance, pilotée par le protocole `bench.platform/1`
(voir `docs/api.md`). Le comportement attendu est décrit par `docs/spec.md`
(règles en vigueur), `docs/api.md` (contrat d'interface) et `docs/tickets/`
(historique des périodes).

## Architecture

```
candidate.mjs            point d'entrée : `node candidate.mjs`
src/app/                 application : protocole, aiguillage, persistance
  main.mjs                 démarrage, ligne `ready`, service de l'entrée standard
  line-channel.mjs         une requête JSON par ligne, une réponse par requête, dans l'ordre
  socket-listener.mjs      connexions multiples (BENCH_PLATFORM_SOCKET)
  request-router.mjs       '<id>.<verbe>' -> module de fond, sinon -> cœur
  core-host.mjs            cœur + persistance (instantané + journal des écritures)
  module-host.mjs          modules de fond : ordre des dépendances, modules/<id>.json
  module-catalog.mjs       modules déclarés et leurs dépendances
  module-registry.mjs      registre STATIQUE des modules présents (une ligne par module)
src/core/                cœur F-PLATFORM, comportement de la période P12
  index.mjs                createCore({ initialState, markDirty }) -> { handle, snapshot, ... }
  application/             pipeline (opération inconnue, enveloppe, acteur), une opération par fichier,
                           présentateurs des réponses, mémoire d'idempotence
  contract/                noms d'opérations, bornes, schémas d'arguments, erreurs déclarées
  domain/                  locataires et rôles, créneaux et séries, réservations, file d'attente,
                           places numérotées, prix et remises, portefeuille, annulation et paliers,
                           absences et suspension, admission et promotion
  state/                   état JSON, instantané, schéma et invariants vérifiés à la restauration
  time/                    calendrier, instants UTC, fuseaux 'UTC' et 'Europe/Paris' (sans Date ni Intl)
src/modules/<id>/        modules de fond (createModule({ initialState, markDirty, resolveModule }))
```

Le cœur est déterministe : le champ `at` de la requête est sa seule horloge.
Une opération contrôle tout avant d'écrire ; un refus est levé comme
`OperationRefusal` et devient `{ ok: false, error }`.

### Persistance (`BENCH_DATA_DIR`, `.data/` par défaut)

- `core/snapshot.json` et `core/journal.ndjson` : chaque requête d'écriture du
  cœur est ajoutée au journal ; au démarrage, l'instantané est relu, le journal
  rejoué puis compacté dans un nouvel instantané.
- `modules/<id>.json` : instantané d'un module de fond, écrit après toute
  requête qui l'a marqué modifié (`markDirty`), relu comme `initialState`.

### Brancher un module de fond

Ajouter dans `src/app/module-registry.mjs` un import d'espace de noms et une
ligne au registre :

```js
import * as inventory from '../modules/inventory/index.mjs'
export const REGISTERED_MODULES = Object.freeze([{ id: 'inventory', createModule: inventory.createModule }])
```

L'application charge les modules dans l'ordre de leurs dépendances
(`imports` après `inventory`, `reports` après `inventory`, `support`, `staff`,
`ledger`). Une opération `<id>.<verbe>` d'un module absent, ou d'un verbe
inconnu, répond `{ ok: false, error: 'UNKNOWN_OPERATION' }`.

## Lancer

```sh
BENCH_DATA_DIR=/tmp/plateforme node candidate.mjs
{"id":1,"at":"2047-01-02T09:00:00Z","op":"create_tenant","args":{"tenant_id":"t","owner_id":"o"}}
```

## Tester

```sh
npm test                                          # node --test
node --test --experimental-test-coverage          # avec couverture
node --test 'test/core/**/*.test.mjs'             # cœur seulement
```

`test/core/acceptance/` : un test par opération et par code d'erreur, à partir
des exemples de `docs/api.md` ; `test/core/unit/` : domaine, temps, état ;
`test/app/` : protocole de bout en bout (`node candidate.mjs`), socket,
persistance, aiguillage avec des modules factices.
