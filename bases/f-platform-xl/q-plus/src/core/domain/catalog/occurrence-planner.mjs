/**
 * Planification des occurrences d'une série (P9.R5) : une occurrence par
 * date locale de [from_date, until_date] dont le jour ISO vaut weekday,
 * débutant à start_time en heure murale du site.
 */
import { dateToDayNumber, dayNumberToDate, dayNumbersOnWeekday } from '../../time/local-date.mjs'
import { SECONDS_PER_DAY } from '../../time/civil-calendar.mjs'
import { timeOfDayToSeconds } from '../../time/time-of-day.mjs'
import { secondsToInstant } from '../../time/utc-instant.mjs'
import { wallSecondsToInstant } from '../../time/zone-conversion.mjs'

/**
 * @typedef {object} PlannedOccurrence
 * @property {string} date date locale
 * @property {string} startsAt instant UTC du début
 */

/**
 * Dates locales des occurrences, ordre chronologique.
 * @param {{ weekday: number, fromDate: string, untilDate: string }} plan
 * @returns {string[]}
 */
export function plannedOccurrenceDates({ weekday, fromDate, untilDate }) {
  const days = dayNumbersOnWeekday(dateToDayNumber(fromDate), dateToDayNumber(untilDate), weekday)
  return days.map(dayNumberToDate)
}

/**
 * Instant UTC de '<date> <start_time>' en heure murale du fuseau.
 * @param {string} date
 * @param {string} startTime
 * @param {string} timezone
 */
export function occurrenceStartInstant(date, startTime, timezone) {
  const wall = dateToDayNumber(date) * SECONDS_PER_DAY + timeOfDayToSeconds(startTime)
  return secondsToInstant(wallSecondsToInstant(timezone, wall))
}

/**
 * Occurrences planifiées (date et début UTC), ordre chronologique.
 * @param {{ weekday: number, startTime: string, fromDate: string, untilDate: string, timezone: string }} plan
 * @returns {PlannedOccurrence[]}
 */
export function planOccurrences(plan) {
  return plannedOccurrenceDates(plan).map((date) => ({
    date,
    startsAt: occurrenceStartInstant(date, plan.startTime, plan.timezone),
  }))
}

/**
 * Nombre de jours de from_date à until_date (négatif si inversées).
 * @param {string} fromDate
 * @param {string} untilDate
 */
export function seriesSpanDays(fromDate, untilDate) {
  return dateToDayNumber(untilDate) - dateToDayNumber(fromDate)
}
