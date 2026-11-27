/**
 * Weekly working ranges of an organisation: ordering, overlap detection and
 * aggregation. A range is `{ day, start, end }` with `day` the weekday index
 * (Monday = 0) and `[start, end)` in local minutes since midnight.
 */

/** Default ranges: Monday to Friday, 09:00–17:00. */
export const DEFAULT_WEEKLY_RANGES = Object.freeze(
  [0, 1, 2, 3, 4].map((day) => Object.freeze({ day, start: 540, end: 1020 })),
);

/**
 * Orders ranges by weekday, then start, then end.
 * @param {WorkingRange[]} ranges
 * @returns {WorkingRange[]} a new array
 */
export function sortWeeklyRanges(ranges) {
  return [...ranges].sort((x, y) => x.day - y.day || x.start - y.start || x.end - y.end);
}

/**
 * True when two ranges of the same weekday overlap once sorted by start: a
 * range starting strictly before the end of the previous one. Contiguous
 * ranges do not overlap; identical ranges do.
 * @param {WorkingRange[]} ranges
 * @returns {boolean}
 */
export function hasOverlappingRanges(ranges) {
  const sorted = sortWeeklyRanges(ranges);
  for (let index = 1; index < sorted.length; index += 1) {
    const previous = sorted[index - 1];
    const current = sorted[index];
    if (previous.day === current.day && current.start < previous.end) {
      return true;
    }
  }
  return false;
}

/**
 * Total working minutes of a week.
 * @param {WorkingRange[]} ranges
 * @returns {number}
 */
export function totalWeeklyMinutes(ranges) {
  return ranges.reduce((sum, range) => sum + (range.end - range.start), 0);
}

/**
 * Groups ranges per weekday: index 0 (Monday) to 6 (Sunday), each list as
 * `[start, end]` pairs sorted by start.
 * @param {WorkingRange[]} ranges
 * @returns {Array<Array<[number, number]>>}
 */
export function rangesByWeekday(ranges) {
  const grouped = [[], [], [], [], [], [], []];
  for (const range of sortWeeklyRanges(ranges)) {
    grouped[range.day].push([range.start, range.end]);
  }
  return grouped;
}
