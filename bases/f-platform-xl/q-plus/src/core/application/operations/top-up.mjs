/**
 * top_up {member_id, amount_cents} (P8.R1, T70-14, N-04) — admin, staff.
 *
 * amount_cents hors des entiers de 1 à 100 000 000 -> INVALID_ARGUMENT
 * d'abord ; puis member_id non membre -> NOT_FOUND. Réponse : solde après.
 */
import { parseArguments } from '../../contract/argument-schema.mjs'
import { TOP_UP_ARGUMENTS } from '../../contract/operation-arguments.mjs'
import { requireMember } from '../../domain/tenancy/membership.mjs'
import { creditWallet } from '../../domain/wallet/wallet.mjs'
import { presentWallet } from '../presenters/wallet-presenter.mjs'

/**
 * Exécute top_up.
 * @param {import('../operation-context.mjs').OperationContext} context
 */
export function runTopUp({ tenant, args }) {
  const { amountCents } = parseArguments(args, TOP_UP_ARGUMENTS)
  const member = requireMember(tenant, args.member_id)
  creditWallet(member, amountCents)
  return presentWallet(member)
}
