/**
 * Retention policy (§6.9, §6.10): a duration in days, or `null` when the purge is disabled. The
 * cutoff is the request instant moved back by that many days of 86 400 seconds.
 */
import { SECONDS_PER_DAY } from './audit-limits.mjs';
import { epochSecondsToInstant, instantToEpochSeconds } from './civil-time.mjs';

/**
 * Whether a purge is allowed by the policy.
 * @param {number|null} retentionDays
 * @returns {boolean}
 */
export function isRetentionEnabled(retentionDays) {
  return retentionDays !== null;
}

/**
 * Cutoff instant: `at − days × 86 400` seconds (proleptic Gregorian, UTC, no leap second).
 * @param {string} at
 * @param {number} retentionDays
 * @returns {string}
 */
export function retentionCutoff(at, retentionDays) {
  return epochSecondsToInstant(instantToEpochSeconds(at) - retentionDays * SECONDS_PER_DAY);
}

/**
 * Whether an event is recent enough to be kept regardless of holds.
 * @param {{at: string}} event
 * @param {string} cutoff
 * @returns {boolean}
 */
export function isWithinRetention(event, cutoff) {
  return event.at >= cutoff;
}
