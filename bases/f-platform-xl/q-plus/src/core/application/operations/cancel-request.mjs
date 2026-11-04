/**
 * Lecture de la demande d'annulation (P8.R3, T70-15).
 *
 * seats absent ou égal aux places restantes n -> totale ; 1 <= seats < n
 * -> partielle (confirmed seulement) ; seats < 1, seats > n, non entier, ou
 * partielle d'une waiting -> INVALID_ARGUMENT.
 */
import { ERROR_CODES, refuseWhen } from '../../shared/errors.mjs'
import { isAbsent, isInteger } from '../../shared/guards.mjs'
import { isWaitingBooking } from '../../domain/booking/booking-status.mjs'

/**
 * @typedef {object} CancelRequest
 * @property {'total' | 'partial'} kind
 * @property {number} count places annulées (k)
 */

/**
 * Indique si `value` est un nombre de places annulables sur n.
 * @param {unknown} value
 * @param {number} held n
 */
function isCancellableCount(value, held) {
  return isInteger(value) && value >= 1 && value <= held
}

/**
 * Nature de l'annulation demandée.
 * @param {import('../../domain/booking/booking.mjs').BookingRecord} booking
 * @param {unknown} seats argument seats
 * @returns {CancelRequest}
 */
export function readCancelRequest(booking, seats) {
  if (isAbsent(seats)) return { kind: 'total', count: booking.seats }
  refuseWhen(!isCancellableCount(seats, booking.seats), ERROR_CODES.INVALID_ARGUMENT)
  const count = /** @type {number} */ (seats)
  if (count === booking.seats) return { kind: 'total', count }
  refuseWhen(isWaitingBooking(booking), ERROR_CODES.INVALID_ARGUMENT)
  return { kind: 'partial', count }
}
