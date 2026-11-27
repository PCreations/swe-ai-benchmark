/**
 * UTC instants `'AAAA-MM-JJTHH:MM:SSZ'` represented as integer seconds since
 * 1970-01-01T00:00:00Z.
 */

import { SECONDS_PER_DAY, daysFromCivil, daysInMonth, formatCivilDate, padNumber } from './civil-calendar.mjs';

const INSTANT_PATTERN = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})Z$/;

/**
 * @param {number[]} parts year, month, day, hour, minute, second
 * @returns {boolean}
 */
function instantPartsAreValid([year, month, day, hour, minute, second]) {
  if (year < 1 || month < 1 || month > 12) {
    return false;
  }
  if (day < 1 || day > daysInMonth(year, month)) {
    return false;
  }
  return hour <= 23 && minute <= 59 && second <= 59;
}

/**
 * Parses an instant.
 * @param {unknown} text
 * @returns {number | null} epoch seconds, or null when malformed
 */
export function parseInstant(text) {
  if (typeof text !== 'string') {
    return null;
  }
  const match = INSTANT_PATTERN.exec(text);
  if (match === null) {
    return null;
  }
  const parts = match.slice(1).map(Number);
  if (!instantPartsAreValid(parts)) {
    return null;
  }
  const [year, month, day, hour, minute, second] = parts;
  return daysFromCivil(year, month, day) * SECONDS_PER_DAY + hour * 3600 + minute * 60 + second;
}

/**
 * Formats epoch seconds as an instant, seconds included.
 * @param {number} seconds
 * @returns {string}
 */
export function formatInstant(seconds) {
  const dayNumber = Math.floor(seconds / SECONDS_PER_DAY);
  const secondOfDay = seconds - dayNumber * SECONDS_PER_DAY;
  const hour = Math.floor(secondOfDay / 3600);
  const minute = Math.floor((secondOfDay % 3600) / 60);
  const second = secondOfDay % 60;
  return `${formatCivilDate(dayNumber)}T${padNumber(hour, 2)}:${padNumber(minute, 2)}:${padNumber(second, 2)}Z`;
}

/**
 * Formats a nullable instant.
 * @param {number | null} seconds
 * @returns {string | null}
 */
export function formatOptionalInstant(seconds) {
  return seconds === null ? null : formatInstant(seconds);
}

/**
 * Local day number of an instant for a fixed UTC offset.
 * @param {number} seconds epoch seconds
 * @param {number} offsetMinutes local = UTC + offset
 * @returns {number}
 */
export function localDayOf(seconds, offsetMinutes) {
  return Math.floor((seconds + offsetMinutes * 60) / SECONDS_PER_DAY);
}
