/**
 * The single rounding rule of the module (§2.5): half up on exact integers.
 */

/**
 * `round(n / d) = floor((2n + d) / (2d))` for integers `n >= 0`, `d > 0`.
 * Uses BigInt so that large intermediate products stay exact.
 * @param {number} numerator
 * @param {number} denominator
 * @returns {number}
 */
export function roundHalfUp(numerator, denominator) {
  const n = BigInt(numerator);
  const d = BigInt(denominator);
  return Number((2n * n + d) / (2n * d));
}

/**
 * Ratio in basis points, or `null` when the denominator is zero.
 * @param {number} part
 * @param {number} whole
 * @returns {number | null}
 */
export function basisPointsOrNull(part, whole) {
  return whole === 0 ? null : roundHalfUp(part * 10000, whole);
}
