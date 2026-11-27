/**
 * Rounding rule of §2.6: half up on exact integers.
 */

/**
 * `round(n / d) = floor((2n + d) / (2d))`, computed with BigInt so that
 * products of rates and minutes stay exact.
 * @param {number | bigint} numerator  n >= 0
 * @param {number | bigint} denominator d > 0
 * @returns {number}
 */
export function roundHalfUpRatio(numerator, denominator) {
  const n = BigInt(numerator);
  const d = BigInt(denominator);
  return Number((2n * n + d) / (2n * d));
}
