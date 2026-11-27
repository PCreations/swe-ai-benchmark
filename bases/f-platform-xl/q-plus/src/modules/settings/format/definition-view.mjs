import { cloneJson } from '../shared/json-value.mjs';

/**
 * Definition view (§7): `{ key, type, description, default, constraints,
 * scopes, locked, revision, created_at, updated_at }`.
 */

/**
 * @param {Definition} definition
 * @returns {Record<string, unknown>}
 */
export function toDefinitionView(definition) {
  return {
    key: definition.key,
    type: definition.type,
    description: definition.description,
    default: cloneJson(definition.default),
    constraints: cloneJson(definition.constraints),
    scopes: [...definition.scopes],
    locked: definition.locked,
    revision: definition.revision,
    created_at: definition.created_at,
    updated_at: definition.updated_at,
  };
}
