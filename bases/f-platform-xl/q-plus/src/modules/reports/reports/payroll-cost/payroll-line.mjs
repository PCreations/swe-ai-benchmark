import { roundHalfUp } from '../../shared/rounding.mjs';

/** Cost of one (employee, week) couple (doc §5.6). Roundings happen per couple. */

/** Summed quantities of payroll lines, in output order. */
export const PAYROLL_SUM_FIELDS = Object.freeze([
  'lines', 'worked_minutes', 'overtime_minutes', 'regular_pay_cents', 'overtime_pay_cents',
  'gross_cents', 'charges_cents', 'cost_cents',
]);

/**
 * @param {{ overtime_premium_pct: number, employer_charge_bp: number }} params
 * @returns {object} the costed couple
 */
export function costPayrollCouple(hours, params) {
  const rate = hours.hourly_rate_cents;
  const regularPay = roundHalfUp(rate * hours.regular_minutes, 60);
  const overtimePay = roundHalfUp(rate * hours.overtime_minutes * params.overtime_premium_pct, 6000);
  const gross = regularPay + overtimePay;
  const charges = roundHalfUp(gross * params.employer_charge_bp, 10000);
  return {
    employee_id: hours.employee_id,
    name: hours.name,
    week: hours.week,
    lines: 1,
    worked_minutes: hours.worked_minutes,
    overtime_minutes: hours.overtime_minutes,
    regular_pay_cents: regularPay,
    overtime_pay_cents: overtimePay,
    gross_cents: gross,
    charges_cents: charges,
    cost_cents: gross + charges,
  };
}

/**
 * `avg_hourly_cost_cents = arrondi(cost × 60 / worked)`, null when worked = 0.
 * @param {{ cost_cents: number, worked_minutes: number }} sums
 */
export function averageHourlyCost(sums) {
  if (sums.worked_minutes === 0) return null;
  return roundHalfUp(sums.cost_cents * 60, sums.worked_minutes);
}
