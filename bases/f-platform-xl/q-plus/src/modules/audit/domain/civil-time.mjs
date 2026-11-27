/**
 * Proleptic Gregorian UTC arithmetic on instants `AAAA-MM-JJTHH:MM:SSZ`, without leap seconds and
 * without the host clock or time zone (days-from-civil algorithm).
 */

/** Days in a 400-year era. */
const DAYS_PER_ERA = 146_097;

/** Seconds in a day. */
const SECONDS_IN_DAY = 86_400;

/**
 * Days since 1970-01-01 of a civil date.
 * @param {number} year
 * @param {number} month 1..12
 * @param {number} day 1..31
 * @returns {number}
 */
export function daysFromCivil(year, month, day) {
  const shiftedYear = month <= 2 ? year - 1 : year;
  const era = Math.floor(shiftedYear / 400);
  const yearOfEra = shiftedYear - era * 400;
  const dayOfYear = Math.floor((153 * (month + (month > 2 ? -3 : 9)) + 2) / 5) + day - 1;
  const dayOfEra = yearOfEra * 365 + Math.floor(yearOfEra / 4) - Math.floor(yearOfEra / 100) + dayOfYear;
  return era * DAYS_PER_ERA + dayOfEra - 719_468;
}

/**
 * Civil date of a count of days since 1970-01-01.
 * @param {number} days
 * @returns {{year: number, month: number, day: number}}
 */
export function civilFromDays(days) {
  const shifted = days + 719_468;
  const era = Math.floor(shifted / DAYS_PER_ERA);
  const dayOfEra = shifted - era * DAYS_PER_ERA;
  const yearOfEra = Math.floor((dayOfEra - Math.floor(dayOfEra / 1460) + Math.floor(dayOfEra / 36524) - Math.floor(dayOfEra / 146096)) / 365);
  const dayOfYear = dayOfEra - (365 * yearOfEra + Math.floor(yearOfEra / 4) - Math.floor(yearOfEra / 100));
  const monthIndex = Math.floor((5 * dayOfYear + 2) / 153);
  const day = dayOfYear - Math.floor((153 * monthIndex + 2) / 5) + 1;
  const month = monthIndex < 10 ? monthIndex + 3 : monthIndex - 9;
  return { year: yearOfEra + era * 400 + (month <= 2 ? 1 : 0), month, day };
}

/**
 * Seconds since 1970-01-01T00:00:00Z of an instant.
 * @param {string} instant
 * @returns {number}
 */
export function instantToEpochSeconds(instant) {
  const [year, month, day, hours, minutes, seconds] = instant.match(/[0-9]+/g).map(Number);
  return daysFromCivil(year, month, day) * SECONDS_IN_DAY + hours * 3600 + minutes * 60 + seconds;
}

/**
 * @param {number} value
 * @param {number} width
 * @returns {string}
 */
function padNumber(value, width) {
  return String(value).padStart(width, '0');
}

/**
 * Instant of a count of seconds since the epoch.
 * @param {number} epochSeconds
 * @returns {string}
 */
export function epochSecondsToInstant(epochSeconds) {
  const days = Math.floor(epochSeconds / SECONDS_IN_DAY);
  const secondOfDay = epochSeconds - days * SECONDS_IN_DAY;
  const { year, month, day } = civilFromDays(days);
  const time = [Math.floor(secondOfDay / 3600), Math.floor((secondOfDay % 3600) / 60), secondOfDay % 60];
  return `${padNumber(year, 4)}-${padNumber(month, 2)}-${padNumber(day, 2)}T${time.map((part) => padNumber(part, 2)).join(':')}Z`;
}

/**
 * Instant moved back by a number of whole days.
 * @param {string} instant
 * @param {number} days
 * @returns {string}
 */
export function subtractDays(instant, days) {
  return epochSecondsToInstant(instantToEpochSeconds(instant) - days * SECONDS_IN_DAY);
}
