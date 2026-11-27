/**
 * Créneaux d'un locataire (P1.R1, P3.R3 : propres à chaque locataire).
 */
import { ERROR_CODES, refuseWhen } from '../../shared/errors.mjs'
import { createSlotRecord } from './slot.mjs'

/**
 * Créneau existant du locataire, ou undefined.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {unknown} slotId
 * @returns {import('./slot.mjs').SlotRecord | undefined}
 */
export function findSlot(tenant, slotId) {
  if (typeof slotId !== 'string') return undefined
  return Object.hasOwn(tenant.slots, slotId) ? tenant.slots[slotId] : undefined
}

/**
 * Créneau existant ; NOT_FOUND sinon.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {unknown} slotId
 * @returns {import('./slot.mjs').SlotRecord}
 */
export function requireSlot(tenant, slotId) {
  const slot = findSlot(tenant, slotId)
  refuseWhen(slot === undefined, ERROR_CODES.NOT_FOUND)
  return /** @type {import('./slot.mjs').SlotRecord} */ (slot)
}

/**
 * Indique si un slot_id est pris dans le locataire.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {string} slotId
 */
export function isSlotIdTaken(tenant, slotId) {
  return findSlot(tenant, slotId) !== undefined
}

/**
 * Enregistre un nouveau créneau (l'appelant a vérifié l'unicité).
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {{ slotId: string, capacity: number, startsAt: string, seriesId?: string | null }} fields
 */
export function addSlot(tenant, fields) {
  const slot = createSlotRecord(fields)
  tenant.slots[slot.slotId] = slot
  return slot
}

/**
 * Retire un créneau : il n'existe plus (P5.R2). Ses réservations restent
 * lisibles par leur booking_id.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {string} slotId
 */
export function withdrawSlot(tenant, slotId) {
  delete tenant.slots[slotId]
}
