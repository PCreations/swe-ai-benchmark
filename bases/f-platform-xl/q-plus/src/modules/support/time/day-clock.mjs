/**
 * Times of day at quarter-hour granularity (`'HH:MM'`) and weekday codes.
 */

/** Weekday codes, Monday first; index 0 is Monday. */
export const WEEKDAY_CODES = Object.freeze(['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']);

/** Minutes in a day; also the value of an end of range at `'24:00'`. */
export const MINUTES_PER_DAY = 1440;

const CLOCK_PATTERN = /^(\d{2}):(00|15|30|45)$/;

/**
 * Parses a quarter-hour time of day.
 * @param {unknown} text
 * @param {{ allowEndOfDay: boolean }} options `'24:00'` is accepted only for range ends
 * @returns {number | null} minutes since midnight, or null when malformed
 */
export function parseQuarterClock(text, { allowEndOfDay }) {
  if (typeof text !== 'string') {
    return null;
  }
  if (text === '24:00') {
    return allowEndOfDay ? MINUTES_PER_DAY : null;
  }
  const match = CLOCK_PATTERN.exec(text);
  if (match === null) {
    return null;
  }
  const hour = Number(match[1]);
  return hour <= 23 ? hour * 60 + Number(match[2]) : null;
}

/**
 * Formats minutes since midnight as `'HH:MM'` (1440 gives `'24:00'`).
 * @param {number} minutes
 * @returns {string}
 */
export function formatClock(minutes) {
  const hour = String(Math.floor(minutes / 60)).padStart(2, '0');
  const minute = String(minutes % 60).padStart(2, '0');
  return `${hour}:${minute}`;
}

/**
 * Weekday index (Monday = 0) of a day number; 1970-01-01 is a Thursday.
 * @param {number} dayNumber
 * @returns {number}
 */
export function weekdayIndexOfDay(dayNumber) {
  return (((dayNumber + 3) % 7) + 7) % 7;
}

/**
 * Index of a weekday code, or -1.
 * @param {string} code
 * @returns {number}
 */
export function weekdayIndexOfCode(code) {
  return WEEKDAY_CODES.indexOf(code);
}
