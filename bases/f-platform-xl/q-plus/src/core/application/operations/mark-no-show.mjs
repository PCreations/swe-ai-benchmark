/**
 * mark_no_show {booking_id} (P10.R1, P10.R2, Q07, Q09) — admin, staff.
 *
 * Contrôles : booking_id inconnu -> NOT_FOUND ; statut != confirmed ->
 * INVALID_ARGUMENT ; at < starts_at -> INVALID_ARGUMENT ; absence déjà
 * enregistrée -> ALREADY_EXISTS. La réservation reste confirmed et payée.
 */
import { ERROR_CODES, refuseWhen } from '../../shared/errors.mjs'
import { requireBooking } from '../../domain/booking/booking-directory.mjs'
import { isConfirmedBooking } from '../../domain/booking/booking-status.mjs'
import { markBookingNoShow } from '../../domain/booking/booking.mjs'
import { findSlot } from '../../domain/catalog/slot-directory.mjs'
import { hasSlotStarted, slotStartSeconds } from '../../domain/catalog/slot.mjs'
import { recordAbsence } from '../../domain/attendance/absence-window.mjs'
import { applySuspension } from '../../domain/attendance/suspension.mjs'
import { presentNoShow } from '../presenters/attendance-presenter.mjs'

/**
 * Réservation confirmed d'un créneau commencé, sans absence enregistrée.
 * @param {import('../operation-context.mjs').OperationContext} context
 */
function requireMarkableBooking({ tenant, args, atSeconds }) {
  const booking = requireBooking(tenant, args.booking_id)
  refuseWhen(!isConfirmedBooking(booking), ERROR_CODES.INVALID_ARGUMENT)
  const slot = /** @type {import('../../domain/catalog/slot.mjs').SlotRecord} */ (findSlot(tenant, booking.slotId))
  refuseWhen(!hasSlotStarted(slot, atSeconds), ERROR_CODES.INVALID_ARGUMENT)
  refuseWhen(booking.noShow, ERROR_CODES.ALREADY_EXISTS)
  return { booking, slot }
}

/**
 * Exécute mark_no_show.
 * @param {import('../operation-context.mjs').OperationContext} context
 */
export function runMarkNoShow(context) {
  const { booking, slot } = requireMarkableBooking(context)
  const member = context.tenant.members[booking.memberId]
  markBookingNoShow(booking)
  const absences = recordAbsence(member, slotStartSeconds(slot))
  const suspendedUntil = applySuspension(member, absences, context.atSeconds)
  return presentNoShow(booking, absences, suspendedUntil)
}
