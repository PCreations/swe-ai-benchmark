/**
 * État du cœur F-PLATFORM : locataires et compteur global des
 * confirmations (rang de confirmation, P1.R3, tous locataires confondus).
 *
 * L'état est un arbre JSON pur : sa copie profonde est son instantané.
 */
import { DEFAULT_TENANT_ID, createDefaultTenantRecord } from '../domain/tenancy/tenant.mjs'

/** Identifiant du format de l'instantané. */
export const CORE_STATE_SCHEMA = 'f-platform-core/1'

/**
 * @typedef {object} CoreState
 * @property {string} schema
 * @property {number} confirmationCount confirmations déjà prononcées
 * @property {Record<string, import('../domain/tenancy/tenant.mjs').TenantRecord>} tenants
 */

/**
 * État vide : seul le locataire implicite 'default' existe.
 * @returns {CoreState}
 */
export function createEmptyCoreState() {
  return {
    schema: CORE_STATE_SCHEMA,
    confirmationCount: 0,
    tenants: { [DEFAULT_TENANT_ID]: createDefaultTenantRecord() },
  }
}

/**
 * Rang de confirmation suivant (1, 2, ...).
 * @param {CoreState} state
 */
export function takeConfirmationRank(state) {
  state.confirmationCount += 1
  return state.confirmationCount
}
