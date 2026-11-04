/**
 * Point d'entrée du cœur F-PLATFORM (période P12).
 *
 * `createCore({ initialState, markDirty })` rend `{ handle, snapshot, operations }` :
 * - `handle(request)` traite une requête `{ op, args, at, tenant?, actor? }`
 *   et rend la réponse du contrat ; il appelle `markDirty()` quand
 *   l'opération a pu modifier l'état ;
 * - `snapshot()` rend l'état JSON-sérialisable, relu comme `initialState` ;
 * - `checkConsistency()` rend les violations d'invariants (vide si cohérent) ;
 * - `describe()` rend des statistiques de l'état (diagnostic).
 */
import { executeCoreRequest } from './application/operation-pipeline.mjs'
import { OPERATION_NAMES } from './application/operation-catalog.mjs'
import { restoreCoreState, snapshotCoreState } from './state/state-codec.mjs'
import { findCoreStateViolations } from './state/state-invariants.mjs'
import { describeCoreState } from './state/state-statistics.mjs'

/**
 * @typedef {object} CoreOptions
 * @property {unknown} [initialState] instantané relu, ou undefined
 * @property {() => void} [markDirty] appelé après une opération d'écriture
 */

/**
 * Crée une instance du cœur.
 * @param {CoreOptions} [options]
 */
export function createCore({ initialState, markDirty = () => {} } = {}) {
  const state = restoreCoreState(initialState)
  return {
    /** @param {import('./application/operation-pipeline.mjs').CoreRequest} request */
    handle(request) {
      const { response, wrote } = executeCoreRequest(state, request)
      if (wrote) markDirty()
      return response
    },
    snapshot: () => snapshotCoreState(state),
    checkConsistency: () => findCoreStateViolations(state),
    describe: () => describeCoreState(state),
    operations: OPERATION_NAMES,
  }
}
