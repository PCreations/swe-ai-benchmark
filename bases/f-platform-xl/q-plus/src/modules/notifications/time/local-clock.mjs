import { SECONDS_PER_DAY, SECONDS_PER_HOUR } from './utc-instant.mjs';

/**
 * Local time of a recipient (§6.2): `local = at + utc_offset_minutes`.
 * The offset is fixed, there is no daylight saving time.
 */

/**
 * Euclidean remainder (always non-negative).
 * @param {number} value
 * @param {number} modulus
 * @returns {number}
 */
export function positiveModulo(value, modulus) {
  return ((value % modulus) + modulus) % modulus;
}

/**
 * Local seconds since the epoch.
 * @param {number} utcSeconds
 * @param {number} offsetMinutes
 * @returns {number}
 */
export function toLocalSeconds(utcSeconds, offsetMinutes) {
  return utcSeconds + offsetMinutes * 60;
}

/**
 * Minute of the local day, seconds ignored (07:59:59 → 479).
 * @param {number} utcSeconds
 * @param {number} offsetMinutes
 * @returns {number}
 */
export function localMinuteOfDay(utcSeconds, offsetMinutes) {
  return Math.floor(positiveModulo(toLocalSeconds(utcSeconds, offsetMinutes), SECONDS_PER_DAY) / 60);
}

/**
 * First instant strictly after `utcSeconds` where the local time is
 * `minuteOfDay` (hh:mm:00): today's occurrence, or tomorrow's.
 * @param {number} utcSeconds
 * @param {number} offsetMinutes
 * @param {number} minuteOfDay 0 to 1439
 * @returns {number} UTC seconds
 */
export function nextLocalTimeOfDay(utcSeconds, offsetMinutes, minuteOfDay) {
  const local = toLocalSeconds(utcSeconds, offsetMinutes);
  const startOfDay = local - positiveModulo(local, SECONDS_PER_DAY);
  let candidate = startOfDay + minuteOfDay * 60;
  if (candidate <= local) candidate += SECONDS_PER_DAY;
  return candidate - offsetMinutes * 60;
}

/**
 * First instant strictly after `utcSeconds` where the local minute and
 * second are both zero.
 * @param {number} utcSeconds
 * @param {number} offsetMinutes
 * @returns {number} UTC seconds
 */
export function nextLocalHour(utcSeconds, offsetMinutes) {
  const local = toLocalSeconds(utcSeconds, offsetMinutes);
  const nextHour = local - positiveModulo(local, SECONDS_PER_HOUR) + SECONDS_PER_HOUR;
  return nextHour - offsetMinutes * 60;
}
