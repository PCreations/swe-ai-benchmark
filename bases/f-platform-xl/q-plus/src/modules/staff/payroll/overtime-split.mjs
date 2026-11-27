/**
 * Splitting worked minutes into contractual and overtime minutes, shared by
 * the schedule, the timesheet and the reports API.
 */

/**
 * @param {number} worked minutes worked in the week
 * @param {number} contract contractual minutes
 * @returns {{ regular: number, overtime: number }}
 */
export function splitOvertime(worked, contract) {
  const regular = Math.min(worked, contract);
  return { regular, overtime: worked - regular };
}

/**
 * Splits overtime into the 125 % tier (at most `tier1Size`) and the 150 % tier.
 * @param {number} overtime
 * @param {number} tier1Size
 * @returns {{ tier1: number, tier2: number }}
 */
export function splitOvertimeTiers(overtime, tier1Size) {
  const tier1 = Math.min(overtime, tier1Size);
  return { tier1, tier2: overtime - tier1 };
}
