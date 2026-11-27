/**
 * get_wallet {member_id} (P8.R1, T70-14) — admin, staff, member pour soi.
 *
 * Un member qui lit le portefeuille d'un autre -> FORBIDDEN ; puis
 * member_id non membre -> NOT_FOUND.
 */
import { requireMember } from '../../domain/tenancy/membership.mjs'
import { requireSelfOrManager } from '../access-control.mjs'
import { presentWallet } from '../presenters/wallet-presenter.mjs'

/**
 * Exécute get_wallet.
 * @param {import('../operation-context.mjs').OperationContext} context
 */
export function runGetWallet(context) {
  requireSelfOrManager(context, context.args.member_id)
  return presentWallet(requireMember(context.tenant, context.args.member_id))
}
