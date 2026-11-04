/**
 * Override levels, from the most general to the most particular (§4).
 * The order of {@link SCOPE_ORDER} is the canonical order used in every
 * response.
 */

/** Organisation level: one override per setting, no scope id. */
export const ORG_SCOPE = 'org';

/** Site level: one override per (setting, site). */
export const SITE_SCOPE = 'site';

/** User level: one override per (setting, user). */
export const USER_SCOPE = 'user';

/** Canonical order of the levels. */
export const SCOPE_ORDER = Object.freeze([ORG_SCOPE, SITE_SCOPE, USER_SCOPE]);

/**
 * Returns the scopes of a list in canonical order.
 * @param {readonly string[]} scopes
 * @returns {string[]}
 */
export function canonicalScopes(scopes) {
  return SCOPE_ORDER.filter((scope) => scopes.includes(scope));
}

/**
 * Tells whether an override level is allowed by a definition.
 * @param {{ scopes: readonly string[] }} definition
 * @param {string} scope
 * @returns {boolean}
 */
export function definitionAllowsScope(definition, scope) {
  return definition.scopes.includes(scope);
}
