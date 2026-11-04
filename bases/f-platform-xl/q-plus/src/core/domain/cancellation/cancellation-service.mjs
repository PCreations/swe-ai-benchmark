/**
 * Annulation par cancel (P1.R6, P8.R3, P9.R4, P11.R5, P12.R1).
 *
 * Totale : statut cancelled, places libérées, remboursement au palier.
 * Partielle (confirmed seulement) : seats = n - k, libère les k places de
 * plus grands numéros, remboursement au prorata, frais ajoutés à F.
 * Les places libérées déclenchent la promotion (sauf at >= starts_at).
 */
import { isWaitingBooking } from '../booking/booking-status.mjs'
import { markBookingCancelled } from '../booking/booking.mjs'
import { promoteAfterRelease } from '../promotion/promotion-engine.mjs'
import { dequeueBooking } from '../queue/waitlist.mjs'
import { releaseAllSeats, releaseHighestSeats } from '../seating/seat-allocation.mjs'
import { emptyRefund, partialCancellationRefund, totalCancellationRefund } from './refund-calculator.mjs'
import { settleRefund } from './refund-settlement.mjs'

/**
 * @typedef {object} CancellationOutcome
 * @property {import('./refund-calculator.mjs').RefundSplit} refund
 * @property {string[]} promoted
 * @property {number[]} keptSeats places gardées (partielle sur créneau numéroté)
 */

/**
 * Annule une réservation en attente : retirée de la file, rien à rendre,
 * aucune place libérée donc aucune promotion.
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @param {import('../booking/booking.mjs').BookingRecord} booking
 * @returns {CancellationOutcome}
 */
function cancelWaitingBooking(slot, booking) {
  dequeueBooking(slot, booking.bookingId)
  markBookingCancelled(booking)
  return { refund: emptyRefund(), promoted: [], keptSeats: [] }
}

/**
 * Annulation totale.
 * @param {import('../confirmation/confirmation.mjs').DomainScope} scope
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @param {import('../booking/booking.mjs').BookingRecord} booking
 * @param {number} rateBp
 * @returns {CancellationOutcome}
 */
export function cancelWholeBooking(scope, slot, booking, rateBp) {
  if (isWaitingBooking(booking)) return cancelWaitingBooking(slot, booking)
  const refund = totalCancellationRefund(booking, rateBp)
  settleRefund(scope.tenant, booking, refund)
  releaseAllSeats(booking)
  markBookingCancelled(booking)
  return { refund, promoted: promoteAfterRelease(scope, slot, scope.atSeconds), keptSeats: [] }
}

/**
 * Annulation partielle de `count` places d'une réservation confirmed.
 * @param {import('../confirmation/confirmation.mjs').DomainScope} scope
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @param {import('../booking/booking.mjs').BookingRecord} booking
 * @param {number} count k, 1 <= k < n
 * @param {number} rateBp
 * @returns {CancellationOutcome}
 */
export function cancelSomeSeats(scope, slot, booking, count, rateBp) {
  const { retainedFeeCents, ...refund } = partialCancellationRefund(booking, count, booking.seats, rateBp)
  settleRefund(scope.tenant, booking, refund)
  booking.retainedFeesCents += retainedFeeCents
  booking.seats -= count
  const keptSeats = slot.numbered ? releaseHighestSeats(booking, count) : []
  return { refund, promoted: promoteAfterRelease(scope, slot, scope.atSeconds), keptSeats }
}
