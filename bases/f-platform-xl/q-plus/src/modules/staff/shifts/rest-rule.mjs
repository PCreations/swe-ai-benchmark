/**
 * Daily rest rule C7 (§4): the gap between the previous shift's end and the
 * candidate's start, and between the candidate's end and the next shift's
 * start, must reach `min_rest_minutes`.
 */

/**
 * The other shift with the greatest `a` strictly before the candidate's, and
 * the one with the smallest `a` strictly after it.
 * @param {ShiftMetrics} candidate
 * @param {ShiftMetrics[]} others
 * @returns {{ previous: ShiftMetrics | undefined, next: ShiftMetrics | undefined }}
 */
export function restNeighbours(candidate, others) {
  let previous;
  let next;
  for (const other of others) {
    if (other.startMinute < candidate.startMinute && (!previous || other.startMinute > previous.startMinute)) {
      previous = other;
    }
    if (other.startMinute > candidate.startMinute && (!next || other.startMinute < next.startMinute)) {
      next = other;
    }
  }
  return { previous, next };
}

/**
 * True when the rest before and after the candidate is long enough.
 * @param {ShiftMetrics} candidate
 * @param {ShiftMetrics[]} others
 * @param {number} minRest
 * @returns {boolean}
 */
export function restIsSufficient(candidate, others, minRest) {
  const { previous, next } = restNeighbours(candidate, others);
  const restBefore = previous ? candidate.startMinute - previous.endMinute : Infinity;
  const restAfter = next ? next.startMinute - candidate.endMinute : Infinity;
  return restBefore >= minRest && restAfter >= minRest;
}
