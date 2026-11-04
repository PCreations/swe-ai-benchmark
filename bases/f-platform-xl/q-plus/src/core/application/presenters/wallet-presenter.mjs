/**
 * Réponse de portefeuille (P8.R1) : { ok, member_id, balance_cents }.
 */
import { successResponse } from '../../shared/results.mjs'

/**
 * top_up et get_wallet.
 * @param {import('../../domain/tenancy/member.mjs').MemberRecord} member
 */
export function presentWallet(member) {
  return successResponse({ member_id: member.memberId, balance_cents: member.balanceCents })
}
