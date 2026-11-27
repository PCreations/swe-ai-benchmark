/**
 * Derived figures of an organisation log, shared by `stats`, `export` and `purge`.
 */

/**
 * Number of retained events.
 * @param {OrganizationLog} log
 * @returns {number}
 */
export function retainedCount(log) {
  return log.events.length;
}

/**
 * Seq of the first event of a list, or null when empty.
 * @param {Array<{seq: number}>} events
 * @returns {number|null}
 */
export function firstSeqOf(events) {
  return events.length > 0 ? events[0].seq : null;
}

/**
 * Seq of the last event of a list, or null when empty.
 * @param {Array<{seq: number}>} events
 * @returns {number|null}
 */
export function lastSeqOf(events) {
  return events.length > 0 ? events[events.length - 1].seq : null;
}

/**
 * Seq of the first retained event, or null when nothing is retained.
 * @param {OrganizationLog} log
 * @returns {number|null}
 */
export function firstRetainedSeq(log) {
  return firstSeqOf(log.events);
}
