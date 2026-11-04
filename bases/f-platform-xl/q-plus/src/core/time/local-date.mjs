/**
 * Dates de calendrier 'AAAA-MM-JJ' (create_recurring, add_exception).
 */
import {
  civilFromDayNumber,
  dayNumberFromCivil,
  isExistingCivilDate,
  isoWeekdayOfDayNumber,
} from './civil-calendar.mjs'
import { padDigits, readDigits } from './digits.mjs'

/** Forme exacte d'une date du contrat. */
export const DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/

/**
 * Indique si une valeur est une date bien formée et existante.
 * @param {unknown} value
 * @returns {value is string}
 */
export function isCalendarDate(value) {
  if (typeof value !== 'string' || !DATE_PATTERN.test(value)) return false
  return isExistingCivilDate(readDigits(value, 0, 4), readDigits(value, 5, 7), readDigits(value, 8, 10))
}

/**
 * Numéro de jour d'une date valide.
 * @param {string} text
 */
export function dateToDayNumber(text) {
  return dayNumberFromCivil(readDigits(text, 0, 4), readDigits(text, 5, 7), readDigits(text, 8, 10))
}

/**
 * Date 'AAAA-MM-JJ' d'un numéro de jour.
 * @param {number} dayNumber
 */
export function dayNumberToDate(dayNumber) {
  const { year, month, day } = civilFromDayNumber(dayNumber)
  return `${padDigits(year, 4)}-${padDigits(month, 2)}-${padDigits(day, 2)}`
}

/**
 * Jour ISO (1 = lundi) d'une date valide.
 * @param {string} text
 */
export function isoWeekdayOfDate(text) {
  return isoWeekdayOfDayNumber(dateToDayNumber(text))
}

/**
 * Numéros de jour de [fromDay, untilDay] dont le jour ISO vaut `weekday`,
 * en ordre croissant.
 * @param {number} fromDay
 * @param {number} untilDay
 * @param {number} weekday
 * @returns {number[]}
 */
export function dayNumbersOnWeekday(fromDay, untilDay, weekday) {
  const offset = (weekday - isoWeekdayOfDayNumber(fromDay) + 7) % 7
  const days = []
  for (let day = fromDay + offset; day <= untilDay; day += 7) days.push(day)
  return days
}
