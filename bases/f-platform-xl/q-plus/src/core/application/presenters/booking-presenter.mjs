/**
 * Vue d'une réservation, telle que reserve et get_booking la rendent
 * (P1.R7, P2.R3, P6.R1, P7.R3, P8.R2, P9.R4, P10.R1, P11.R3).
 *
 * - toujours : booking_id, member_id, slot_id, status, seats, no_show ;
 * - status != 'waiting' : amount_cents, paid_credits_cents, paid_card_cents ;
 * - status = 'waiting' : position (rang 1-base dans la file) ;
 * - confirmed sur un créneau numéroté : seat_numbers.
 */
import { successResponse } from '../../shared/results.mjs'
import { isConfirmedBooking, isWaitingBooking } from '../../domain/booking/booking-status.mjs'
import { queuePosition } from '../../domain/queue/waitlist.mjs'

/**
 * Champs communs à toute vue.
 * @param {import('../../domain/booking/booking.mjs').BookingRecord} booking
 */
function baseBookingFields(booking) {
  return {
    booking_id: booking.bookingId,
    member_id: booking.memberId,
    slot_id: booking.slotId,
    status: booking.status,
    seats: booking.seats,
    no_show: booking.noShow,
  }
}

/**
 * Montants d'une réservation qui n'est pas en attente.
 * @param {import('../../domain/booking/booking.mjs').BookingRecord} booking
 */
function paymentFields(booking) {
  return {
    amount_cents: booking.amountCents,
    paid_credits_cents: booking.paidCreditsCents,
    paid_card_cents: booking.paidCardCents,
  }
}

/**
 * Champs dépendant du statut.
 * @param {import('../../domain/booking/booking.mjs').BookingRecord} booking
 * @param {import('../../domain/catalog/slot.mjs').SlotRecord | undefined} slot
 */
function statusFields(booking, slot) {
  if (isWaitingBooking(booking)) return { position: slot ? queuePosition(slot, booking.bookingId) : 0 }
  const fields = paymentFields(booking)
  if (isConfirmedBooking(booking) && slot?.numbered) return { ...fields, seat_numbers: [...booking.seatNumbers] }
  return fields
}

/**
 * Vue de la réservation à l'instant présent.
 * @param {import('../../domain/booking/booking.mjs').BookingRecord} booking
 * @param {import('../../domain/catalog/slot.mjs').SlotRecord | undefined} slot créneau courant, s'il existe
 */
export function presentBooking(booking, slot) {
  return successResponse({ ...baseBookingFields(booking), ...statusFields(booking, slot) })
}
