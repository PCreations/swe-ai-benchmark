/**
 * Heures murales 'HH:MM' (00:00 à 23:59), start_time de create_recurring.
 */
import { SECONDS_PER_HOUR, SECONDS_PER_MINUTE } from './civil-calendar.mjs'
import { readDigits } from './digits.mjs'

/** Forme exacte d'une heure du contrat. */
export const TIME_OF_DAY_PATTERN = /^\d{2}:\d{2}$/

/**
 * Indique si une valeur est une heure 'HH:MM' de 00:00 à 23:59.
 * @param {unknown} value
 * @returns {value is string}
 */
export function isTimeOfDay(value) {
  if (typeof value !== 'string' || !TIME_OF_DAY_PATTERN.test(value)) return false
  return readDigits(value, 0, 2) <= 23 && readDigits(value, 3, 5) <= 59
}

/**
 * Seconde du jour d'une heure 'HH:MM' valide.
 * @param {string} text
 */
export function timeOfDayToSeconds(text) {
  return readDigits(text, 0, 2) * SECONDS_PER_HOUR + readDigits(text, 3, 5) * SECONDS_PER_MINUTE
}
