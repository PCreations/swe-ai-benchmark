/**
 * Naive local time (§2.5): minutes since 1970-01-01T00:00 local, times of
 * day `'HH:MM'` and local instants `'AAAA-MM-JJTHH:MM'`.
 */

import { formatIsoDate, zeroPad } from './gregorian.mjs';

/** Minutes in a day; also the value of an end at `'24:00'`. */
export const DAY_MINUTES = 1440;

const CLOCK_TEXT_PATTERN = /^(\d{2}):(\d{2})$/;

/**
 * Parses `'HH:MM'` from `00:00` to `23:59`.
 * @param {unknown} text
 * @returns {number | null} minutes since midnight
 */
export function parseStartClock(text) {
  const match = typeof text === 'string' ? CLOCK_TEXT_PATTERN.exec(text) : null;
  if (match === null) {
    return null;
  }
  const hour = Number(match[1]);
  const minute = Number(match[2]);
  return hour <= 23 && minute <= 59 ? hour * 60 + minute : null;
}

/**
 * Parses an end time: a start time or `'24:00'`.
 * @param {unknown} text
 * @returns {number | null}
 */
export function parseEndClock(text) {
  return text === '24:00' ? DAY_MINUTES : parseStartClock(text);
}

/**
 * Local minute number of a date and a time of day.
 * @param {number} dayNumber
 * @param {number} minuteOfDay
 * @returns {number}
 */
export function localMinuteOf(dayNumber, minuteOfDay) {
  return dayNumber * DAY_MINUTES + minuteOfDay;
}

/**
 * Formats a local minute number as `'AAAA-MM-JJTHH:MM'`.
 * @param {number} minuteNumber
 * @returns {string}
 */
export function formatLocalInstant(minuteNumber) {
  const dayNumber = Math.floor(minuteNumber / DAY_MINUTES);
  const minuteOfDay = minuteNumber - dayNumber * DAY_MINUTES;
  return `${formatIsoDate(dayNumber)}T${zeroPad(Math.floor(minuteOfDay / 60), 2)}:${zeroPad(minuteOfDay % 60, 2)}`;
}
