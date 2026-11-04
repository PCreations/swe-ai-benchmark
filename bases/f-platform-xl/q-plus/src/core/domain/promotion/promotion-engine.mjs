/**
 * Promotion premier-qui-tient (P12.R1, correctif BUG-P12).
 *
 * Après toute libération de places : on parcourt la file depuis la tête et
 * on promeut la PREMIÈRE réservation qui tient (parmi TOUTES les places
 * libres du créneau, quelle que soit l'opération qui les a libérées) ; on
 * recommence depuis la tête tant qu'une réservation tient. Les
 * réservations sautées gardent leur rang.
 * Une libération à at >= starts_at ne promeut personne.
 */
import { hasSlotStarted } from '../catalog/slot.mjs'
import { confirmBooking } from '../confirmation/confirmation.mjs'
import { dequeueBooking } from '../queue/waitlist.mjs'
import { fitOnBoard } from '../admission/fit.mjs'
import { createOccupancyBoard, occupyBoard } from '../admission/occupancy-board.mjs'

/**
 * Première réservation de la file qui tient sur le tableau, avec son bloc,
 * ou null.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @param {import('../admission/occupancy-board.mjs').OccupancyBoard} board
 */
export function firstFittingWaiter(tenant, slot, board) {
  for (const bookingId of slot.waiting) {
    const booking = tenant.bookings[bookingId]
    const fit = fitOnBoard(board, booking.seats)
    if (fit.fits) return { booking, block: fit.block }
  }
  return null
}

/**
 * Promeut tant qu'une réservation tient ; rend les promus dans l'ordre.
 * @param {import('../confirmation/confirmation.mjs').DomainScope} scope
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @returns {string[]}
 */
export function promoteWaiters(scope, slot) {
  const board = createOccupancyBoard(scope.tenant, slot)
  const promoted = []
  let next = firstFittingWaiter(scope.tenant, slot, board)
  while (next) {
    occupyBoard(board, next.booking.seats, next.block ?? [])
    dequeueBooking(slot, next.booking.bookingId)
    confirmBooking(scope, slot, next.booking, next.block)
    promoted.push(next.booking.bookingId)
    next = firstFittingWaiter(scope.tenant, slot, board)
  }
  return promoted
}

/**
 * Promotion déclenchée par une libération de places à l'instant `atSeconds` :
 * aucune si le créneau a commencé.
 * @param {import('../confirmation/confirmation.mjs').DomainScope} scope
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @param {number} atSeconds
 * @returns {string[]}
 */
export function promoteAfterRelease(scope, slot, atSeconds) {
  if (hasSlotStarted(slot, atSeconds)) return []
  return promoteWaiters(scope, slot)
}
