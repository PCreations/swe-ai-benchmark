/**
 * The single rounding rule of the module (doc §2.5): half up on exact integers.
 *
 * arrondi(n / d) = floor((2n + d) / (2d)) for n >= 0 and d > 0.
 *
 * @param {number} numerator integer >= 0
 * @param {number} denominator integer > 0
 */
export function roundHalfUp(numerator, denominator) {
  return Math.floor((2 * numerator + denominator) / (2 * denominator));
}

/**
 * A share in basis points, `arrondi(part × 10000 / whole)`, or null when the
 * whole is zero (no population to measure against).
 */
export function basisPointsOrNull(part, whole) {
  if (whole === 0) return null;
  return roundHalfUp(part * 10000, whole);
}

/** An average rounded half up, or null when there is nothing to average. */
export function roundedAverageOrNull(sum, count) {
  if (count === 0) return null;
  return roundHalfUp(sum, count);
}
