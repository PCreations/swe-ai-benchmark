/**
 * Cycle de vie d'une réservation (P1.R3, P2.R1, P12.R1, P5.R2).
 *
 *   waiting   -> confirmed  (admission ou promotion)
 *   waiting   -> cancelled  (cancel, add_exception)
 *   confirmed -> cancelled  (cancel total, add_exception)
 *
 * cancelled est terminal. Une transition non prévue est une erreur de
 * programmation (jamais une réponse du contrat) : elle lève
 * IllegalBookingTransitionError.
 */
import { STATUS_CANCELLED, STATUS_CONFIRMED, STATUS_WAITING } from './booking-status.mjs'

/** Statuts atteignables depuis chaque statut. */
export const BOOKING_TRANSITIONS = Object.freeze({
  [STATUS_WAITING]: Object.freeze([STATUS_CONFIRMED, STATUS_CANCELLED]),
  [STATUS_CONFIRMED]: Object.freeze([STATUS_CANCELLED]),
  [STATUS_CANCELLED]: Object.freeze([]),
})

/** Transition de statut interdite par le cycle de vie. */
export class IllegalBookingTransitionError extends Error {
  /**
   * @param {string} bookingId
   * @param {string} from
   * @param {string} to
   */
  constructor(bookingId, from, to) {
    super(`booking ${bookingId} cannot go from ${from} to ${to}`)
    this.name = 'IllegalBookingTransitionError'
  }
}

/**
 * Indique si la transition est permise.
 * @param {string} from
 * @param {string} to
 */
export function canTransition(from, to) {
  return (BOOKING_TRANSITIONS[from] ?? []).includes(to)
}

/**
 * Change le statut d'une réservation après vérification de la transition.
 * @param {{ bookingId: string, status: string }} booking
 * @param {string} to
 */
export function transitionBooking(booking, to) {
  if (!canTransition(booking.status, to)) throw new IllegalBookingTransitionError(booking.bookingId, booking.status, to)
  booking.status = to
}
