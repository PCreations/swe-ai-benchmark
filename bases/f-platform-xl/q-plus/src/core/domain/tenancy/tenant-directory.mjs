/**
 * Annuaire des locataires de l'état du cœur (P3.R1, P3.R2).
 */
import { ERROR_CODES, refuseWhen } from '../../shared/errors.mjs'
import { createTenantRecord } from './tenant.mjs'

/**
 * Locataire de l'état, ou undefined.
 * @param {import('../../state/core-state.mjs').CoreState} state
 * @param {unknown} tenantId
 * @returns {import('./tenant.mjs').TenantRecord | undefined}
 */
export function findTenant(state, tenantId) {
  if (typeof tenantId !== 'string') return undefined
  return Object.hasOwn(state.tenants, tenantId) ? state.tenants[tenantId] : undefined
}

/**
 * Indique si un tenant_id est déjà pris (y compris 'default').
 * @param {import('../../state/core-state.mjs').CoreState} state
 * @param {string} tenantId
 */
export function isTenantIdTaken(state, tenantId) {
  return findTenant(state, tenantId) !== undefined
}

/**
 * Crée et enregistre un locataire ; ALREADY_EXISTS si l'identifiant est pris.
 * @param {import('../../state/core-state.mjs').CoreState} state
 * @param {string} tenantId
 * @param {string} ownerId
 */
export function registerTenant(state, tenantId, ownerId) {
  refuseWhen(isTenantIdTaken(state, tenantId), ERROR_CODES.ALREADY_EXISTS)
  const tenant = createTenantRecord(tenantId, ownerId)
  state.tenants[tenantId] = tenant
  return tenant
}
