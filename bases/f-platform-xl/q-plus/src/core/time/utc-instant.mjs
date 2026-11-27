/**
 * Instants UTC du contrat : 'AAAA-MM-JJTHH:MM:SSZ', à la seconde.
 *
 * En interne, un instant est un nombre de secondes depuis 1970-01-01T00:00:00Z.
 */
import {
  SECONDS_PER_DAY,
  SECONDS_PER_HOUR,
  SECONDS_PER_MINUTE,
  civilFromDayNumber,
  dayNumberFromCivil,
  isExistingCivilDate,
} from './civil-calendar.mjs'
import { padDigits, readDigits } from './digits.mjs'

/** Forme exacte d'un instant du contrat. */
export const INSTANT_PATTERN = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/

/**
 * Découpe un texte de forme instant en champs numériques.
 * @param {string} text
 */
function splitInstantFields(text) {
  return {
    year: readDigits(text, 0, 4),
    month: readDigits(text, 5, 7),
    day: readDigits(text, 8, 10),
    hour: readDigits(text, 11, 13),
    minute: readDigits(text, 14, 16),
    second: readDigits(text, 17, 19),
  }
}

/**
 * Indique si les champs désignent un moment existant (date et heure valides).
 * @param {ReturnType<typeof splitInstantFields>} fields
 */
function areInstantFieldsValid(fields) {
  if (!isExistingCivilDate(fields.year, fields.month, fields.day)) return false
  return fields.hour <= 23 && fields.minute <= 59 && fields.second <= 59
}

/**
 * Indique si une valeur est un instant du contrat, de forme et de valeur valides.
 * @param {unknown} value
 * @returns {value is string}
 */
export function isUtcInstant(value) {
  if (typeof value !== 'string' || !INSTANT_PATTERN.test(value)) return false
  return areInstantFieldsValid(splitInstantFields(value))
}

/**
 * Secondes depuis l'époque d'un instant valide.
 * @param {string} text
 * @returns {number}
 */
export function instantToSeconds(text) {
  const fields = splitInstantFields(text)
  const dayNumber = dayNumberFromCivil(fields.year, fields.month, fields.day)
  const secondOfDay = fields.hour * SECONDS_PER_HOUR + fields.minute * SECONDS_PER_MINUTE + fields.second
  return dayNumber * SECONDS_PER_DAY + secondOfDay
}

/**
 * Découpe un nombre de secondes en jour et seconde du jour.
 * @param {number} seconds
 */
export function splitSeconds(seconds) {
  const dayNumber = Math.floor(seconds / SECONDS_PER_DAY)
  return { dayNumber, secondOfDay: seconds - dayNumber * SECONDS_PER_DAY }
}

/**
 * 'AAAA-MM-JJTHH:MM:SS' (sans suffixe) d'un nombre de secondes.
 * @param {number} seconds
 */
export function formatDateTimeBody(seconds) {
  const { dayNumber, secondOfDay } = splitSeconds(seconds)
  const { year, month, day } = civilFromDayNumber(dayNumber)
  const hour = Math.floor(secondOfDay / SECONDS_PER_HOUR)
  const minute = Math.floor((secondOfDay % SECONDS_PER_HOUR) / SECONDS_PER_MINUTE)
  const second = secondOfDay % SECONDS_PER_MINUTE
  const date = `${padDigits(year, 4)}-${padDigits(month, 2)}-${padDigits(day, 2)}`
  return `${date}T${padDigits(hour, 2)}:${padDigits(minute, 2)}:${padDigits(second, 2)}`
}

/**
 * Instant du contrat ('...Z') d'un nombre de secondes.
 * @param {number} seconds
 */
export function secondsToInstant(seconds) {
  return `${formatDateTimeBody(seconds)}Z`
}
