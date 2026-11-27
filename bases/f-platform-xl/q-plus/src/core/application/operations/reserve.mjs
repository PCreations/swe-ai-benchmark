/**
 * reserve {request_id, member_id, slot_id, seats?} (P1.R2, P1.R4, P4.R3,
 * P4.R4, P11.R3, T70-03) — admin, staff pour tout membre ; member pour
 * lui-même seulement (FORBIDDEN, contrôle avant l'idempotence).
 *
 * La réponse de succès est la vue de la réservation à l'instant de la
 * réponse. La première réponse d'un request_id est mémorisée (erreurs
 * comprises, sauf FORBIDDEN) et rejouée à l'identique, sans effet.
 */
import { isOperationRefusal } from '../../shared/errors.mjs'
import { errorResponse } from '../../shared/results.mjs'
import { parseArguments } from '../../contract/argument-schema.mjs'
import { RESERVE_KEY_ARGUMENTS } from '../../contract/operation-arguments.mjs'
import { admitBooking } from '../../domain/admission/admission.mjs'
import { openBooking } from '../../domain/booking/booking-directory.mjs'
import { domainScope } from '../operation-context.mjs'
import { requireSelfOrManager } from '../access-control.mjs'
import { recallReply, rememberReply } from '../reply-memory.mjs'
import { presentBooking } from '../presenters/booking-presenter.mjs'
import { checkReservation } from './reserve-checks.mjs'

/**
 * Crée et admet la réservation ; rend sa vue.
 * @param {import('../operation-context.mjs').OperationContext} context
 * @param {string} requestId
 */
function createReservation(context, requestId) {
  const { slot, member, seats } = checkReservation(context)
  const booking = openBooking(context.tenant, slot, { bookingId: requestId, memberId: member.memberId, seats })
  admitBooking(domainScope(context), slot, booking)
  return presentBooking(booking, slot)
}

/**
 * Réponse de la demande : succès, ou refus converti en réponse d'erreur
 * (pour être mémorisé comme toute première réponse).
 * @param {import('../operation-context.mjs').OperationContext} context
 * @param {string} requestId
 */
function answerReservation(context, requestId) {
  try {
    return createReservation(context, requestId)
  } catch (error) {
    if (isOperationRefusal(error)) return errorResponse(error.code)
    throw error
  }
}

/**
 * Exécute reserve.
 * @param {import('../operation-context.mjs').OperationContext} context
 */
export function runReserve(context) {
  requireSelfOrManager(context, context.args.member_id)
  const { requestId } = parseArguments(context.args, RESERVE_KEY_ARGUMENTS)
  const remembered = recallReply(context.tenant, requestId)
  if (remembered) return remembered
  const response = answerReservation(context, requestId)
  rememberReply(context.tenant, requestId, response)
  return response
}
