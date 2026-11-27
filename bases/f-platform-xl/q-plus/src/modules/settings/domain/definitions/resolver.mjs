import { readOverride } from './override-slots.mjs';
import { ORG_SCOPE, SITE_SCOPE, USER_SCOPE } from '../scopes.mjs';

/**
 * Pure hierarchical resolution (§4.2): user, then site, then org, then the
 * default. A locked setting ignores the site and user overrides.
 *
 * @typedef {{ value: unknown, source: 'user'|'site'|'org'|'default' }} Resolution
 */

/** Source reported when no override applies. */
export const DEFAULT_SOURCE = 'default';

/**
 * @param {Definition} definition
 * @param {OverrideSlots} slots
 * @param {{ site?: string, user?: string }} target
 * @returns {Resolution}
 */
export function resolveSetting(definition, slots, target) {
  const candidates = [
    lowerLevelCandidate(definition, slots, USER_SCOPE, target.user),
    lowerLevelCandidate(definition, slots, SITE_SCOPE, target.site),
    { scope: ORG_SCOPE, value: readOverride(slots, ORG_SCOPE, null) },
  ];
  const winner = candidates.find((candidate) => candidate.value !== undefined);
  if (winner === undefined) return { value: definition.default, source: DEFAULT_SOURCE };
  return { value: winner.value, source: winner.scope };
}

/**
 * Candidate of a site or user level; empty when locked or not targeted.
 * @param {Definition} definition
 * @param {OverrideSlots} slots
 * @param {string} scope
 * @param {string|undefined} scopeId
 * @returns {{ scope: string, value: unknown }}
 */
function lowerLevelCandidate(definition, slots, scope, scopeId) {
  if (definition.locked || scopeId === undefined) return { scope, value: undefined };
  return { scope, value: readOverride(slots, scope, scopeId) };
}
