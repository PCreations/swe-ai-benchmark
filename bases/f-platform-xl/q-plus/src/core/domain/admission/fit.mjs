/**
 * « Tenir » sur un créneau (P11.R3, P12.R1).
 *
 * Non numéroté : seats <= available. Numéroté : il existe un bloc de seats
 * places consécutives libres parmi TOUTES les places libres ; le bloc
 * retenu est celui de plus petit premier numéro.
 */
import { blockFor, createOccupancyBoard } from './occupancy-board.mjs'

/**
 * @typedef {object} FitResult
 * @property {boolean} fits
 * @property {number[] | null} block bloc attribué (créneau numéroté) ou null
 */

/**
 * Résultat d'essai sur un tableau d'occupation.
 * @param {import('./occupancy-board.mjs').OccupancyBoard} board
 * @param {number} seats
 * @returns {FitResult}
 */
export function fitOnBoard(board, seats) {
  const block = blockFor(board, seats)
  if (block === null) return { fits: false, block: null }
  return { fits: true, block: board.numbered ? block : null }
}

/**
 * Indique si `seats` places tiennent sur le créneau, et le bloc retenu.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @param {number} seats
 * @returns {FitResult}
 */
export function evaluateFit(tenant, slot, seats) {
  return fitOnBoard(createOccupancyBoard(tenant, slot), seats)
}
