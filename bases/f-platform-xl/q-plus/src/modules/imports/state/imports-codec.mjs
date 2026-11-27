import { orderByCodePoints } from '../support/code-point-strings.mjs';
import { OrganizationImports } from './organization-imports.mjs';

/**
 * JSON encoding of the imports state (doc §7.5): mappings, imports with
 * their parsed records, statuses and full reports.
 *
 * Shape: `{ version: 1, organizations: [ { org, mappings: [...], imports: [...] } ] }`.
 */

const IMPORTS_STATE_VERSION = 1;

/**
 * Deep copy of a JSON-compatible value.
 * @template T
 * @param {T} value
 * @returns {T}
 */
function cloneJson(value) {
  return JSON.parse(JSON.stringify(value));
}

/**
 * @param {string} org
 * @param {OrganizationImports} space
 * @returns {object}
 */
function encodeOrganization(org, space) {
  return {
    org,
    mappings: Array.from(space.mappings.values(), cloneJson),
    imports: Array.from(space.batches.values(), cloneJson),
  };
}

/**
 * @param {object} encoded
 * @returns {OrganizationImports}
 */
function decodeOrganization(encoded) {
  const space = new OrganizationImports();
  for (const mapping of encoded.mappings ?? []) {
    space.mappings.set(mapping.mapping_id, cloneJson(mapping));
  }
  for (const batch of encoded.imports ?? []) {
    space.batches.set(batch.import_id, cloneJson(batch));
  }
  return space;
}

/**
 * Encodes the whole state, organisations sorted.
 * @param {Map<string, OrganizationImports>} organizations
 * @returns {object}
 */
export function encodeImportsState(organizations) {
  const orgs = Array.from(organizations.keys()).sort(orderByCodePoints);
  return {
    version: IMPORTS_STATE_VERSION,
    organizations: orgs.map((org) => encodeOrganization(org, organizations.get(org))),
  };
}

/**
 * Decodes a snapshot (undefined or null gives an empty state).
 * @param {object | undefined | null} encoded
 * @returns {Map<string, OrganizationImports>}
 */
export function decodeImportsState(encoded) {
  const organizations = new Map();
  for (const entry of encoded?.organizations ?? []) {
    organizations.set(entry.org, decodeOrganization(entry));
  }
  return organizations;
}
