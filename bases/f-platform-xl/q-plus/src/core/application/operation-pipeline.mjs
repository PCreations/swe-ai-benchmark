/**
 * Pipeline d'une requête du cœur.
 *
 * (1) opération inconnue -> INVALID_ARGUMENT, sans effet ni mémorisation
 * (P1.R8) ; (2) instant `at` invalide -> INVALID_ARGUMENT ; (3) tenant
 * inconnu -> NOT_FOUND ; (4) acteur absent, non membre ou rôle non
 * autorisé -> FORBIDDEN (P4.R2) ; (5) contrôles propres à l'opération.
 */
import { ERROR_CODES, isOperationRefusal, refuseWhen } from '../shared/errors.mjs'
import { errorResponse } from '../shared/results.mjs'
import { requireAuthorizedActor, requireEnvelopeTenant } from './access-control.mjs'
import { createOperationContext } from './operation-context.mjs'
import { findOperation } from './operation-catalog.mjs'
import { hasValidClock, readEnvelope } from './request-envelope.mjs'

/**
 * @typedef {Record<string, unknown>} CoreRequest requête décodée
 */

/**
 * @typedef {object} PipelineResult
 * @property {object} response
 * @property {boolean} wrote l'opération a pu modifier l'état
 */

/**
 * Exécute une opération d'un locataire (contrôles d'enveloppe compris).
 * @param {import('../state/core-state.mjs').CoreState} state
 * @param {import('./request-envelope.mjs').RequestEnvelope} envelope
 * @param {import('./operation-catalog.mjs').OperationDescriptor} operation
 */
function runTenantOperation(state, envelope, operation) {
  const tenant = requireEnvelopeTenant(state, envelope.tenantId)
  const actor = requireAuthorizedActor(tenant, /** @type {string} */ (envelope.op), envelope.actorId)
  const at = /** @type {string} */ (envelope.at)
  const context = createOperationContext({ state, tenant, actor, args: envelope.args, at })
  return operation.run(context)
}

/**
 * Exécute une opération connue.
 * @param {import('../state/core-state.mjs').CoreState} state
 * @param {import('./request-envelope.mjs').RequestEnvelope} envelope
 * @param {import('./operation-catalog.mjs').OperationDescriptor} operation
 */
function dispatchOperation(state, envelope, operation) {
  refuseWhen(!hasValidClock(envelope), ERROR_CODES.INVALID_ARGUMENT)
  if (operation.scope === 'global') return operation.run({ state, args: envelope.args })
  return runTenantOperation(state, envelope, operation)
}

/**
 * Réponse d'une opération connue, refus convertis en réponses d'erreur.
 * @param {import('../state/core-state.mjs').CoreState} state
 * @param {import('./request-envelope.mjs').RequestEnvelope} envelope
 * @param {import('./operation-catalog.mjs').OperationDescriptor} operation
 */
function answerKnownOperation(state, envelope, operation) {
  try {
    return dispatchOperation(state, envelope, operation)
  } catch (error) {
    if (isOperationRefusal(error)) return errorResponse(error.code)
    throw error
  }
}

/**
 * Traite une requête et indique si l'état a pu changer.
 * @param {import('../state/core-state.mjs').CoreState} state
 * @param {CoreRequest} request
 * @returns {PipelineResult}
 */
export function executeCoreRequest(state, request) {
  const operation = findOperation(request.op)
  if (!operation) return { response: errorResponse(ERROR_CODES.INVALID_ARGUMENT), wrote: false }
  const response = answerKnownOperation(state, readEnvelope(request), operation)
  return { response, wrote: operation.writes }
}
