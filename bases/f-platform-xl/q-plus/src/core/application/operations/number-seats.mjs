/**
 * number_seats {slot_id} (P11.R1, P11.R2, Q10, Q11) — admin.
 *
 * Contrôles : slot_id inconnu -> NOT_FOUND ; déjà numéroté ->
 * ALREADY_EXISTS ; at >= starts_at -> SLOT_CLOSED ; surréservé
 * (booked > capacity) -> INVALID_ARGUMENT. Ne libère aucune place et ne
 * promeut personne.
 */
import { ERROR_CODES, refuseWhen } from '../../shared/errors.mjs'
import { requireSlot } from '../../domain/catalog/slot-directory.mjs'
import { bookedSeatCount } from '../../domain/catalog/slot-occupancy.mjs'
import { hasSlotStarted } from '../../domain/catalog/slot.mjs'
import { migrateSlotToNumberedSeats } from '../../domain/seating/seat-migration.mjs'
import { presentSeatAssignment } from '../presenters/seating-presenter.mjs'

/**
 * Créneau migrable vers des places numérotées.
 * @param {import('../operation-context.mjs').OperationContext} context
 */
function requireMigratableSlot({ tenant, args, atSeconds }) {
  const slot = requireSlot(tenant, args.slot_id)
  refuseWhen(slot.numbered, ERROR_CODES.ALREADY_EXISTS)
  refuseWhen(hasSlotStarted(slot, atSeconds), ERROR_CODES.SLOT_CLOSED)
  refuseWhen(bookedSeatCount(tenant, slot) > slot.capacity, ERROR_CODES.INVALID_ARGUMENT)
  return slot
}

/**
 * Exécute number_seats.
 * @param {import('../operation-context.mjs').OperationContext} context
 */
export function runNumberSeats(context) {
  const slot = requireMigratableSlot(context)
  const assignment = migrateSlotToNumberedSeats(context.tenant, slot)
  return presentSeatAssignment(slot, assignment)
}
