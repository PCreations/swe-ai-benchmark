/**
 * Annulation d'office des réservations d'une occurrence retirée (P5.R2).
 *
 * Toutes les réservations actives passent cancelled, dans l'ordre de
 * création. Chaque confirmed est remboursée INTÉGRALEMENT (taux forcé
 * 10000) : C au portefeuille, D à la carte ; ses montants valent ensuite 0.
 * Une waiting ne rembourse rien.
 */
import { isConfirmedBooking } from '../booking/booking-status.mjs'
import { markBookingCancelled } from '../booking/booking.mjs'
import { activeBookingsOfSlot } from '../catalog/slot-occupancy.mjs'
import { clearQueue } from '../queue/waitlist.mjs'
import { forcedCancellationRefund } from './refund-calculator.mjs'
import { settleRefund } from './refund-settlement.mjs'

/**
 * Annule d'office une réservation active.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('../booking/booking.mjs').BookingRecord} booking
 */
function cancelOnWithdrawal(tenant, booking) {
  if (isConfirmedBooking(booking)) settleRefund(tenant, booking, forcedCancellationRefund(booking))
  markBookingCancelled(booking)
}

/**
 * Annule d'office toutes les réservations actives du créneau.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @returns {string[]} booking_id annulés, ordre de création
 */
export function cancelAllOnWithdrawal(tenant, slot) {
  const active = activeBookingsOfSlot(tenant, slot)
  for (const booking of active) cancelOnWithdrawal(tenant, booking)
  clearQueue(slot)
  return active.map((booking) => booking.bookingId)
}
