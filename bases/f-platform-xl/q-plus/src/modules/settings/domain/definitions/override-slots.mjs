import { ORG_SCOPE, SITE_SCOPE, USER_SCOPE } from '../scopes.mjs';

/**
 * Overrides of one setting (§4.1): at most one at org level, one per site
 * and one per user. Values are normalised and never `null`, so `undefined`
 * stands for "no override".
 *
 * @typedef {object} OverrideSlots
 * @property {unknown} org
 * @property {Map<string, unknown>} site
 * @property {Map<string, unknown>} user
 *
 * @typedef {{ scope: string, scope_id: string|null, value: unknown }} OverrideEntry
 */

/**
 * @returns {OverrideSlots}
 */
export function emptyOverrideSlots() {
  return { org: undefined, site: new Map(), user: new Map() };
}

/**
 * Reads the override at a level, `undefined` when absent.
 * @param {OverrideSlots} slots
 * @param {string} scope
 * @param {string|null} scopeId
 * @returns {unknown}
 */
export function readOverride(slots, scope, scopeId) {
  if (scope === ORG_SCOPE) return slots.org;
  return slots[scope].get(scopeId);
}

/**
 * Returns a copy of the slots where the override at a level is `value`
 * (`undefined` removes it).
 * @param {OverrideSlots} slots
 * @param {string} scope
 * @param {string|null} scopeId
 * @param {unknown} value
 * @returns {OverrideSlots}
 */
export function writeOverride(slots, scope, scopeId, value) {
  const copy = { org: slots.org, site: new Map(slots.site), user: new Map(slots.user) };
  if (scope === ORG_SCOPE) {
    copy.org = value;
  } else if (value === undefined) {
    copy[scope].delete(scopeId);
  } else {
    copy[scope].set(scopeId, value);
  }
  return copy;
}

/**
 * Lists every override, org first then sites then users, in insertion
 * order within a level.
 * @param {OverrideSlots} slots
 * @returns {OverrideEntry[]}
 */
export function listOverrides(slots) {
  const entries = [];
  if (slots.org !== undefined) entries.push({ scope: ORG_SCOPE, scope_id: null, value: slots.org });
  for (const scope of [SITE_SCOPE, USER_SCOPE]) {
    for (const [scopeId, value] of slots[scope]) entries.push({ scope, scope_id: scopeId, value });
  }
  return entries;
}
