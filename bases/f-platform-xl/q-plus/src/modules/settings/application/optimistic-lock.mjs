import { conflict } from '../errors/settings-error.mjs';

/**
 * Optimistic concurrency control (§3.4): when an expected revision (or
 * version) is provided and differs from the current one → `CONFLICT`.
 */

/**
 * @param {number|undefined} expected
 * @param {number} current
 */
export function assertExpectedRevision(expected, current) {
  if (expected !== undefined && expected !== current) {
    throw conflict(`expected revision ${expected}, current ${current}`);
  }
}
