/**
 * Mémoire d'idempotence de reserve (P1.R4, P3.R3, P4.R4, P10.R3).
 *
 * Clé (tenant, request_id). La première réponse produite est mémorisée,
 * erreurs comprises, sauf FORBIDDEN qui ne l'est jamais.
 */
import { ERROR_CODES } from '../shared/errors.mjs'
import { hasErrorCode } from '../shared/results.mjs'

/**
 * Réponse mémorisée pour ce request_id, ou undefined.
 * @param {import('../domain/tenancy/tenant.mjs').TenantRecord} tenant
 * @param {string} requestId
 */
export function recallReply(tenant, requestId) {
  return Object.hasOwn(tenant.replies, requestId) ? structuredClone(tenant.replies[requestId]) : undefined
}

/**
 * Indique si une réponse se mémorise.
 * @param {{ ok: boolean, error?: string }} response
 */
export function isMemorableReply(response) {
  return !hasErrorCode(response, ERROR_CODES.FORBIDDEN)
}

/**
 * Mémorise la première réponse d'un request_id (si elle se mémorise).
 * @param {import('../domain/tenancy/tenant.mjs').TenantRecord} tenant
 * @param {string} requestId
 * @param {object} response
 */
export function rememberReply(tenant, requestId, response) {
  if (isMemorableReply(/** @type {{ ok: boolean }} */ (response))) tenant.replies[requestId] = structuredClone(response)
}
