/**
 * Migration d'un créneau vers des places numérotées (P11.R1, P11.R2).
 *
 * Seules les réservations confirmed reçoivent des places. Ordre : seats
 * DÉCROISSANT, puis booking_id CROISSANT (comparaison ordinale UTF-16).
 * Chacune reçoit le bloc consécutif qui suit le précédent, à partir de 1.
 * L'affectation ne dépend que de l'ensemble {booking_id, seats}.
 */
import { compareOrdinal } from '../../shared/ordinal-order.mjs'
import { confirmedBookingsOfSlot } from '../catalog/slot-occupancy.mjs'
import { markSlotNumbered } from '../catalog/slot.mjs'
import { assignSeats } from './seat-allocation.mjs'
import { consecutiveSeats } from './seat-map.mjs'

/** Numéro de la première place d'un créneau numéroté. */
export const FIRST_SEAT_NUMBER = 1

/**
 * Comparateur de l'ordre d'affectation.
 * @param {{ bookingId: string, seats: number }} left
 * @param {{ bookingId: string, seats: number }} right
 */
export function compareMigrationOrder(left, right) {
  if (left.seats !== right.seats) return right.seats - left.seats
  return compareOrdinal(left.bookingId, right.bookingId)
}

/**
 * Affectation calculée, sans effet : liste de { bookingId, seatNumbers }.
 * @param {{ bookingId: string, seats: number }[]} bookings réservations confirmed
 * @returns {{ bookingId: string, seatNumbers: number[] }[]}
 */
export function computeSeatAssignment(bookings) {
  const ordered = [...bookings].sort(compareMigrationOrder)
  let next = FIRST_SEAT_NUMBER
  return ordered.map((booking) => {
    const seatNumbers = consecutiveSeats(next, booking.seats)
    next += booking.seats
    return { bookingId: booking.bookingId, seatNumbers }
  })
}

/**
 * Numérote le créneau et attribue les places des réservations confirmed.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @returns {{ bookingId: string, seatNumbers: number[] }[]} ordre d'affectation
 */
export function migrateSlotToNumberedSeats(tenant, slot) {
  const assignment = computeSeatAssignment(confirmedBookingsOfSlot(tenant, slot))
  for (const { bookingId, seatNumbers } of assignment) assignSeats(tenant.bookings[bookingId], seatNumbers)
  markSlotNumbered(slot)
  return assignment
}
