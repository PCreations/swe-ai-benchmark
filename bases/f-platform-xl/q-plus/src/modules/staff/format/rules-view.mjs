/**
 * Rules response body (§5.1, §5.2).
 */

/**
 * @param {string} org
 * @param {LabourRules} rules
 * @returns {object}
 */
export function renderRules(org, rules) {
  return {
    ok: true,
    org,
    max_weekly_minutes: rules.max_weekly_minutes,
    min_rest_minutes: rules.min_rest_minutes,
    max_shift_minutes: rules.max_shift_minutes,
    overtime_tier1_minutes: rules.overtime_tier1_minutes,
  };
}
