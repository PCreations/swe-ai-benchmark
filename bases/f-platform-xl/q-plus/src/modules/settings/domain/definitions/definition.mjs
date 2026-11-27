import { cloneJson, jsonEquals } from '../../shared/json-value.mjs';

/**
 * Setting definition (§3.1). Records are treated as immutable values: every
 * change produces a new record, which keeps failed operations free of side
 * effects.
 *
 * @typedef {object} Definition
 * @property {string} key
 * @property {string} type
 * @property {string} description NFC
 * @property {unknown} default normalised value
 * @property {object} constraints normalised constraints
 * @property {string[]} scopes canonical order
 * @property {boolean} locked
 * @property {number} revision
 * @property {string} created_at
 * @property {string} updated_at
 *
 * @typedef {{ type: string, default: unknown, constraints: object, scopes: string[] }} DefinitionSummary
 */

/**
 * Builds a new definition at revision 1, unlocked.
 * @param {{ key: string, type: string, description: string, defaultValue: unknown,
 *   constraints: object, scopes: string[], at: string }} input
 * @returns {Definition}
 */
export function createDefinition(input) {
  return {
    key: input.key,
    type: input.type,
    description: input.description,
    default: input.defaultValue,
    constraints: input.constraints,
    scopes: input.scopes,
    locked: false,
    revision: 1,
    created_at: input.at,
    updated_at: input.at,
  };
}

/**
 * Summary of a definition used by the history (§6): no description.
 * @param {Definition} definition
 * @returns {DefinitionSummary}
 */
export function summarizeDefinition(definition) {
  return cloneJson({
    type: definition.type,
    default: definition.default,
    constraints: definition.constraints,
    scopes: definition.scopes,
  });
}

/**
 * Tells whether two definitions differ by their summary or description.
 * @param {Definition} before
 * @param {Definition} after
 * @returns {boolean}
 */
export function definitionChanged(before, after) {
  if (before.description !== after.description) return true;
  return !jsonEquals(summarizeDefinition(before), summarizeDefinition(after));
}

/**
 * Returns the definition one revision later, touched at `at`.
 * @param {Definition} definition
 * @param {string} at
 * @returns {Definition}
 */
export function nextRevision(definition, at) {
  return { ...definition, revision: definition.revision + 1, updated_at: at };
}

/**
 * Returns the definition with a new lock state (revision unchanged).
 * @param {Definition} definition
 * @param {boolean} locked
 * @returns {Definition}
 */
export function withLockState(definition, locked) {
  return { ...definition, locked };
}
