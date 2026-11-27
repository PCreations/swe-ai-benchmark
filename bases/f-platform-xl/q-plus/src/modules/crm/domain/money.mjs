/**
 * Money arithmetic in integer cents.
 */

/**
 * Weighted rounding `pondéré(x, p) = floor((x × p + 50) / 100)` (doc §3.3): nearest cent, half
 * up. Computed with big integers so that pipeline totals never lose precision.
 * @param {number} amountCents non-negative integer
 * @param {number} probabilityPct integer 0 to 100
 * @returns {number}
 */
export function weightedCents(amountCents, probabilityPct) {
  const product = BigInt(amountCents) * BigInt(probabilityPct) + 50n;
  return Number(product / 100n);
}

/**
 * Sums amounts in cents.
 * @param {Iterable<number>} amounts
 * @returns {number}
 */
export function sumCents(amounts) {
  let total = 0;
  for (const amount of amounts) {
    total += amount;
  }
  return total;
}
