/**
 * Enveloppe d'une requête du cœur (docs/api.md, « Enveloppe ») :
 * `op` et `args`, plus `at` (seule horloge), `tenant` (absent ->
 * 'default', P3.R2) et `actor` (P4.R2), hors args.
 */
import { DEFAULT_TENANT_ID } from '../domain/tenancy/tenant.mjs'
import { isUtcInstant } from '../time/utc-instant.mjs'
import { normalizeArguments } from './operation-context.mjs'

/**
 * @typedef {object} RequestEnvelope
 * @property {unknown} op
 * @property {Record<string, unknown>} args
 * @property {unknown} at
 * @property {unknown} tenantId identifiant de locataire ('default' si absent)
 * @property {unknown} actorId
 */

/**
 * Lit l'enveloppe d'une requête décodée.
 * @param {Record<string, unknown>} request
 * @returns {RequestEnvelope}
 */
export function readEnvelope(request) {
  return {
    op: request.op,
    args: normalizeArguments(request.args),
    at: request.at,
    tenantId: request.tenant === undefined ? DEFAULT_TENANT_ID : request.tenant,
    actorId: request.actor,
  }
}

/**
 * Indique si l'instant de l'enveloppe est utilisable comme horloge.
 * @param {RequestEnvelope} envelope
 */
export function hasValidClock(envelope) {
  return isUtcInstant(envelope.at)
}
