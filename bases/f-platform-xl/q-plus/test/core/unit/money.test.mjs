// Unitaires : prix, remises, remboursements, portefeuille, centimes (P7.R3, P8, P9.R4).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { amountDue, discountCents, priceBreakdown } from '../../../src/core/domain/pricing/price-calculator.mjs'
import { discountRateOfTier, isTier, TIERS } from '../../../src/core/domain/pricing/tiers.mjs'
import { emptyRefund, forcedCancellationRefund, partialCancellationRefund, splitRefund, totalCancellationRefund } from '../../../src/core/domain/cancellation/refund-calculator.mjs'
import { cancellationDeadlines, refundRateAt } from '../../../src/core/domain/cancellation/refund-tier.mjs'
import { creditWallet, debitWalletUpTo } from '../../../src/core/domain/wallet/wallet.mjs'
import { createMemberRecord } from '../../../src/core/domain/tenancy/member.mjs'
import { assertCents, InvalidCentsError, isCents } from '../../../src/core/shared/cents.mjs'
import { multiplyThenFloorDivide, productFloorDivide, roundHalfUpScaled, sumOf } from '../../../src/core/shared/integer-math.mjs'
import { instantToSeconds, secondsToInstant } from '../../../src/core/time/utc-instant.mjs'

test('niveaux et taux de remise', () => {
  assert.deepEqual(TIERS, ['none', 'silver', 'gold'])
  assert.deepEqual(TIERS.map(discountRateOfTier), [0, 1000, 2500])
  assert.equal(discountRateOfTier('unknown'), 0)
  assert.equal(isTier('gold'), true)
  assert.equal(isTier('Gold'), false)
})

test('montant : la remise porte sur le brut total, arrondi demi vers le haut', () => {
  assert.deepEqual(priceBreakdown(3, 333, 'gold'), { grossCents: 999, discountCents: 250, amountCents: 749 })
  assert.equal(discountCents(5, 1000), 1)
  assert.equal(discountCents(4, 1000), 0)
  assert.equal(amountDue(1, 1500, 'silver'), 1350)
  assert.equal(amountDue(10000, 100_000_000, 'gold'), 750_000_000_000)
})

test('remboursement total et répartition crédits / carte', () => {
  const paid = { amountCents: 4320, paidCreditsCents: 3650, paidCardCents: 670 }
  assert.deepEqual(totalCancellationRefund(paid, 10000), { refundedCents: 4320, creditsCents: 3650, cardCents: 670 })
  assert.deepEqual(totalCancellationRefund(paid, 5000), { refundedCents: 2160, creditsCents: 1825, cardCents: 335 })
  assert.deepEqual(totalCancellationRefund(paid, 0), { refundedCents: 0, creditsCents: 0, cardCents: 0 })
  assert.deepEqual(splitRefund(0, { amountCents: 0, paidCreditsCents: 0 }), { refundedCents: 0, creditsCents: 0, cardCents: 0 })
})

test('remboursement partiel : un seul arrondi et frais retenus F', () => {
  const paid = { amountCents: 1001, paidCreditsCents: 1001, paidCardCents: 0 }
  assert.deepEqual(partialCancellationRefund(paid, 1, 3, 5000), { refundedCents: 166, creditsCents: 166, cardCents: 0, retainedFeeCents: 167 })
  assert.deepEqual(partialCancellationRefund(paid, 2, 3, 10000), { refundedCents: 667, creditsCents: 667, cardCents: 0, retainedFeeCents: 0 })
})

test('arithmétique exacte au-delà de 2^53', () => {
  const huge = { amountCents: 1_000_000_000_000, paidCreditsCents: 999_999_999_999, paidCardCents: 1 }
  const refund = partialCancellationRefund(huge, 9999, 10000, 5000)
  assert.equal(refund.refundedCents, 499_950_000_000)
  assert.equal(refund.creditsCents, 499_949_999_999)
  assert.equal(multiplyThenFloorDivide(2 ** 52, 2 ** 10, 2 ** 11), 2 ** 51)
  assert.equal(productFloorDivide([10, 10, 10], 7), 142)
  assert.equal(roundHalfUpScaled(15, 5000, 10000), 8)
  assert.equal(sumOf([1, 2, 3]), 6)
})

test('annulation d\'office et remboursement nul', () => {
  assert.deepEqual(forcedCancellationRefund({ amountCents: 900, paidCreditsCents: 400, paidCardCents: 500 }), { refundedCents: 900, creditsCents: 400, cardCents: 500 })
  assert.deepEqual(emptyRefund(), { refundedCents: 0, creditsCents: 0, cardCents: 0 })
})

test('paliers en heure murale : D48 et D24 autour d\'un changement d\'heure', () => {
  const start = instantToSeconds('2031-03-31T08:00:00Z')
  const { d48, d24 } = cancellationDeadlines('Europe/Paris', start)
  assert.equal(secondsToInstant(d48), '2031-03-29T09:00:00Z')
  assert.equal(secondsToInstant(d24), '2031-03-30T08:00:00Z')
  assert.equal((start - d48) / 3600, 47)
  const autumn = cancellationDeadlines('Europe/Paris', instantToSeconds('2031-10-27T09:00:00Z'))
  assert.equal((instantToSeconds('2031-10-27T09:00:00Z') - autumn.d48) / 3600, 49)
  assert.equal(refundRateAt('UTC', start, start - 48 * 3600 - 1), 10000)
  assert.equal(refundRateAt('UTC', start, start - 48 * 3600), 5000)
  assert.equal(refundRateAt('UTC', start, start - 24 * 3600), 0)
  assert.equal(refundRateAt('UTC', start, start + 3600), 0)
})

test('portefeuille : crédit, débit plafonné au solde', () => {
  const member = createMemberRecord('m', 'member')
  assert.equal(creditWallet(member, 500), 500)
  assert.equal(debitWalletUpTo(member, 800), 500)
  assert.equal(member.balanceCents, 0)
  assert.equal(debitWalletUpTo(member, 0), 0)
})

test('centimes : entiers >= 0 seulement', () => {
  assert.deepEqual([isCents(0), isCents(12), isCents(-1), isCents(1.5), isCents('3')], [true, true, false, false, false])
  assert.equal(assertCents(5, 'x'), 5)
  assert.throws(() => assertCents(-5, 'balance_cents'), InvalidCentsError)
  assert.throws(() => creditWallet(createMemberRecord('m', 'member'), -1), /credit must be/)
})
