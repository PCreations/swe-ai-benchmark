/**
 * Proleptic Gregorian arithmetic on day numbers (days since 1970-01-01,
 * a Thursday). Pure integer math, no host clock or time zone.
 */

const ISO_DATE_PATTERN = /^(\d{4})-(\d{2})-(\d{2})$/;

/**
 * @param {number} year
 * @returns {boolean}
 */
export function isGregorianLeapYear(year) {
  return (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0;
}

/**
 * @param {number} year
 * @param {number} month 1..12
 * @returns {number}
 */
export function monthLength(year, month) {
  if (month === 2) {
    return isGregorianLeapYear(year) ? 29 : 28;
  }
  return [4, 6, 9, 11].includes(month) ? 30 : 31;
}

/**
 * Day number of a civil date.
 * @param {number} year
 * @param {number} month
 * @param {number} day
 * @returns {number}
 */
export function dayNumberOf(year, month, day) {
  const y = month <= 2 ? year - 1 : year;
  const era = Math.floor(y / 400);
  const yearOfEra = y - era * 400;
  const marchMonth = month > 2 ? month - 3 : month + 9;
  const dayOfYear = Math.floor((153 * marchMonth + 2) / 5) + day - 1;
  const dayOfEra = yearOfEra * 365 + Math.floor(yearOfEra / 4) - Math.floor(yearOfEra / 100) + dayOfYear;
  return era * 146097 + dayOfEra - 719468;
}

/**
 * Civil date of a day number.
 * @param {number} dayNumber
 * @returns {{ year: number, month: number, day: number }}
 */
export function civilDateOf(dayNumber) {
  const z = dayNumber + 719468;
  const era = Math.floor(z / 146097);
  const doe = z - era * 146097;
  const yoe = Math.floor((doe - Math.floor(doe / 1460) + Math.floor(doe / 36524) - Math.floor(doe / 146096)) / 365);
  const doy = doe - (365 * yoe + Math.floor(yoe / 4) - Math.floor(yoe / 100));
  const mp = Math.floor((5 * doy + 2) / 153);
  const day = doy - Math.floor((153 * mp + 2) / 5) + 1;
  const month = mp < 10 ? mp + 3 : mp - 9;
  return { year: yoe + era * 400 + (month <= 2 ? 1 : 0), month, day };
}

/**
 * Parses a real date `'AAAA-MM-JJ'` (years 0001..9999).
 * @param {unknown} text
 * @returns {number | null} day number, or null
 */
export function parseIsoDate(text) {
  const match = typeof text === 'string' ? ISO_DATE_PATTERN.exec(text) : null;
  if (match === null) {
    return null;
  }
  const [year, month, day] = match.slice(1).map(Number);
  if (year < 1 || month < 1 || month > 12 || day < 1 || day > monthLength(year, month)) {
    return null;
  }
  return dayNumberOf(year, month, day);
}

/**
 * Zero-padded decimal.
 * @param {number} value
 * @param {number} width
 * @returns {string}
 */
export function zeroPad(value, width) {
  return String(value).padStart(width, '0');
}

/**
 * Formats a day number as `'AAAA-MM-JJ'`.
 * @param {number} dayNumber
 * @returns {string}
 */
export function formatIsoDate(dayNumber) {
  const { year, month, day } = civilDateOf(dayNumber);
  return `${zeroPad(year, 4)}-${zeroPad(month, 2)}-${zeroPad(day, 2)}`;
}

/**
 * Weekday index of a day number, Monday = 0 ... Sunday = 6.
 * @param {number} dayNumber
 * @returns {number}
 */
export function mondayBasedWeekday(dayNumber) {
  return (((dayNumber + 3) % 7) + 7) % 7;
}
