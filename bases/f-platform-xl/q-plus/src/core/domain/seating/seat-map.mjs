/**
 * Plan des places d'un créneau numéroté (P11.R3, P11.R5, P12.R1).
 *
 * Les places 1..capacity sont libres sauf celles que tiennent les
 * réservations confirmed du créneau.
 */
import { compareAscending } from '../../shared/ordinal-order.mjs'
import { confirmedBookingsOfSlot } from '../catalog/slot-occupancy.mjs'

/**
 * Places tenues par les réservations confirmed du créneau.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @returns {Set<number>}
 */
export function heldSeats(tenant, slot) {
  const held = new Set()
  for (const booking of confirmedBookingsOfSlot(tenant, slot)) {
    for (const seat of booking.seatNumbers) held.add(seat)
  }
  return held
}

/**
 * Places libres du créneau, liste croissante.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @returns {number[]}
 */
export function freeSeatNumbers(tenant, slot) {
  const held = heldSeats(tenant, slot)
  const free = []
  for (let seat = 1; seat <= slot.capacity; seat += 1) {
    if (!held.has(seat)) free.push(seat)
  }
  return free
}

/**
 * Premier bloc de `size` places consecutives dans une liste croissante de
 * places libres (bloc de plus petit premier numéro), ou null.
 * @param {number[]} freeSeats croissante
 * @param {number} size
 * @returns {number[] | null}
 */
export function firstFittingBlock(freeSeats, size) {
  let runStart = 0
  for (let index = 0; index < freeSeats.length; index += 1) {
    if (index > 0 && freeSeats[index] !== freeSeats[index - 1] + 1) runStart = index
    if (index - runStart + 1 === size) return freeSeats.slice(runStart, index + 1)
  }
  return null
}

/**
 * Bloc libre de plus petit premier numéro pour `size` places, ou null.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @param {number} size
 */
export function findFreeBlock(tenant, slot, size) {
  return firstFittingBlock(freeSeatNumbers(tenant, slot), size)
}

/**
 * Bloc de places consécutives commençant à `first`.
 * @param {number} first
 * @param {number} size
 * @returns {number[]}
 */
export function consecutiveSeats(first, size) {
  return Array.from({ length: size }, (_, index) => first + index)
}

/**
 * Copie triée d'une liste de places.
 * @param {number[]} seats
 */
export function sortedSeats(seats) {
  return [...seats].sort(compareAscending)
}
