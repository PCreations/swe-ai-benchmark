/**
 * Réservations d'un locataire, par booking_id (P3.R3).
 */
import { ERROR_CODES, refuseWhen } from '../../shared/errors.mjs'
import { attachBookingToSlot } from '../catalog/slot.mjs'
import { createBookingRecord } from './booking.mjs'

/**
 * Réservation du locataire, ou undefined.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {unknown} bookingId
 * @returns {import('./booking.mjs').BookingRecord | undefined}
 */
export function findBooking(tenant, bookingId) {
  if (typeof bookingId !== 'string') return undefined
  return Object.hasOwn(tenant.bookings, bookingId) ? tenant.bookings[bookingId] : undefined
}

/**
 * Réservation du locataire ; NOT_FOUND sinon.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {unknown} bookingId
 * @returns {import('./booking.mjs').BookingRecord}
 */
export function requireBooking(tenant, bookingId) {
  const booking = findBooking(tenant, bookingId)
  refuseWhen(booking === undefined, ERROR_CODES.NOT_FOUND)
  return /** @type {import('./booking.mjs').BookingRecord} */ (booking)
}

/**
 * Crée une réservation sur le créneau et l'enregistre.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @param {{ bookingId: string, memberId: string, seats: number }} fields
 */
export function openBooking(tenant, slot, { bookingId, memberId, seats }) {
  tenant.bookingCount += 1
  const booking = createBookingRecord({
    bookingId,
    memberId,
    slotId: slot.slotId,
    seats,
    creationIndex: tenant.bookingCount,
  })
  tenant.bookings[bookingId] = booking
  attachBookingToSlot(slot, bookingId)
  return booking
}
