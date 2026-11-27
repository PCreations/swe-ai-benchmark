/**
 * Réponses de cancel (P1.R6, P8.R3, P9.R3, P9.R4, P11.R5, P12.R1).
 *
 * Totale : booking_id, status 'cancelled', promoted, refunded_cents,
 * refund { credits_cents, card_cents }, refund_rate_bp.
 * Partielle : idem avec status 'confirmed', seats (places restantes) et,
 * sur un créneau numéroté, seat_numbers (places gardées).
 */
import { successResponse } from '../../shared/results.mjs'

/**
 * Champs de remboursement.
 * @param {import('../../domain/cancellation/refund-calculator.mjs').RefundSplit} refund
 */
export function refundFields(refund) {
  return {
    refunded_cents: refund.refundedCents,
    refund: { credits_cents: refund.creditsCents, card_cents: refund.cardCents },
  }
}

/**
 * Réponse d'une annulation totale.
 * @param {import('../../domain/booking/booking.mjs').BookingRecord} booking
 * @param {import('../../domain/cancellation/cancellation-service.mjs').CancellationOutcome} outcome
 * @param {number} rateBp
 */
export function presentTotalCancellation(booking, outcome, rateBp) {
  return successResponse({
    booking_id: booking.bookingId,
    status: booking.status,
    promoted: outcome.promoted,
    ...refundFields(outcome.refund),
    refund_rate_bp: rateBp,
  })
}

/**
 * Réponse d'une annulation partielle.
 * @param {import('../../domain/booking/booking.mjs').BookingRecord} booking
 * @param {import('../../domain/catalog/slot.mjs').SlotRecord} slot
 * @param {import('../../domain/cancellation/cancellation-service.mjs').CancellationOutcome} outcome
 * @param {number} rateBp
 */
export function presentPartialCancellation(booking, slot, outcome, rateBp) {
  const response = { ...presentTotalCancellation(booking, outcome, rateBp), seats: booking.seats }
  return slot.numbered ? { ...response, seat_numbers: outcome.keptSeats } : response
}
