/**
 * Invariants de cohérence de l'état du cœur.
 *
 * Ils découlent des règles : A = C + D (P8.R2), soldes >= 0 (P8.R1),
 * file = réservations waiting du créneau (P2.R3), places numérotées
 * tenues par les seules confirmed, sans chevauchement (P11). Ils sont
 * vérifiés à la restauration d'un instantané et par les tests.
 */
import { isActiveBooking, isConfirmedBooking, isWaitingBooking } from '../domain/booking/booking-status.mjs'

/**
 * Violations des montants d'une réservation.
 * @param {import('../domain/booking/booking.mjs').BookingRecord} booking
 * @returns {string[]}
 */
export function bookingAmountViolations(booking) {
  const { amountCents, paidCreditsCents, paidCardCents, retainedFeesCents } = booking
  const violations = []
  if (amountCents !== paidCreditsCents + paidCardCents) violations.push('amount != credits + card')
  if (Math.min(amountCents, paidCreditsCents, paidCardCents, retainedFeesCents) < 0) violations.push('negative amount')
  return violations.map((violation) => `booking ${booking.bookingId}: ${violation}`)
}

/**
 * Violations des liens réservation -> créneau et membre.
 * @param {import('../domain/tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('../domain/booking/booking.mjs').BookingRecord} booking
 * @returns {string[]}
 */
export function bookingLinkViolations(tenant, booking) {
  const slot = tenant.slots[booking.slotId]
  const violations = []
  if (!Object.hasOwn(tenant.members, booking.memberId)) violations.push('unknown member')
  if (isActiveBooking(booking) && !slot) violations.push('active without slot')
  const isQueued = Boolean(slot) && slot.waiting.includes(booking.bookingId)
  if (isWaitingBooking(booking) && slot && !isQueued) violations.push('waiting outside queue')
  return violations.map((violation) => `booking ${booking.bookingId}: ${violation}`)
}

/**
 * Indique si une entrée de file est une réservation waiting du créneau.
 * @param {import('../domain/tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('../domain/catalog/slot.mjs').SlotRecord} slot
 * @param {string} bookingId
 */
function isProperQueueEntry(tenant, slot, bookingId) {
  const booking = tenant.bookings[bookingId]
  return Boolean(booking) && isWaitingBooking(booking) && booking.slotId === slot.slotId
}

/**
 * Violations de la file d'un créneau.
 * @param {import('../domain/tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('../domain/catalog/slot.mjs').SlotRecord} slot
 * @returns {string[]}
 */
export function queueViolations(tenant, slot) {
  return slot.waiting
    .filter((bookingId) => !isProperQueueEntry(tenant, slot, bookingId))
    .map((bookingId) => `slot ${slot.slotId}: queue entry ${bookingId} is not a waiting booking of the slot`)
}

/**
 * Nombre de places qu'une réservation doit tenir sur ce créneau.
 * @param {import('../domain/catalog/slot.mjs').SlotRecord} slot
 * @param {import('../domain/booking/booking.mjs').BookingRecord} booking
 */
function expectedSeatCount(slot, booking) {
  return slot.numbered && isConfirmedBooking(booking) ? booking.seats : 0
}

/**
 * Violations des places numérotées d'un créneau.
 * @param {import('../domain/tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('../domain/catalog/slot.mjs').SlotRecord} slot
 * @returns {string[]}
 */
export function seatViolations(tenant, slot) {
  const violations = []
  const held = new Set()
  for (const booking of slot.bookingIds.map((bookingId) => tenant.bookings[bookingId])) {
    const expected = expectedSeatCount(slot, booking)
    if (booking.seatNumbers.length !== expected) violations.push(`booking ${booking.bookingId} holds a wrong seat count`)
    for (const seat of booking.seatNumbers) {
      if (held.has(seat) || seat < 1 || seat > slot.capacity) violations.push(`seat ${seat} invalid or held twice`)
      held.add(seat)
    }
  }
  return violations.map((violation) => `slot ${slot.slotId}: ${violation}`)
}

/**
 * Violations d'un locataire.
 * @param {import('../domain/tenancy/tenant.mjs').TenantRecord} tenant
 * @returns {string[]}
 */
export function tenantViolations(tenant) {
  const negativeBalances = Object.values(tenant.members)
    .filter((member) => member.balanceCents < 0)
    .map((member) => `member ${member.memberId}: negative balance`)
  const bookingIssues = Object.values(tenant.bookings).flatMap((booking) => [
    ...bookingAmountViolations(booking),
    ...bookingLinkViolations(tenant, booking),
  ])
  const slotIssues = Object.values(tenant.slots).flatMap((slot) => [
    ...queueViolations(tenant, slot),
    ...seatViolations(tenant, slot),
  ])
  return [...negativeBalances, ...bookingIssues, ...slotIssues].map((violation) => `tenant ${tenant.tenantId}: ${violation}`)
}

/**
 * Toutes les violations de l'état (liste vide si cohérent).
 * @param {import('./core-state.mjs').CoreState} state
 * @returns {string[]}
 */
export function findCoreStateViolations(state) {
  return Object.values(state.tenants).flatMap(tenantViolations)
}
