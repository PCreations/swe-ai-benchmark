/**
 * Niveaux de remise (P7.R2) et leurs taux en points de base.
 */

/** Échelle des points de base : 10000 = 100 %. */
export const BASIS_POINTS_SCALE = 10000

/** Taux de remise par niveau, en points de base. */
export const TIER_DISCOUNT_BP = Object.freeze({
  none: 0,
  silver: 1000,
  gold: 2500,
})

/** Niveaux admis par set_tier, valeurs exactes. */
export const TIERS = Object.freeze(Object.keys(TIER_DISCOUNT_BP))

/**
 * Indique si une valeur est un niveau du contrat.
 * @param {unknown} value
 * @returns {value is string}
 */
export function isTier(value) {
  return TIERS.includes(/** @type {string} */ (value))
}

/**
 * Taux de remise d'un niveau, en points de base.
 * @param {string} tier
 */
export function discountRateOfTier(tier) {
  return TIER_DISCOUNT_BP[tier] ?? 0
}
