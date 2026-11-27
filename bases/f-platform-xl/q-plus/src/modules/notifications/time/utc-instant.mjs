import { daysFromCivil, civilFromDays } from './civil-days.mjs';

/**
 * UTC instants `AAAA-MM-JJTHH:MM:SSZ` (§2.1) converted to and from a count
 * of seconds since 1970-01-01T00:00:00Z.
 */

/** Seconds in a day. */
export const SECONDS_PER_DAY = 86400;

/** Seconds in an hour. */
export const SECONDS_PER_HOUR = 3600;

const INSTANT_PATTERN = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})Z$/;

/**
 * @param {string} instant
 * @returns {number} seconds since the epoch
 */
export function instantToSeconds(instant) {
  const match = INSTANT_PATTERN.exec(instant);
  if (match === null) throw new TypeError(`malformed instant ${instant}`);
  const [year, month, day, hour, minute, second] = match.slice(1).map(Number);
  return daysFromCivil(year, month, day) * SECONDS_PER_DAY + hour * SECONDS_PER_HOUR + minute * 60 + second;
}

/**
 * @param {number} seconds since the epoch
 * @returns {string}
 */
export function secondsToInstant(seconds) {
  const days = Math.floor(seconds / SECONDS_PER_DAY);
  const { year, month, day } = civilFromDays(days);
  const secondOfDay = seconds - days * SECONDS_PER_DAY;
  const hour = Math.floor(secondOfDay / SECONDS_PER_HOUR);
  const minute = Math.floor((secondOfDay % SECONDS_PER_HOUR) / 60);
  const second = secondOfDay % 60;
  return `${pad(year, 4)}-${pad(month, 2)}-${pad(day, 2)}T${pad(hour, 2)}:${pad(minute, 2)}:${pad(second, 2)}Z`;
}

/**
 * @param {number} value
 * @param {number} width
 * @returns {string}
 */
function pad(value, width) {
  return String(value).padStart(width, '0');
}
