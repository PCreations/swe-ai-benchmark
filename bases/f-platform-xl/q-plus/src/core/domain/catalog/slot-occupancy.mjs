/**
 * Occupation d'un créneau (P1.R7, P6.R1) : booked est la SOMME des seats
 * des réservations confirmed ; available = capacity - booked.
 */
import { sumOf } from '../../shared/integer-math.mjs'
import { isActiveBooking, isConfirmedBooking } from '../booking/booking-status.mjs'

/**
 * Réservations du créneau, dans l'ordre de création.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('./slot.mjs').SlotRecord} slot
 * @returns {import('../booking/booking.mjs').BookingRecord[]}
 */
export function bookingsOfSlot(tenant, slot) {
  return slot.bookingIds.map((bookingId) => tenant.bookings[bookingId])
}

/**
 * Réservations confirmed du créneau, ordre de création.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('./slot.mjs').SlotRecord} slot
 */
export function confirmedBookingsOfSlot(tenant, slot) {
  return bookingsOfSlot(tenant, slot).filter(isConfirmedBooking)
}

/**
 * Réservations actives (confirmed et waiting) du créneau, ordre de création.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('./slot.mjs').SlotRecord} slot
 */
export function activeBookingsOfSlot(tenant, slot) {
  return bookingsOfSlot(tenant, slot).filter(isActiveBooking)
}

/**
 * Places occupées : somme des seats confirmed.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('./slot.mjs').SlotRecord} slot
 */
export function bookedSeatCount(tenant, slot) {
  return sumOf(confirmedBookingsOfSlot(tenant, slot).map((booking) => booking.seats))
}

/**
 * Places disponibles : capacity - booked.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('./slot.mjs').SlotRecord} slot
 */
export function availableSeatCount(tenant, slot) {
  return slot.capacity - bookedSeatCount(tenant, slot)
}

/**
 * Indique si le membre a déjà une réservation ACTIVE sur le créneau (P2.R4).
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('./slot.mjs').SlotRecord} slot
 * @param {string} memberId
 */
export function hasActiveBookingOnSlot(tenant, slot, memberId) {
  return activeBookingsOfSlot(tenant, slot).some((booking) => booking.memberId === memberId)
}
