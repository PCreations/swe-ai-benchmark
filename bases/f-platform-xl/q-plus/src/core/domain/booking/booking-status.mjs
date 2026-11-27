/**
 * Statuts d'une réservation (P1.R3, P2.R4).
 * ACTIVE = confirmed ou waiting.
 */

/** Réservation qui occupe ses places. */
export const STATUS_CONFIRMED = 'confirmed'

/** Réservation en file d'attente. */
export const STATUS_WAITING = 'waiting'

/** Réservation annulée (par cancel ou add_exception). */
export const STATUS_CANCELLED = 'cancelled'

/**
 * @param {{ status: string }} booking
 */
export function isConfirmedBooking(booking) {
  return booking.status === STATUS_CONFIRMED
}

/**
 * @param {{ status: string }} booking
 */
export function isWaitingBooking(booking) {
  return booking.status === STATUS_WAITING
}

/**
 * @param {{ status: string }} booking
 */
export function isCancelledBooking(booking) {
  return booking.status === STATUS_CANCELLED
}

/**
 * Réservation ACTIVE : confirmed ou waiting.
 * @param {{ status: string }} booking
 */
export function isActiveBooking(booking) {
  return isConfirmedBooking(booking) || isWaitingBooking(booking)
}
