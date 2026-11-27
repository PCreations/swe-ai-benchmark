/**
 * Portefeuille d'un membre dans un locataire (P8.R1, P8.R2).
 * balance_cents est un entier >= 0, initialement 0.
 */
import { assertCents } from '../../shared/cents.mjs'

/**
 * Crédite le portefeuille et rend le solde après.
 * @param {import('../tenancy/member.mjs').MemberRecord} member
 * @param {number} amountCents
 */
export function creditWallet(member, amountCents) {
  member.balanceCents = assertCents(member.balanceCents + assertCents(amountCents, 'credit'), 'balance_cents')
  return member.balanceCents
}

/**
 * Débite au plus `amountCents` du portefeuille : min(solde, montant).
 * @param {import('../tenancy/member.mjs').MemberRecord} member
 * @param {number} amountCents
 * @returns {number} montant effectivement débité
 */
export function debitWalletUpTo(member, amountCents) {
  const debited = Math.min(member.balanceCents, assertCents(amountCents, 'debit'))
  member.balanceCents -= debited
  return debited
}
