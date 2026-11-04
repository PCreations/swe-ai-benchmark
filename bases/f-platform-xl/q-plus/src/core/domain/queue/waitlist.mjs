/**
 * File d'attente d'un créneau (P2.R3, P11.R3, P12.R1) : liste ordonnée
 * des booking_id en attente, tête en premier.
 */

/**
 * Ajoute une réservation en QUEUE de file.
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @param {string} bookingId
 */
export function enqueueBooking(slot, bookingId) {
  slot.waiting.push(bookingId)
}

/**
 * Retire une réservation de la file ; les suivantes remontent.
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @param {string} bookingId
 */
export function dequeueBooking(slot, bookingId) {
  const index = slot.waiting.indexOf(bookingId)
  if (index >= 0) slot.waiting.splice(index, 1)
}

/**
 * Rang 1-base d'une réservation dans la file (0 si absente).
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @param {string} bookingId
 */
export function queuePosition(slot, bookingId) {
  return slot.waiting.indexOf(bookingId) + 1
}

/**
 * Copie de la file, tête en premier.
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @returns {string[]}
 */
export function queuedBookingIds(slot) {
  return [...slot.waiting]
}

/**
 * Vide la file (annulation d'office de toutes les attentes).
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 */
export function clearQueue(slot) {
  slot.waiting = []
}
