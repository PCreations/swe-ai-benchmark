/**
 * Montant d'une réservation à sa confirmation (P7.R3).
 *
 * brut = seats x price_cents ; remise = floor((brut x taux + 5000) / 10000)
 * (arrondi demi vers le haut, sur la REMISE, calculée sur le brut TOTAL) ;
 * amount_cents = brut - remise.
 */
import { roundHalfUpScaled } from '../../shared/integer-math.mjs'
import { BASIS_POINTS_SCALE, discountRateOfTier } from './tiers.mjs'

/**
 * @typedef {object} PriceBreakdown
 * @property {number} grossCents
 * @property {number} discountCents
 * @property {number} amountCents
 */

/**
 * Remise arrondie au centime, demi vers le haut.
 * @param {number} grossCents
 * @param {number} rateBp
 */
export function discountCents(grossCents, rateBp) {
  return roundHalfUpScaled(grossCents, rateBp, BASIS_POINTS_SCALE)
}

/**
 * Décomposition du prix de `seats` places au prix unitaire et au niveau donnés.
 * @param {number} seats
 * @param {number} unitPriceCents
 * @param {string} tier
 * @returns {PriceBreakdown}
 */
export function priceBreakdown(seats, unitPriceCents, tier) {
  const grossCents = seats * unitPriceCents
  const discount = discountCents(grossCents, discountRateOfTier(tier))
  return { grossCents, discountCents: discount, amountCents: grossCents - discount }
}

/**
 * Montant dû (amount_cents).
 * @param {number} seats
 * @param {number} unitPriceCents
 * @param {string} tier
 */
export function amountDue(seats, unitPriceCents, tier) {
  return priceBreakdown(seats, unitPriceCents, tier).amountCents
}
