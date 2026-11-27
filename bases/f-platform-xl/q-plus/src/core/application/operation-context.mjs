/**
 * Contexte d'exécution d'une opération : état, locataire, acteur,
 * arguments et horloge (le champ `at` de la requête est la seule horloge).
 */
import { isPlainObject } from '../shared/guards.mjs'
import { takeConfirmationRank } from '../state/core-state.mjs'
import { instantToSeconds } from '../time/utc-instant.mjs'

/**
 * @typedef {object} OperationContext
 * @property {import('../state/core-state.mjs').CoreState} state
 * @property {import('../domain/tenancy/tenant.mjs').TenantRecord} tenant
 * @property {import('../domain/tenancy/member.mjs').MemberRecord | null} actor
 * @property {Record<string, unknown>} args
 * @property {string} at
 * @property {number} atSeconds
 * @property {import('../domain/confirmation/confirmation.mjs').ConfirmationClock} clock
 */

/**
 * Arguments de la requête (objet vide s'ils sont absents ou mal formés).
 * @param {unknown} args
 * @returns {Record<string, unknown>}
 */
export function normalizeArguments(args) {
  return isPlainObject(args) ? args : {}
}

/**
 * Horloge de confirmation de l'opération.
 * @param {import('../state/core-state.mjs').CoreState} state
 * @param {string} at
 */
function confirmationClockOf(state, at) {
  return { at, nextRank: () => takeConfirmationRank(state) }
}

/**
 * @typedef {object} OperationParts
 * @property {import('../state/core-state.mjs').CoreState} state
 * @property {import('../domain/tenancy/tenant.mjs').TenantRecord} tenant
 * @property {import('../domain/tenancy/member.mjs').MemberRecord | null} actor
 * @property {unknown} args
 * @property {string} at
 */

/**
 * Contexte d'une opération.
 * @param {OperationParts} parts
 * @returns {OperationContext}
 */
export function createOperationContext({ state, tenant, actor, args, at }) {
  return {
    state,
    tenant,
    actor,
    args: normalizeArguments(args),
    at,
    atSeconds: instantToSeconds(at),
    clock: confirmationClockOf(state, at),
  }
}

/**
 * Portée « domaine » d'une opération : locataire, horloge et instant.
 * @param {OperationContext} context
 */
export function domainScope(context) {
  return { tenant: context.tenant, clock: context.clock, atSeconds: context.atSeconds }
}
