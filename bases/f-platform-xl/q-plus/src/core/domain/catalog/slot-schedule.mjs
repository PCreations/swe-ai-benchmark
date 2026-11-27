/**
 * Calendrier local d'un créneau, dans le fuseau COURANT du site (P9.R2,
 * P9.R3) : heure locale du début et bornes des paliers d'annulation.
 */
import { slotStartSeconds } from './slot.mjs'
import { cancellationDeadlines, refundRateAt } from '../cancellation/refund-tier.mjs'
import { formatLocalInstant } from '../../time/zone-conversion.mjs'
import { secondsToInstant } from '../../time/utc-instant.mjs'

/**
 * local_starts_at : 'AAAA-MM-JJTHH:MM:SS+HH:MM'.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('./slot.mjs').SlotRecord} slot
 */
export function localStartOfSlot(tenant, slot) {
  return formatLocalInstant(tenant.timezone, slotStartSeconds(slot))
}

/**
 * Bornes D48 et D24 du créneau, en instants UTC.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('./slot.mjs').SlotRecord} slot
 * @returns {{ d48: string, d24: string }}
 */
export function cancellationDeadlinesOfSlot(tenant, slot) {
  const { d48, d24 } = cancellationDeadlines(tenant.timezone, slotStartSeconds(slot))
  return { d48: secondsToInstant(d48), d24: secondsToInstant(d24) }
}

/**
 * Taux du palier d'une annulation du créneau à l'instant `atSeconds`.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('./slot.mjs').SlotRecord} slot
 * @param {number} atSeconds
 */
export function refundRateForSlot(tenant, slot, atSeconds) {
  return refundRateAt(tenant.timezone, slotStartSeconds(slot), atSeconds)
}
