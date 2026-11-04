/**
 * Severities, in increasing order of gravity (§2.2).
 */

/** The four severities, least severe first. */
export const SEVERITIES = Object.freeze(['info', 'notice', 'warning', 'critical']);

/** Severity of an event when none is given. */
export const DEFAULT_SEVERITY = 'info';

/**
 * Rank of a severity (0 for `info`).
 * @param {string} severity
 * @returns {number}
 */
export function severityRank(severity) {
  return SEVERITIES.indexOf(severity);
}

/**
 * Whether a severity is at least as grave as a minimum.
 * @param {string} severity
 * @param {string} minimum
 * @returns {boolean}
 */
export function isAtLeastSeverity(severity, minimum) {
  return severityRank(severity) >= severityRank(minimum);
}
