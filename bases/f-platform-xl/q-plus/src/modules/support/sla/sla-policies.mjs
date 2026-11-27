/**
 * SLA policies per priority (§3.2): first response and resolution targets in
 * business minutes.
 */

import { PRIORITIES } from '../tickets/ticket-vocabulary.mjs';

/**
 * @typedef {object} SlaPolicy
 * @property {number} first_response_minutes
 * @property {number} resolution_minutes
 */

/** Documented defaults. */
export const DEFAULT_SLA_POLICIES = Object.freeze({
  low: Object.freeze({ first_response_minutes: 1440, resolution_minutes: 4800 }),
  normal: Object.freeze({ first_response_minutes: 480, resolution_minutes: 2400 }),
  high: Object.freeze({ first_response_minutes: 240, resolution_minutes: 960 }),
  urgent: Object.freeze({ first_response_minutes: 60, resolution_minutes: 240 }),
});

/**
 * A fresh, mutable copy of the default policy table.
 * @returns {Record<string, SlaPolicy>}
 */
export function createDefaultPolicyTable() {
  const table = {};
  for (const priority of PRIORITIES) {
    table[priority] = { ...DEFAULT_SLA_POLICIES[priority] };
  }
  return table;
}

/**
 * The policy applying to a priority, defaults included.
 * @param {Record<string, SlaPolicy>} table
 * @param {string} priority
 * @returns {SlaPolicy}
 */
export function policyForPriority(table, priority) {
  return table[priority] ?? DEFAULT_SLA_POLICIES[priority];
}

/**
 * The four policies in priority order, as rendered by `get_calendar`.
 * @param {Record<string, SlaPolicy>} table
 * @returns {Array<{ priority: string } & SlaPolicy>}
 */
export function listPolicies(table) {
  return PRIORITIES.map((priority) => {
    const policy = policyForPriority(table, priority);
    return {
      priority,
      first_response_minutes: policy.first_response_minutes,
      resolution_minutes: policy.resolution_minutes,
    };
  });
}
