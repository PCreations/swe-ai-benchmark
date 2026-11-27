/**
 * get_booking {booking_id} (P1.R7, P4.R3) — admin, staff, member pour ses
 * propres réservations.
 *
 * booking inconnu -> NOT_FOUND d'abord ; réservation d'un autre (member)
 * -> FORBIDDEN.
 */
import { requireBooking } from '../../domain/booking/booking-directory.mjs'
import { findSlot } from '../../domain/catalog/slot-directory.mjs'
import { requireSelfOrManager } from '../access-control.mjs'
import { presentBooking } from '../presenters/booking-presenter.mjs'

/**
 * Exécute get_booking.
 * @param {import('../operation-context.mjs').OperationContext} context
 */
export function runGetBooking(context) {
  const booking = requireBooking(context.tenant, context.args.booking_id)
  requireSelfOrManager(context, booking.memberId)
  return presentBooking(booking, findSlot(context.tenant, booking.slotId))
}
