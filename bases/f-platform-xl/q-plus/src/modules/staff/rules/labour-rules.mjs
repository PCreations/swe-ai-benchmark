/**
 * Organisation rules (§3.1) and the fixed labour constants.
 */

/**
 * @typedef {object} LabourRules
 * @property {number} max_weekly_minutes
 * @property {number} min_rest_minutes
 * @property {number} max_shift_minutes
 * @property {number} overtime_tier1_minutes
 */

/** Names of the configurable rules, in response order. */
export const RULE_NAMES = Object.freeze([
  'max_weekly_minutes',
  'min_rest_minutes',
  'max_shift_minutes',
  'overtime_tier1_minutes',
]);

/** Inclusive bounds of each rule. */
export const RULE_BOUNDS = Object.freeze({
  max_weekly_minutes: Object.freeze({ min: 60, max: 4800 }),
  min_rest_minutes: Object.freeze({ min: 0, max: 1440 }),
  max_shift_minutes: Object.freeze({ min: 60, max: 1440 }),
  overtime_tier1_minutes: Object.freeze({ min: 0, max: 2400 }),
});

/** Default rules of a new organisation. */
export const DEFAULT_LABOUR_RULES = Object.freeze({
  max_weekly_minutes: 2880,
  min_rest_minutes: 660,
  max_shift_minutes: 600,
  overtime_tier1_minutes: 480,
});

/** Fixed, non-configurable constants. */
export const LABOUR_CONSTANTS = Object.freeze({
  breakRequiredAboveWorkedMinutes: 360,
  minimumBreakMinutes: 20,
  tier1RatePercent: 125,
  tier2RatePercent: 150,
});

/**
 * A fresh copy of the default rules.
 * @returns {LabourRules}
 */
export function createDefaultRules() {
  return { ...DEFAULT_LABOUR_RULES };
}

/**
 * The rules with the supplied fields replaced.
 * @param {LabourRules} current
 * @param {Partial<LabourRules>} changes undefined fields are kept
 * @returns {LabourRules}
 */
export function mergeRules(current, changes) {
  const merged = { ...current };
  for (const name of RULE_NAMES) {
    if (changes[name] !== undefined) {
      merged[name] = changes[name];
    }
  }
  return merged;
}
