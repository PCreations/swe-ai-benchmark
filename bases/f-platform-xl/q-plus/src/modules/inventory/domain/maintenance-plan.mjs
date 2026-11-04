import { addDays, daysBetween } from '../support/date-arithmetic.mjs';
import { nameKeyOf } from '../support/text-normalization.mjs';

/**
 * Maintenance plan entity (doc §3.4) and due-list rules (doc §5.12).
 */

/**
 * @typedef {object} MaintenancePlan
 * @property {string} plan_id
 * @property {string} item_id
 * @property {string} label
 * @property {number} interval_days
 * @property {string} next_due
 * @property {string | null} last_done
 * @property {number} done_count
 * @property {number} total_cost_cents
 * @property {boolean} active
 */

/**
 * Builds a new active plan.
 * @param {object} values validated `schedule_maintenance` arguments
 * @param {string} firstDue
 * @returns {MaintenancePlan}
 */
export function newMaintenancePlan(values, firstDue) {
  return {
    plan_id: values.plan_id,
    item_id: values.item_id,
    label: values.label,
    interval_days: values.interval_days,
    next_due: firstDue,
    last_done: null,
    done_count: 0,
    total_cost_cents: 0,
    active: true,
  };
}

/**
 * The nine-key plan view.
 * @param {MaintenancePlan} plan
 * @returns {MaintenancePlan}
 */
export function planView(plan) {
  return { ...plan };
}

/**
 * Plan after a completed planned maintenance.
 * @param {MaintenancePlan} plan
 * @param {string} doneDate
 * @param {number} costCents
 * @returns {MaintenancePlan}
 */
export function planAfterCompletion(plan, doneDate, costCents) {
  return {
    ...plan,
    last_done: doneDate,
    next_due: addDays(doneDate, plan.interval_days),
    done_count: plan.done_count + 1,
    total_cost_cents: plan.total_cost_cents + costCents,
  };
}

/**
 * Name key of a plan label.
 * @param {MaintenancePlan} plan
 * @returns {string}
 */
export function planLabelKey(plan) {
  return nameKeyOf(plan.label);
}

/**
 * State of a plan relative to a reference date.
 * @param {number} daysOverdue
 * @returns {'overdue' | 'due' | 'upcoming'}
 */
export function dueState(daysOverdue) {
  if (daysOverdue > 0) {
    return 'overdue';
  }
  return daysOverdue === 0 ? 'due' : 'upcoming';
}

/**
 * Row of `list_due_maintenance`.
 * @param {MaintenancePlan} plan
 * @param {string} asOf
 * @param {string} itemStatus
 * @returns {object}
 */
export function dueMaintenanceRow(plan, asOf, itemStatus) {
  const daysOverdue = daysBetween(asOf, plan.next_due);
  return {
    plan_id: plan.plan_id,
    item_id: plan.item_id,
    label: plan.label,
    next_due: plan.next_due,
    days_overdue: daysOverdue,
    state: dueState(daysOverdue),
    item_status: itemStatus,
  };
}
