/**
 * Tableau d'occupation d'un créneau, construit une fois par opération puis
 * tenu à jour à chaque place attribuée : la promotion (P12.R1) parcourt
 * la file plusieurs fois sans recalculer l'occupation depuis les
 * réservations à chaque essai.
 *
 * Non numéroté : seules comptent les places disponibles (capacity - booked).
 * Numéroté : la liste croissante des places libres.
 */
import { availableSeatCount } from '../catalog/slot-occupancy.mjs'
import { firstFittingBlock, freeSeatNumbers } from '../seating/seat-map.mjs'

/**
 * @typedef {object} OccupancyBoard
 * @property {boolean} numbered
 * @property {number} available places disponibles
 * @property {number[]} freeSeats places libres croissantes (créneau numéroté)
 */

/**
 * Tableau d'occupation actuel du créneau.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @returns {OccupancyBoard}
 */
export function createOccupancyBoard(tenant, slot) {
  return {
    numbered: slot.numbered,
    available: availableSeatCount(tenant, slot),
    freeSeats: slot.numbered ? freeSeatNumbers(tenant, slot) : [],
  }
}

/**
 * Bloc attribuable à `seats` places : bloc libre de plus petit premier
 * numéro (numéroté), [] (non numéroté, si seats <= available), ou null si
 * la demande ne tient pas.
 * @param {OccupancyBoard} board
 * @param {number} seats
 * @returns {number[] | null}
 */
export function blockFor(board, seats) {
  if (board.numbered) return firstFittingBlock(board.freeSeats, seats)
  return seats <= board.available ? [] : null
}

/**
 * Retire du tableau les places attribuées.
 * @param {OccupancyBoard} board
 * @param {number} seats
 * @param {number[]} block bloc attribué ([] si non numéroté)
 */
export function occupyBoard(board, seats, block) {
  board.available -= seats
  if (block.length > 0) board.freeSeats = board.freeSeats.filter((seat) => !block.includes(seat))
}
