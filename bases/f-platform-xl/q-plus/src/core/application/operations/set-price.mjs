/**
 * set_price {slot_id, price_cents} (P7.R1, T70-12, N-04) — admin.
 *
 * slot_id inconnu -> NOT_FOUND d'abord ; puis price_cents hors des entiers
 * de 0 à 100 000 000 -> INVALID_ARGUMENT. Prix PAR PLACE ; les montants
 * déjà fixés ne changent pas.
 */
import { parseArguments } from '../../contract/argument-schema.mjs'
import { SET_PRICE_ARGUMENTS } from '../../contract/operation-arguments.mjs'
import { requireSlot } from '../../domain/catalog/slot-directory.mjs'
import { changeSlotPrice } from '../../domain/catalog/slot.mjs'
import { presentSlotPrice } from '../presenters/catalog-presenter.mjs'

/**
 * Exécute set_price.
 * @param {import('../operation-context.mjs').OperationContext} context
 */
export function runSetPrice({ tenant, args }) {
  const slot = requireSlot(tenant, args.slot_id)
  const { priceCents } = parseArguments(args, SET_PRICE_ARGUMENTS)
  changeSlotPrice(slot, priceCents)
  return presentSlotPrice(slot)
}
