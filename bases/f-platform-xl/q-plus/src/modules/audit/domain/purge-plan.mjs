/**
 * Retention purge planning (§6.10): walk retained events by seq and stop at the first one that is
 * recent enough (`at >= cutoff`) or frozen by a hold. Only a prefix is ever purged, so a frozen
 * event also protects every event after it.
 */
import { isEventFrozen } from './legal-hold.mjs';
import { isWithinRetention, retentionCutoff } from './retention-policy.mjs';

/**
 * @typedef {object} PurgePlan
 * @property {string} cutoff
 * @property {number} count events to purge
 * @property {number|null} stoppedByHold seq of the frozen event that stopped an old prefix
 */

/**
 * Plans a purge without changing the log.
 * @param {OrganizationLog} log with a retention set
 * @param {string} at request instant
 * @returns {PurgePlan}
 */
export function planPurge(log, at) {
  const cutoff = retentionCutoff(at, log.retentionDays);
  const holds = [...log.holds.values()];
  let count = 0;
  for (const event of log.events) {
    if (isWithinRetention(event, cutoff)) {
      return { cutoff, count, stoppedByHold: null };
    }
    if (isEventFrozen(holds, event)) {
      return { cutoff, count, stoppedByHold: event.seq };
    }
    count += 1;
  }
  return { cutoff, count, stoppedByHold: null };
}
