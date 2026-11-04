/**
 * set_tier {member_id, tier} (P7.R2, T70-13) — admin.
 *
 * member_id non membre -> NOT_FOUND d'abord ; puis tier hors de 'none',
 * 'silver', 'gold' -> INVALID_ARGUMENT.
 */
import { parseArguments } from '../../contract/argument-schema.mjs'
import { SET_TIER_ARGUMENTS } from '../../contract/operation-arguments.mjs'
import { changeMemberTier } from '../../domain/tenancy/member.mjs'
import { requireMember } from '../../domain/tenancy/membership.mjs'
import { presentMemberTier } from '../presenters/tenancy-presenter.mjs'

/**
 * Exécute set_tier.
 * @param {import('../operation-context.mjs').OperationContext} context
 */
export function runSetTier({ tenant, args }) {
  const member = requireMember(tenant, args.member_id)
  const { tier } = parseArguments(args, SET_TIER_ARGUMENTS)
  changeMemberTier(member, tier)
  return presentMemberTier(member)
}
