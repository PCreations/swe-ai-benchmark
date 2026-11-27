/**
 * Declining-balance depreciation with switch to straight line (doc §4.3).
 */

/**
 * Coefficient in hundredths for a life of `years` years.
 * @param {number} years n ≥ 3
 * @returns {number} 125, 175 or 225
 */
export function decliningCoefficient(years) {
  if (years <= 4) {
    return 125;
  }
  return years <= 6 ? 175 : 225;
}

/**
 * Yearly rate in basis points: `floor(coef × 100 / n)`.
 * @param {number} usefulLifeMonths a multiple of 12, at least 36
 * @returns {number}
 */
export function decliningRateBasisPoints(usefulLifeMonths) {
  const years = usefulLifeMonths / 12;
  return Math.floor((decliningCoefficient(years) * 100) / years);
}

/**
 * Yearly allowances `D_1 … D_n`. Each year takes the larger of the
 * declining allowance and the straight-line allowance over the remaining
 * years, never more than the remaining base; the last year settles it.
 * @param {number} baseCents `B`
 * @param {number} usefulLifeMonths `L`
 * @returns {number[]} n allowances whose sum is `B`
 */
export function decliningAnnuities(baseCents, usefulLifeMonths) {
  const years = usefulLifeMonths / 12;
  const rate = decliningRateBasisPoints(usefulLifeMonths);
  const annuities = [];
  let remaining = baseCents;
  for (let year = 1; year < years; year += 1) {
    const allowance = decliningYearAllowance(remaining, rate, years - year + 1);
    annuities.push(allowance);
    remaining -= allowance;
  }
  annuities.push(remaining);
  return annuities;
}

/**
 * `min(R, max(floor(R × rate / 10000), floor(R / yearsLeft)))`.
 * @param {number} remaining `R_k`
 * @param {number} rateBasisPoints
 * @param {number} yearsLeft `n − k + 1`
 * @returns {number}
 */
function decliningYearAllowance(remaining, rateBasisPoints, yearsLeft) {
  const declining = Math.floor((remaining * rateBasisPoints) / 10000);
  const straight = Math.floor(remaining / yearsLeft);
  return Math.min(remaining, Math.max(declining, straight));
}

/**
 * Accumulated declining depreciation for `0 < months < L`: full years plus
 * a pro-rata (floored) share of the current year's allowance.
 * @param {number} baseCents
 * @param {number} usefulLifeMonths
 * @param {number} months
 * @returns {number}
 */
export function decliningAccumulatedWithinLife(baseCents, usefulLifeMonths, months) {
  const annuities = decliningAnnuities(baseCents, usefulLifeMonths);
  const fullYears = Math.floor(months / 12);
  const monthsIntoYear = months % 12;
  let accumulated = 0;
  for (let index = 0; index < fullYears; index += 1) {
    accumulated += annuities[index];
  }
  return accumulated + Math.floor((annuities[fullYears] * monthsIntoYear) / 12);
}
