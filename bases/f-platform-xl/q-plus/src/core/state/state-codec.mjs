/**
 * Instantané et restauration de l'état du cœur.
 *
 * L'instantané est une copie profonde JSON. La restauration vérifie la
 * forme de chaque enregistrement puis les invariants de cohérence, et
 * repart d'un état vide si rien n'a été sauvé.
 */
import { CORE_STATE_SCHEMA, createEmptyCoreState } from './core-state.mjs'
import { rejectStateWhen } from './state-errors.mjs'
import { findCoreStateViolations } from './state-invariants.mjs'
import { assertCoreStateShape } from './state-schema.mjs'

/**
 * Copie profonde d'une valeur JSON.
 * @template T
 * @param {T} value
 * @returns {T}
 */
export function cloneJson(value) {
  return JSON.parse(JSON.stringify(value))
}

/**
 * État restauré depuis un instantané relu (ou vide si `snapshot` est absent).
 * @param {unknown} snapshot
 * @returns {import('./core-state.mjs').CoreState}
 */
export function restoreCoreState(snapshot) {
  if (snapshot === undefined || snapshot === null) return createEmptyCoreState()
  assertCoreStateShape(snapshot, CORE_STATE_SCHEMA)
  const state = cloneJson(/** @type {import('./core-state.mjs').CoreState} */ (snapshot))
  const violations = findCoreStateViolations(state)
  rejectStateWhen(violations.length > 0, violations.slice(0, 5).join('; '))
  return state
}

/**
 * Instantané JSON-sérialisable de l'état.
 * @param {import('./core-state.mjs').CoreState} state
 */
export function snapshotCoreState(state) {
  return cloneJson(state)
}
