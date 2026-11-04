/**
 * get_slot {slot_id} (P1.R7, P2.R3, P9.R2, P11.R5) — tous les rôles.
 * slot_id inconnu -> NOT_FOUND.
 */
import { requireSlot } from '../../domain/catalog/slot-directory.mjs'
import { presentSlot } from '../presenters/catalog-presenter.mjs'

/**
 * Exécute get_slot.
 * @param {import('../operation-context.mjs').OperationContext} context
 */
export function runGetSlot({ tenant, args }) {
  return presentSlot(tenant, requireSlot(tenant, args.slot_id))
}
