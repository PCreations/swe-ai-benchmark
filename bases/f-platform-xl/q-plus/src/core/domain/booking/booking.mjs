/**
 * Réservation (P1.R3) : booking_id = request_id de la requête créatrice.
 *
 * Montants (P7.R3, P8.R2, P9.R4) : amount_cents = A, paid_credits_cents = C,
 * paid_card_cents = D, avec A = C + D ; retainedFeesCents = F, la somme des
 * frais d'annulation partielle retenus.
 */
import { assertCents } from '../../shared/cents.mjs'
import { STATUS_CANCELLED, STATUS_CONFIRMED, STATUS_WAITING } from './booking-status.mjs'
import { transitionBooking } from './booking-lifecycle.mjs'

/**
 * @typedef {object} BookingRecord
 * @property {string} bookingId
 * @property {string} memberId
 * @property {string} slotId
 * @property {number} seats
 * @property {string} status
 * @property {number} creationIndex rang de création dans le locataire
 * @property {number} amountCents A
 * @property {number} paidCreditsCents C
 * @property {number} paidCardCents D
 * @property {number} retainedFeesCents F
 * @property {boolean} noShow absence enregistrée (P10.R1)
 * @property {number[]} seatNumbers places tenues (créneau numéroté), croissantes
 * @property {string | null} confirmedAt instant de confirmation (P1.R3)
 * @property {number | null} confirmationRank rang de confirmation (P1.R3)
 */

/**
 * Nouvelle réservation, encore sans statut d'admission (waiting tant que
 * l'admission ne l'a pas confirmée).
 * @param {{ bookingId: string, memberId: string, slotId: string, seats: number, creationIndex: number }} fields
 * @returns {BookingRecord}
 */
export function createBookingRecord({ bookingId, memberId, slotId, seats, creationIndex }) {
  return {
    bookingId,
    memberId,
    slotId,
    seats,
    status: STATUS_WAITING,
    creationIndex,
    amountCents: 0,
    paidCreditsCents: 0,
    paidCardCents: 0,
    retainedFeesCents: 0,
    noShow: false,
    seatNumbers: [],
    confirmedAt: null,
    confirmationRank: null,
  }
}

/**
 * Passe la réservation à confirmed.
 * @param {BookingRecord} booking
 */
export function markBookingConfirmed(booking) {
  transitionBooking(booking, STATUS_CONFIRMED)
}

/**
 * Passe la réservation à cancelled ; elle ne tient plus de place.
 * @param {BookingRecord} booking
 */
export function markBookingCancelled(booking) {
  transitionBooking(booking, STATUS_CANCELLED)
  booking.seatNumbers = []
}

/**
 * Enregistre l'absence de la réservation (P10.R1).
 * @param {BookingRecord} booking
 */
export function markBookingNoShow(booking) {
  booking.noShow = true
}

/**
 * Retire des montants restants la part remboursée.
 * @param {BookingRecord} booking
 * @param {{ creditsCents: number, cardCents: number }} refund
 */
export function deductRefundFromBooking(booking, refund) {
  booking.paidCreditsCents = assertCents(booking.paidCreditsCents - refund.creditsCents, 'paid_credits_cents')
  booking.paidCardCents = assertCents(booking.paidCardCents - refund.cardCents, 'paid_card_cents')
  booking.amountCents = booking.paidCreditsCents + booking.paidCardCents
}
