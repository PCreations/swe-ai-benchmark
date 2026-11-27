/**
 * Créneau réservable (P1.R1) : capacité, début, prix par place (P7.R1),
 * file d'attente (P2.R3) et numérotation des places (P11).
 */
import { instantToSeconds } from '../../time/utc-instant.mjs'

/** Prix par place d'un créneau dont aucun prix n'est fixé (P7.R1). */
export const DEFAULT_PRICE_CENTS = 0

/**
 * @typedef {object} SlotRecord
 * @property {string} slotId
 * @property {number} capacity
 * @property {string} startsAt instant UTC du début
 * @property {number} priceCents prix par place
 * @property {boolean} numbered places numérotées (après number_seats)
 * @property {string[]} waiting file d'attente, tête en premier
 * @property {string[]} bookingIds réservations du créneau, ordre de création
 * @property {string | null} seriesId série d'origine (occurrence) ou null
 */

/**
 * Nouveau créneau non numéroté, au prix 0.
 * @param {{ slotId: string, capacity: number, startsAt: string, seriesId?: string | null }} fields
 * @returns {SlotRecord}
 */
export function createSlotRecord({ slotId, capacity, startsAt, seriesId = null }) {
  return {
    slotId,
    capacity,
    startsAt,
    priceCents: DEFAULT_PRICE_CENTS,
    numbered: false,
    waiting: [],
    bookingIds: [],
    seriesId,
  }
}

/**
 * Instant de début du créneau, en secondes UTC.
 * @param {SlotRecord} slot
 */
export function slotStartSeconds(slot) {
  return instantToSeconds(slot.startsAt)
}

/**
 * Indique si le créneau a commencé à l'instant `atSeconds` (at >= starts_at).
 * @param {SlotRecord} slot
 * @param {number} atSeconds
 */
export function hasSlotStarted(slot, atSeconds) {
  return atSeconds >= slotStartSeconds(slot)
}

/**
 * Fixe le prix par place (P7.R1) ; les montants déjà fixés ne changent pas.
 * @param {SlotRecord} slot
 * @param {number} priceCents
 */
export function changeSlotPrice(slot, priceCents) {
  slot.priceCents = priceCents
}

/**
 * Rattache une réservation au créneau (ordre de création).
 * @param {SlotRecord} slot
 * @param {string} bookingId
 */
export function attachBookingToSlot(slot, bookingId) {
  slot.bookingIds.push(bookingId)
}

/**
 * Marque le créneau comme numéroté (migration P11.R1).
 * @param {SlotRecord} slot
 */
export function markSlotNumbered(slot) {
  slot.numbered = true
}
