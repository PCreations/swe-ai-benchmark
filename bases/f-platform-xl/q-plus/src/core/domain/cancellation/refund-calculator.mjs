/**
 * Calcul du remboursement d'une annulation (P9.R4).
 *
 * A = amount_cents restant, C = paid_credits_cents, D = paid_card_cents
 * (A = C + D), t = taux du palier.
 * Totale : R = floor(A x t / 10000).
 * Partielle de k places sur n : R = floor(A x k x t / (n x 10000)).
 * r_c = floor(R x C / A) (0 si A = 0), r_d = R - r_c.
 * Partielle : F += floor(A x k / n) - R.
 */
import { multiplyThenFloorDivide, productFloorDivide } from '../../shared/integer-math.mjs'
import { BASIS_POINTS_SCALE } from '../pricing/tiers.mjs'

/**
 * @typedef {object} RefundSplit
 * @property {number} refundedCents R
 * @property {number} creditsCents r_c, re-crédité au portefeuille
 * @property {number} cardCents r_d, rendu à la carte
 */

/**
 * Répartit R entre crédits et carte au prorata de C / A.
 * @param {number} refunded R
 * @param {{ amountCents: number, paidCreditsCents: number }} paid
 * @returns {RefundSplit}
 */
export function splitRefund(refunded, { amountCents, paidCreditsCents }) {
  const credits = amountCents === 0 ? 0 : multiplyThenFloorDivide(refunded, paidCreditsCents, amountCents)
  return { refundedCents: refunded, creditsCents: credits, cardCents: refunded - credits }
}

/**
 * Remboursement d'une annulation totale au taux `rateBp`.
 * @param {{ amountCents: number, paidCreditsCents: number }} paid
 * @param {number} rateBp
 * @returns {RefundSplit}
 */
export function totalCancellationRefund(paid, rateBp) {
  const refunded = multiplyThenFloorDivide(paid.amountCents, rateBp, BASIS_POINTS_SCALE)
  return splitRefund(refunded, paid)
}

/**
 * Remboursement d'une annulation partielle de `cancelledSeats` places sur
 * `heldSeats`, et frais retenus qu'elle ajoute à F.
 * @param {{ amountCents: number, paidCreditsCents: number }} paid
 * @param {number} cancelledSeats k
 * @param {number} heldSeats n
 * @param {number} rateBp
 * @returns {RefundSplit & { retainedFeeCents: number }}
 */
export function partialCancellationRefund(paid, cancelledSeats, heldSeats, rateBp) {
  const refunded = productFloorDivide([paid.amountCents, cancelledSeats, rateBp], heldSeats * BASIS_POINTS_SCALE)
  const proportional = multiplyThenFloorDivide(paid.amountCents, cancelledSeats, heldSeats)
  return { ...splitRefund(refunded, paid), retainedFeeCents: proportional - refunded }
}

/**
 * Remboursement intégral d'une annulation d'office (P5.R2) : R = A,
 * C au portefeuille, D à la carte.
 * @param {{ amountCents: number, paidCreditsCents: number, paidCardCents: number }} paid
 * @returns {RefundSplit}
 */
export function forcedCancellationRefund(paid) {
  return { refundedCents: paid.amountCents, creditsCents: paid.paidCreditsCents, cardCents: paid.paidCardCents }
}

/**
 * Remboursement nul (réservation en attente).
 * @returns {RefundSplit}
 */
export function emptyRefund() {
  return { refundedCents: 0, creditsCents: 0, cardCents: 0 }
}
