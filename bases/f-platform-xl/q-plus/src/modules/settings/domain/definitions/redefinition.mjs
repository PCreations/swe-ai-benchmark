import { canonicalScopes } from '../scopes.mjs';

/**
 * Computes the definition that results from a `redefine` (§7.2): each field
 * provided replaces the current one, the others are kept, the lock is never
 * touched.
 *
 * @typedef {object} RedefinitionChanges
 * @property {unknown} [defaultValue] normalised default, when provided
 * @property {object} [constraints] normalised constraints, when provided
 * @property {string[]} [scopes] scopes, when provided
 * @property {string} [description] NFC description, when provided
 */

/**
 * @param {Definition} current
 * @param {RedefinitionChanges} changes
 * @returns {Definition} a candidate, revision and timestamps unchanged
 */
export function applyRedefinition(current, changes) {
  return {
    ...current,
    default: pick(changes.defaultValue, current.default),
    constraints: pick(changes.constraints, current.constraints),
    scopes: changes.scopes === undefined ? current.scopes : canonicalScopes(changes.scopes),
    description: pick(changes.description, current.description),
  };
}

/**
 * @template T
 * @param {T|undefined} provided
 * @param {T} current
 * @returns {T}
 */
function pick(provided, current) {
  return provided === undefined ? current : provided;
}
