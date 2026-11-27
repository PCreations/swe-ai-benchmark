/**
 * Validation des arguments de create_recurring (P9.R5, T70-08, N-01, N-04).
 *
 * series_id absent ou vide, weekday hors 1..7, start_time hors 'HH:MM'
 * (00:00 à 23:59), capacity non entière ou hors de 1..10000, date mal
 * formée, from_date > until_date, plage de plus de 366 jours, ou plage sans
 * jour weekday -> INVALID_ARGUMENT.
 */
import { ERROR_CODES, refuseWhen } from '../../shared/errors.mjs'
import { parseArguments } from '../../contract/argument-schema.mjs'
import { MAX_SERIES_SPAN_DAYS } from '../../contract/limits.mjs'
import { CREATE_RECURRING_ARGUMENTS } from '../../contract/operation-arguments.mjs'
import { plannedOccurrenceDates, seriesSpanDays } from '../../domain/catalog/occurrence-planner.mjs'

/**
 * @typedef {object} RecurringRequest
 * @property {string} seriesId
 * @property {number} weekday
 * @property {string} startTime
 * @property {number} capacity
 * @property {string} fromDate
 * @property {string} untilDate
 */

/**
 * Indique si la plage est ordonnée et couvre au plus 366 dates.
 * @param {string} fromDate
 * @param {string} untilDate
 */
export function isAcceptableSpan(fromDate, untilDate) {
  const span = seriesSpanDays(fromDate, untilDate)
  return span >= 0 && span <= MAX_SERIES_SPAN_DAYS
}

/**
 * Arguments validés de create_recurring.
 * @param {Record<string, unknown>} args
 * @returns {RecurringRequest}
 */
export function readRecurringRequest(args) {
  const request = /** @type {RecurringRequest} */ (parseArguments(args, CREATE_RECURRING_ARGUMENTS))
  refuseWhen(!isAcceptableSpan(request.fromDate, request.untilDate), ERROR_CODES.INVALID_ARGUMENT)
  refuseWhen(plannedOccurrenceDates(request).length === 0, ERROR_CODES.INVALID_ARGUMENT)
  return request
}
