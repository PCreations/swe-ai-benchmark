/**
 * Argument schemas of `staff.set_rules` and `staff.get_rules` (§5).
 */

import { RULE_BOUNDS, RULE_NAMES } from '../rules/labour-rules.mjs';
import { atLeastOneOf } from './argument-check.mjs';
import { mandatory, optional } from './argument-fields.mjs';
import { boundedInteger, parseStaffIdentifier } from './value-parsers.mjs';

/**
 * Optional integer fields for every rule, within its bounds.
 * @returns {Record<string, object>}
 */
function ruleFields() {
  const fields = {};
  for (const name of RULE_NAMES) {
    fields[name] = optional(boundedInteger(RULE_BOUNDS[name].min, RULE_BOUNDS[name].max));
  }
  return fields;
}

/** `staff.set_rules`: at least one rule supplied. */
export const SET_RULES_ARGS = Object.freeze({
  fields: { org: mandatory(parseStaffIdentifier), ...ruleFields() },
  constraints: [atLeastOneOf(RULE_NAMES)],
});

/** `staff.get_rules` */
export const GET_RULES_ARGS = Object.freeze({
  fields: { org: mandatory(parseStaffIdentifier) },
});
