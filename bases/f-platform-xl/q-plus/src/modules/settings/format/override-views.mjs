import { cloneJson } from '../shared/json-value.mjs';

/**
 * Response bodies of the override, lock and resolution operations.
 */

/**
 * `settings.set` body: `{ key, scope, scope_id, value, revision, changed }`.
 * @param {Definition} definition
 * @param {{ scope: string, scopeId: string|null, value: unknown, changed: boolean }} outcome
 * @returns {Record<string, unknown>}
 */
export function toSetView(definition, outcome) {
  return {
    key: definition.key,
    scope: outcome.scope,
    scope_id: outcome.scopeId,
    value: cloneJson(outcome.value),
    revision: definition.revision,
    changed: outcome.changed,
  };
}

/**
 * `settings.unset` body: `{ key, scope, scope_id, revision }`.
 * @param {Definition} definition
 * @param {string} scope
 * @param {string|null} scopeId
 * @returns {Record<string, unknown>}
 */
export function toUnsetView(definition, scope, scopeId) {
  return { key: definition.key, scope, scope_id: scopeId, revision: definition.revision };
}

/**
 * `settings.set_lock` body: `{ key, locked, revision, changed }`.
 * @param {Definition} definition
 * @param {boolean} changed
 * @returns {Record<string, unknown>}
 */
export function toLockView(definition, changed) {
  return { key: definition.key, locked: definition.locked, revision: definition.revision, changed };
}

/**
 * `settings.resolve` body: `{ key, type, value, source, locked, revision }`.
 * @param {Definition} definition
 * @param {Resolution} resolution
 * @returns {Record<string, unknown>}
 */
export function toResolutionView(definition, resolution) {
  return {
    key: definition.key,
    type: definition.type,
    value: cloneJson(resolution.value),
    source: resolution.source,
    locked: definition.locked,
    revision: definition.revision,
  };
}

/**
 * One item of `settings.resolve_all`: `{ key, value, source }`.
 * @param {Definition} definition
 * @param {Resolution} resolution
 * @returns {Record<string, unknown>}
 */
export function toResolvedValueItem(definition, resolution) {
  return { key: definition.key, value: cloneJson(resolution.value), source: resolution.source };
}
