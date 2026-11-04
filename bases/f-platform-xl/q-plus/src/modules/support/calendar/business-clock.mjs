/**
 * Business-time measures of §5.2: elapsed working seconds `E(start, end, P)`
 * and deadline `due(start, target, P)`, where `P` is a list of pauses.
 */

import { compactIntervals, intervalLength, subtractIntervals } from './interval-math.mjs';

/**
 * Working pieces from `start`, minus the pauses, in chronological order.
 * @param {BusinessCalendar} calendar
 * @param {number} start
 * @param {Interval[]} pauses
 * @returns {Generator<Interval>}
 */
function* workingPiecesFrom(calendar, start, pauses) {
  const holes = compactIntervals(pauses);
  for (const window of calendar.windowsFrom(start)) {
    yield* subtractIntervals(window, holes);
  }
}

/**
 * `E(start, end, P)`: working seconds in `[start, end)` outside every pause.
 * @param {BusinessCalendar} calendar
 * @param {number} start
 * @param {number} end
 * @param {Interval[]} pauses
 * @returns {number}
 */
export function businessSecondsBetween(calendar, start, end, pauses) {
  if (end <= start) {
    return 0;
  }
  let total = 0;
  for (const [pieceStart, pieceEnd] of workingPiecesFrom(calendar, start, pauses)) {
    if (pieceStart >= end) {
      break;
    }
    total += intervalLength([pieceStart, Math.min(pieceEnd, end)]);
  }
  return total;
}

/**
 * `due(start, target, P)`: the earliest instant at which `target` working
 * seconds have elapsed since `start`. A target reached exactly at the end of a
 * window yields that end.
 * @param {BusinessCalendar} calendar
 * @param {number} start
 * @param {number} targetSeconds strictly positive
 * @param {Interval[]} pauses
 * @returns {number | null} null only if the calendar has no window at all
 */
export function businessDeadline(calendar, start, targetSeconds, pauses) {
  if (targetSeconds <= 0) {
    return start;
  }
  let accumulated = 0;
  for (const [pieceStart, pieceEnd] of workingPiecesFrom(calendar, start, pauses)) {
    const length = pieceEnd - pieceStart;
    if (accumulated + length >= targetSeconds) {
      return pieceStart + (targetSeconds - accumulated);
    }
    accumulated += length;
  }
  return null;
}
