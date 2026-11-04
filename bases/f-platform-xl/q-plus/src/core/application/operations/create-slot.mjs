/**
 * create_slot {slot_id, capacity, starts_at} (P1.R1, T70-01, N-04) —
 * admin, staff.
 *
 * Contrôles : (1) slot_id absent ou vide, capacity non entière ou hors de
 * 1..10000, starts_at hors de la forme 'AAAA-MM-JJTHH:MM:SSZ' ->
 * INVALID_ARGUMENT ; (2) slot_id déjà pris -> ALREADY_EXISTS.
 * Le créneau créé n'est pas numéroté (Q12) et a le prix 0.
 */
import { ERROR_CODES, refuseWhen } from '../../shared/errors.mjs'
import { parseArguments } from '../../contract/argument-schema.mjs'
import { CREATE_SLOT_ARGUMENTS } from '../../contract/operation-arguments.mjs'
import { addSlot, isSlotIdTaken } from '../../domain/catalog/slot-directory.mjs'
import { presentSlotCreated } from '../presenters/catalog-presenter.mjs'

/**
 * Exécute create_slot.
 * @param {import('../operation-context.mjs').OperationContext} context
 */
export function runCreateSlot({ tenant, args }) {
  const { slotId, capacity, startsAt } = parseArguments(args, CREATE_SLOT_ARGUMENTS)
  refuseWhen(isSlotIdTaken(tenant, slotId), ERROR_CODES.ALREADY_EXISTS)
  return presentSlotCreated(addSlot(tenant, { slotId, capacity, startsAt }))
}
