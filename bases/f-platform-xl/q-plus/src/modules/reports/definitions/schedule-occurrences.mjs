import { dateOfInstant, instantToSeconds, joinDateAndTime, SECONDS_PER_DAY, secondsToInstant, timeOfInstant } from '../time/instant.mjs';
import { addMonthsClamped, monthOrdinal } from '../time/month-arithmetic.mjs';

/** Occurrences of a schedule `{ every, start }` (doc §4.2), indexed by k >= 0. */

/** Fixed step, in seconds, of the periodic schedules. */
export const FIXED_STEPS = Object.freeze({ day: SECONDS_PER_DAY, week: 7 * SECONDS_PER_DAY });

/**
 * Occurrence number k: `start + k` days, `start + 7k` days, or
 * `ajout_mois(start, k)` at the same time of day (always from `start`).
 * @param {{ every: string, start: string }} schedule
 */
export function occurrenceAt(schedule, index) {
  if (schedule.every === 'month') {
    return joinDateAndTime(addMonthsClamped(dateOfInstant(schedule.start), index), timeOfInstant(schedule.start));
  }
  return secondsToInstant(instantToSeconds(schedule.start) + index * FIXED_STEPS[schedule.every]);
}

/**
 * Largest k with occurrence(k) <= instant, or −1 when the instant precedes start.
 * @param {{ every: string, start: string }} schedule
 */
export function lastOccurrenceIndex(schedule, instant) {
  if (instant < schedule.start) return -1;
  if (schedule.every !== 'month') {
    return Math.floor((instantToSeconds(instant) - instantToSeconds(schedule.start)) / FIXED_STEPS[schedule.every]);
  }
  let index = monthOrdinal(instant.slice(0, 7)) - monthOrdinal(schedule.start.slice(0, 7));
  while (occurrenceAt(schedule, index) > instant) index -= 1;
  return index;
}

/**
 * Smallest occurrence >= instant.
 * @param {{ every: string, start: string }} schedule
 */
export function firstOccurrenceAtOrAfter(schedule, instant) {
  const index = lastOccurrenceIndex(schedule, instant);
  if (index >= 0 && occurrenceAt(schedule, index) === instant) return instant;
  return occurrenceAt(schedule, index + 1);
}

/**
 * Smallest occurrence > instant.
 * @param {{ every: string, start: string }} schedule
 */
export function firstOccurrenceAfter(schedule, instant) {
  return occurrenceAt(schedule, lastOccurrenceIndex(schedule, instant) + 1);
}

/**
 * Occurrences of `[nextRun, at]` (nextRun being an occurrence <= at): their
 * number and the greatest of them.
 * @param {{ every: string, start: string }} schedule
 * @returns {{ count: number, latest: string }}
 */
export function dueOccurrences(schedule, nextRun, at) {
  const lastIndex = lastOccurrenceIndex(schedule, at);
  return {
    count: lastIndex - lastOccurrenceIndex(schedule, nextRun) + 1,
    latest: occurrenceAt(schedule, lastIndex),
  };
}
