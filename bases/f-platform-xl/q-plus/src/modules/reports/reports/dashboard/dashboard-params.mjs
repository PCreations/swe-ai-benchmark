import { MONTH_INTERVAL_SPECS } from '../common/period-params.mjs';
import { requireMonthInterval } from '../common/range-checks.mjs';

/** Parameters and checks of `reports.dashboard` (doc §5.8). No limit, no cursor. */

/** Longest accepted interval, in months. */
export const DASHBOARD_MAX_MONTHS = 12;

export const DASHBOARD_PARAM_SPECS = MONTH_INTERVAL_SPECS;

/** Step 3: inverted bounds or more than 12 months. */
export function checkDashboardRange(params) {
  requireMonthInterval(params.from_month, params.to_month, DASHBOARD_MAX_MONTHS);
}
