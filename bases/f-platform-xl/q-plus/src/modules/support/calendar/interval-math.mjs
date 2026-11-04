/**
 * Arithmetic on half-open intervals `[start, end)` of epoch seconds.
 */

/**
 * @typedef {[number, number]} Interval
 */

/**
 * Removes from `[from, to)` every part covered by the given intervals.
 * @param {Interval} window
 * @param {Interval[]} holes sorted by start, disjoint
 * @returns {Interval[]} remaining pieces, chronological
 */
export function subtractIntervals([from, to], holes) {
  const pieces = [];
  let cursor = from;
  for (const [holeStart, holeEnd] of holes) {
    if (holeEnd <= cursor) {
      continue;
    }
    if (holeStart >= to) {
      break;
    }
    if (holeStart > cursor) {
      pieces.push([cursor, holeStart]);
    }
    cursor = Math.max(cursor, holeEnd);
  }
  if (cursor < to) {
    pieces.push([cursor, to]);
  }
  return pieces;
}

/**
 * Length of an interval, never negative.
 * @param {Interval} interval
 * @returns {number}
 */
export function intervalLength([start, end]) {
  return Math.max(0, end - start);
}

/**
 * Drops empty intervals and sorts the others by start.
 * @param {Interval[]} intervals
 * @returns {Interval[]}
 */
export function compactIntervals(intervals) {
  return intervals.filter(([start, end]) => end > start).sort((x, y) => x[0] - y[0]);
}
