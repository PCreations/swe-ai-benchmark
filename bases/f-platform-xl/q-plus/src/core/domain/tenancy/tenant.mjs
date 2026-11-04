/**
 * Locataire (P3.R1) : un site isolé avec ses membres, créneaux, séries,
 * réservations, fuseau et mémoire d'idempotence.
 */
import { DEFAULT_TIMEZONE } from '../../time/zone-rules.mjs'
import { createMemberRecord } from './member.mjs'
import { ROLE_ADMIN } from './roles.mjs'

/** Locataire implicite, sans propriétaire ni membre (P3.R2, P4.R1). */
export const DEFAULT_TENANT_ID = 'default'

/**
 * @typedef {object} TenantRecord
 * @property {string} tenantId
 * @property {string | null} ownerId
 * @property {string} timezone
 * @property {Record<string, import('./member.mjs').MemberRecord>} members
 * @property {Record<string, import('../catalog/slot.mjs').SlotRecord>} slots
 * @property {Record<string, import('../catalog/series.mjs').SeriesRecord>} series
 * @property {Record<string, import('../booking/booking.mjs').BookingRecord>} bookings
 * @property {number} bookingCount nombre de réservations créées (ordre de création)
 * @property {Record<string, object>} replies réponses mémorisées par request_id
 */

/**
 * Locataire vide, sans membre.
 * @param {string} tenantId
 * @param {string | null} ownerId
 * @returns {TenantRecord}
 */
function createBareTenant(tenantId, ownerId) {
  return {
    tenantId,
    ownerId,
    timezone: DEFAULT_TIMEZONE,
    members: {},
    slots: {},
    series: {},
    bookings: {},
    bookingCount: 0,
    replies: {},
  }
}

/**
 * Nouveau locataire dont le propriétaire est admin.
 * @param {string} tenantId
 * @param {string} ownerId
 * @returns {TenantRecord}
 */
export function createTenantRecord(tenantId, ownerId) {
  const tenant = createBareTenant(tenantId, ownerId)
  tenant.members[ownerId] = createMemberRecord(ownerId, ROLE_ADMIN)
  return tenant
}

/**
 * Le locataire 'default' : fuseau UTC, ni propriétaire ni membre.
 * @returns {TenantRecord}
 */
export function createDefaultTenantRecord() {
  return createBareTenant(DEFAULT_TENANT_ID, null)
}

/**
 * Indique si un member_id est le propriétaire du locataire.
 * @param {TenantRecord} tenant
 * @param {string} memberId
 */
export function isTenantOwner(tenant, memberId) {
  return tenant.ownerId !== null && tenant.ownerId === memberId
}

/**
 * Change le fuseau du site (P9.R1). Aucun instant stocké ne bouge.
 * @param {TenantRecord} tenant
 * @param {string} timezone fuseau admis
 */
export function changeTenantTimezone(tenant, timezone) {
  tenant.timezone = timezone
}
