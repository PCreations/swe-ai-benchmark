import { cloneJson, jsonEquals } from '../../shared/json-value.mjs';
import { sortByCodePoints } from '../../shared/unicode-text.mjs';

/**
 * Feature flag (§5.1). Lists are stored sorted by code points. Like
 * definitions, flag records are replaced, never mutated.
 *
 * @typedef {object} Flag
 * @property {string} flag
 * @property {string} description NFC
 * @property {boolean} enabled
 * @property {number} rollout_bp
 * @property {string[]} allow
 * @property {string[]} deny
 * @property {string[]} sites
 * @property {string} salt
 * @property {number} version
 * @property {string} created_at
 * @property {string} updated_at
 *
 * @typedef {{ enabled: boolean, rollout_bp: number, allow: string[], deny: string[], sites: string[] }} FlagSummary
 *
 * @typedef {object} FlagChanges
 * @property {string} [description]
 * @property {boolean} [enabled]
 * @property {number} [rollout_bp]
 * @property {string[]} [allow]
 * @property {string[]} [deny]
 * @property {string[]} [sites]
 */

/** Fields of a flag that `update_flag` may replace. */
export const MUTABLE_FLAG_FIELDS = Object.freeze(['description', 'enabled', 'rollout_bp', 'allow', 'deny', 'sites']);

/**
 * Builds a new flag at version 1, applying the documented defaults.
 * @param {{ flag: string, salt?: string, at: string } & FlagChanges} input
 * @returns {Flag}
 */
export function createFlag(input) {
  return {
    flag: input.flag,
    description: input.description ?? '',
    enabled: input.enabled ?? false,
    rollout_bp: input.rollout_bp ?? 0,
    allow: sortByCodePoints(input.allow ?? []),
    deny: sortByCodePoints(input.deny ?? []),
    sites: sortByCodePoints(input.sites ?? []),
    salt: input.salt ?? input.flag,
    version: 1,
    created_at: input.at,
    updated_at: input.at,
  };
}

/**
 * Applies provided changes; lists are replaced as a whole and re-sorted.
 * @param {Flag} current
 * @param {FlagChanges} changes
 * @returns {Flag} candidate with unchanged version and timestamps
 */
export function applyFlagChanges(current, changes) {
  const next = { ...current };
  for (const field of MUTABLE_FLAG_FIELDS) {
    if (changes[field] === undefined) continue;
    next[field] = Array.isArray(changes[field]) ? sortByCodePoints(changes[field]) : changes[field];
  }
  return next;
}

/**
 * History summary of a flag (§6): no description nor salt.
 * @param {Flag} flag
 * @returns {FlagSummary}
 */
export function summarizeFlag(flag) {
  return cloneJson({
    enabled: flag.enabled,
    rollout_bp: flag.rollout_bp,
    allow: flag.allow,
    deny: flag.deny,
    sites: flag.sites,
  });
}

/**
 * @param {Flag} before
 * @param {Flag} after
 * @returns {boolean}
 */
export function flagChanged(before, after) {
  if (before.description !== after.description) return true;
  return !jsonEquals(summarizeFlag(before), summarizeFlag(after));
}

/**
 * Invariant `allow ∩ deny = ∅`.
 * @param {readonly string[]} allow
 * @param {readonly string[]} deny
 * @returns {boolean}
 */
export function listsAreDisjoint(allow, deny) {
  const denied = new Set(deny);
  return allow.every((subject) => !denied.has(subject));
}

/**
 * @param {Flag} flag
 * @param {string} at
 * @returns {Flag}
 */
export function nextFlagVersion(flag, at) {
  return { ...flag, version: flag.version + 1, updated_at: at };
}
