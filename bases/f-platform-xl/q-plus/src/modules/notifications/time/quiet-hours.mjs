import { localMinuteOfDay } from './local-clock.mjs';

/**
 * Quiet hours `{ start, end }` in local `HH:MM` (§6.2). With `s` and `e`
 * the minutes of start and end and `m` the local minute of day:
 * - `s < e`: quiet when `s ≤ m < e`;
 * - `s > e` (spans midnight): quiet when `m ≥ s` or `m < e`.
 */

/**
 * Minutes since midnight of an `HH:MM` string.
 * @param {string} clock
 * @returns {number}
 */
export function clockToMinutes(clock) {
  return Number(clock.slice(0, 2)) * 60 + Number(clock.slice(3, 5));
}

/**
 * @param {number} minute local minute of day
 * @param {number} start
 * @param {number} end
 * @returns {boolean}
 */
export function minuteIsQuiet(minute, start, end) {
  if (start < end) return minute >= start && minute < end;
  return minute >= start || minute < end;
}

/**
 * @param {{ start: string, end: string }} quietHours
 * @param {number} utcSeconds
 * @param {number} offsetMinutes
 * @returns {boolean}
 */
export function isWithinQuietHours(quietHours, utcSeconds, offsetMinutes) {
  const minute = localMinuteOfDay(utcSeconds, offsetMinutes);
  return minuteIsQuiet(minute, clockToMinutes(quietHours.start), clockToMinutes(quietHours.end));
}
