/**
 * Straight-line depreciation (doc §4.2).
 */

/**
 * Accumulated straight-line depreciation for `0 < months < life`:
 * `floor(base × months / life)`. The product stays below 2^53 for every
 * accepted input (base ≤ 10^10, months < 600).
 * @param {number} baseCents depreciable base `B`
 * @param {number} usefulLifeMonths `L`
 * @param {number} months whole months elapsed, strictly between 0 and `L`
 * @returns {number}
 */
export function linearAccumulatedWithinLife(baseCents, usefulLifeMonths, months) {
  return Math.floor((baseCents * months) / usefulLifeMonths);
}
