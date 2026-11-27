/**
 * Calendrier grégorien proleptique, sans `Date` ni fuseau de l'hôte.
 *
 * Un jour est repéré par son numéro de jour depuis le 1970-01-01 (jour 0).
 * Algorithmes « days from civil » / « civil from days » (H. Hinnant).
 */

/** Secondes dans un jour civil UTC. */
export const SECONDS_PER_DAY = 86400

/** Secondes dans une heure. */
export const SECONDS_PER_HOUR = 3600

/** Secondes dans une minute. */
export const SECONDS_PER_MINUTE = 60

/**
 * Année bissextile grégorienne.
 * @param {number} year
 */
export function isLeapYear(year) {
  return (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0
}

/**
 * Nombre de jours du mois (1..12) de l'année.
 * @param {number} year
 * @param {number} month
 */
export function daysInMonth(year, month) {
  const lengths = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
  if (month === 2 && isLeapYear(year)) return 29
  return lengths[month - 1]
}

/**
 * Indique si (year, month, day) désigne une date existante.
 * @param {number} year
 * @param {number} month
 * @param {number} day
 */
export function isExistingCivilDate(year, month, day) {
  if (month < 1 || month > 12) return false
  return day >= 1 && day <= daysInMonth(year, month)
}

/**
 * Numéro de jour (depuis 1970-01-01) d'une date civile.
 * @param {number} year
 * @param {number} month 1..12
 * @param {number} day 1..31
 * @returns {number}
 */
export function dayNumberFromCivil(year, month, day) {
  const shiftedYear = month <= 2 ? year - 1 : year
  const era = Math.floor(shiftedYear / 400)
  const yearOfEra = shiftedYear - era * 400
  const shiftedMonth = month > 2 ? month - 3 : month + 9
  const dayOfYear = Math.floor((153 * shiftedMonth + 2) / 5) + day - 1
  const dayOfEra = yearOfEra * 365 + Math.floor(yearOfEra / 4) - Math.floor(yearOfEra / 100) + dayOfYear
  return era * 146097 + dayOfEra - 719468
}

/**
 * Date civile d'un numéro de jour.
 * @param {number} dayNumber
 * @returns {{ year: number, month: number, day: number }}
 */
export function civilFromDayNumber(dayNumber) {
  const shifted = dayNumber + 719468
  const era = Math.floor(shifted / 146097)
  const dayOfEra = shifted - era * 146097
  const yearOfEra = Math.floor(
    (dayOfEra - Math.floor(dayOfEra / 1460) + Math.floor(dayOfEra / 36524) - Math.floor(dayOfEra / 146096)) / 365,
  )
  const dayOfYear = dayOfEra - (365 * yearOfEra + Math.floor(yearOfEra / 4) - Math.floor(yearOfEra / 100))
  const shiftedMonth = Math.floor((5 * dayOfYear + 2) / 153)
  const day = dayOfYear - Math.floor((153 * shiftedMonth + 2) / 5) + 1
  const month = shiftedMonth < 10 ? shiftedMonth + 3 : shiftedMonth - 9
  return { year: yearOfEra + era * 400 + (month <= 2 ? 1 : 0), month, day }
}

/**
 * Jour de semaine ISO 8601 (1 = lundi ... 7 = dimanche) d'un numéro de jour.
 * Le 1970-01-01 était un jeudi (4).
 * @param {number} dayNumber
 * @returns {number}
 */
export function isoWeekdayOfDayNumber(dayNumber) {
  return ((((dayNumber + 3) % 7) + 7) % 7) + 1
}

/**
 * Numéro de jour du dernier dimanche d'un mois.
 * @param {number} year
 * @param {number} month
 */
export function lastSundayOfMonth(year, month) {
  const lastDay = dayNumberFromCivil(year, month, daysInMonth(year, month))
  return lastDay - (isoWeekdayOfDayNumber(lastDay) % 7)
}
