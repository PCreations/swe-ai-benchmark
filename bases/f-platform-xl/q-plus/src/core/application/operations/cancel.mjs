/**
 * cancel {booking_id, seats?} (P1.R6, P4.R3, P8.R3, P9.R3, P9.R4, P11.R5,
 * P12.R1, T70-15) — admin, staff ; member pour ses propres réservations.
 *
 * Contrôles : NOT_FOUND, puis FORBIDDEN, puis ALREADY_CANCELLED, puis
 * validité de seats -> INVALID_ARGUMENT. Le taux est celui du palier à
 * l'instant de l'annulation, quel que soit l'acteur.
 */
import { ERROR_CODES, refuseWhen } from '../../shared/errors.mjs'
import { requireBooking } from '../../domain/booking/booking-directory.mjs'
import { isCancelledBooking } from '../../domain/booking/booking-status.mjs'
import { findSlot } from '../../domain/catalog/slot-directory.mjs'
import { refundRateForSlot } from '../../domain/catalog/slot-schedule.mjs'
import { cancelSomeSeats, cancelWholeBooking } from '../../domain/cancellation/cancellation-service.mjs'
import { domainScope } from '../operation-context.mjs'
import { requireSelfOrManager } from '../access-control.mjs'
import { presentPartialCancellation, presentTotalCancellation } from '../presenters/cancellation-presenter.mjs'
import { readCancelRequest } from './cancel-request.mjs'

/** @typedef {import('../../domain/catalog/slot.mjs').SlotRecord} SlotRecord */

/**
 * Exécute cancel.
 * @param {import('../operation-context.mjs').OperationContext} context
 */
export function runCancel(context) {
  const booking = requireBooking(context.tenant, context.args.booking_id)
  requireSelfOrManager(context, booking.memberId)
  refuseWhen(isCancelledBooking(booking), ERROR_CODES.ALREADY_CANCELLED)
  const request = readCancelRequest(booking, context.args.seats)
  const slot = /** @type {SlotRecord} */ (findSlot(context.tenant, booking.slotId))
  const rateBp = refundRateForSlot(context.tenant, slot, context.atSeconds)
  const scope = domainScope(context)
  if (request.kind === 'total') {
    return presentTotalCancellation(booking, cancelWholeBooking(scope, slot, booking, rateBp), rateBp)
  }
  const outcome = cancelSomeSeats(scope, slot, booking, request.count, rateBp)
  return presentPartialCancellation(booking, slot, outcome, rateBp)
}
