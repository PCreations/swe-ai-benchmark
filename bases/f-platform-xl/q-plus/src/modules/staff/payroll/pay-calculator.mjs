/**
 * Weekly pay of an employee (§8.2), in integer cents. The total is rounded
 * once; the overtime pay is the difference between total and regular pay.
 */

import { LABOUR_CONSTANTS } from '../rules/labour-rules.mjs';
import { roundHalfUpRatio } from '../shared/half-up.mjs';
import { splitOvertime, splitOvertimeTiers } from './overtime-split.mjs';

/** Hourly rate applied to minutes, with percentages: 60 min x 100 %. */
export const PAY_DIVISOR = 6000;

/**
 * @typedef {object} WeeklyPay
 * @property {number} regularMinutes
 * @property {number} tier1Minutes
 * @property {number} tier2Minutes
 * @property {number} regularPayCents
 * @property {number} overtimePayCents
 * @property {number} totalPayCents
 */

/**
 * @param {{ worked: number, contract: number, tier1Size: number, rateCents: number }} input
 * @returns {WeeklyPay}
 */
export function computeWeeklyPay({ worked, contract, tier1Size, rateCents }) {
  const { regular, overtime } = splitOvertime(worked, contract);
  const { tier1, tier2 } = splitOvertimeTiers(overtime, tier1Size);
  const { tier1RatePercent, tier2RatePercent } = LABOUR_CONSTANTS;
  const weightedMinutes = 100 * regular + tier1RatePercent * tier1 + tier2RatePercent * tier2;
  const totalPayCents = roundHalfUpRatio(BigInt(rateCents) * BigInt(weightedMinutes), PAY_DIVISOR);
  const regularPayCents = roundHalfUpRatio(BigInt(rateCents) * BigInt(100 * regular), PAY_DIVISOR);
  return {
    regularMinutes: regular,
    tier1Minutes: tier1,
    tier2Minutes: tier2,
    regularPayCents,
    overtimePayCents: totalPayCents - regularPayCents,
    totalPayCents,
  };
}
