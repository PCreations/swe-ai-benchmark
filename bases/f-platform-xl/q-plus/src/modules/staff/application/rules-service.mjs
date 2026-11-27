/**
 * Rules operations (§5). Rules apply when a shift is laid down: changing
 * them never invalidates nor removes existing shifts.
 */

import { renderRules } from '../format/rules-view.mjs';
import { mergeRules } from '../rules/labour-rules.mjs';
import { maximumBelowActiveContract } from '../rules/rules-policy.mjs';
import { STAFF_ERROR_CODES, failWhen } from '../shared/staff-errors.mjs';
import { replaceRules } from '../state/staff-mutations.mjs';
import { checkArguments } from '../validation/argument-check.mjs';
import { GET_RULES_ARGS, SET_RULES_ARGS } from '../validation/rules-schemas.mjs';

/**
 * `staff.set_rules`: replaces the supplied rules only.
 * @param {StaffContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function setRules(context, args) {
  const input = checkArguments(args, SET_RULES_ARGS);
  const orgState = context.org(input.org);
  const employees = Object.values(orgState.employees);
  const tightened = input.max_weekly_minutes !== undefined && maximumBelowActiveContract(employees, input.max_weekly_minutes);
  failWhen(tightened, STAFF_ERROR_CODES.FAILED_PRECONDITION, 'contract above new maximum');
  replaceRules(orgState, mergeRules(orgState.rules, input));
  context.persist(input.org, orgState);
  return renderRules(input.org, orgState.rules);
}

/**
 * `staff.get_rules`.
 * @param {StaffContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function getRules(context, args) {
  const input = checkArguments(args, GET_RULES_ARGS);
  return renderRules(input.org, context.org(input.org).rules);
}
