/**
 * Vocabulary of SLA states (§5.3, §5.4).
 */

/** States of the first response SLA. */
export const FIRST_RESPONSE_STATES = Object.freeze(['met', 'breached', 'running', 'cancelled']);

/** States of the resolution SLA. */
export const RESOLUTION_STATES = Object.freeze(['met', 'breached', 'running', 'paused', 'cancelled']);

/** The state denoting a missed commitment. */
export const BREACHED = 'breached';

/**
 * `"breached"` when the condition holds, the alternative otherwise.
 * @param {boolean} isLate
 * @param {string} otherwise
 * @returns {string}
 */
export function breachedOr(isLate, otherwise) {
  return isLate ? BREACHED : otherwise;
}
