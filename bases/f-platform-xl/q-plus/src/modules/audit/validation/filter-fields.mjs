/**
 * Common filters of `query` and `count` (§5): shape rules and the `target_id` dependency.
 */
import { invalidAuditArgument } from '../errors/audit-error.mjs';
import { actionRule, actorRule, instantRule, severityRule, targetIdRule, targetTypeRule } from './field-rules.mjs';

/** Optional filter fields and their rules. */
export const FILTER_FIELD_RULES = Object.freeze({
  actor: actorRule,
  action_prefix: actionRule,
  target_type: targetTypeRule,
  target_id: targetIdRule,
  severity_min: severityRule,
  from: instantRule,
  to: instantRule,
});

/**
 * Shape refinement: `target_id` requires `target_type`.
 * @param {Record<string, any>} parsed
 */
export function ensureTargetIdHasType(parsed) {
  if (parsed.target_id !== undefined && parsed.target_type === undefined) {
    throw invalidAuditArgument('target_id requires target_type');
  }
}

/**
 * Extracts the filter values of parsed arguments.
 * @param {Record<string, any>} parsed
 * @returns {Record<string, string|undefined>}
 */
export function pickFilters(parsed) {
  return Object.fromEntries(Object.keys(FILTER_FIELD_RULES).map((key) => [key, parsed[key]]));
}
