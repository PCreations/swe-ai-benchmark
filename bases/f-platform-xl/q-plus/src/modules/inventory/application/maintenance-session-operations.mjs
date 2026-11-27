import { isActive, isInMaintenance } from '../domain/item.mjs';
import { planAfterCompletion } from '../domain/maintenance-plan.mjs';
import { ItemStatus } from '../domain/vocabulary.mjs';
import { InventoryErrorCode, successResponse } from '../errors/error-codes.mjs';
import { rejectWhen } from '../errors/operation-error.mjs';
import { dateOfInstant } from '../support/date-arithmetic.mjs';
import { validateArguments } from '../validation/argument-schema.mjs';
import { completeMaintenanceSchema, startMaintenanceSchema } from '../validation/maintenance-schemas.mjs';
import { requireItem, requirePlanOfItem } from './entity-lookups.mjs';

/**
 * `inventory.start_maintenance` and `inventory.complete_maintenance`
 * (doc §5.10, §5.11).
 */

/**
 * Opens a maintenance session on an active item.
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @param {unknown} args
 * @param {string} at
 * @returns {object}
 */
export function startMaintenanceOperation(store, args, at) {
  const values = validateArguments(args, startMaintenanceSchema);
  const book = store.read(values.org);
  const item = requireItem(book, values.item_id);
  if (values.plan_id !== undefined) {
    requirePlanOfItem(book, values.plan_id, item.item_id);
  }
  rejectWhen(!isActive(item), InventoryErrorCode.FAILED_PRECONDITION);
  const planId = values.plan_id ?? null;
  item.status = ItemStatus.IN_MAINTENANCE;
  item.session = { plan_id: planId, started_at: at };
  store.committed();
  return successResponse({ item_id: item.item_id, status: item.status, plan_id: planId, started_at: at });
}

/**
 * OUT_OF_RANGE unless `startedOn <= doneDate <= today`.
 * @param {string} doneDate
 * @param {string} startedAt session start instant
 * @param {string} today
 */
function checkDoneDate(doneDate, startedAt, today) {
  rejectWhen(doneDate < dateOfInstant(startedAt) || doneDate > today, InventoryErrorCode.OUT_OF_RANGE);
}

/**
 * Updates the plan of a planned session; returns its new due date.
 * @param {import('../state/organization-book.mjs').OrganizationBook} book
 * @param {string | null} planId
 * @param {string} doneDate
 * @param {number} costCents
 * @returns {string | null}
 */
function completePlan(book, planId, doneDate, costCents) {
  if (planId === null) {
    return null;
  }
  const plan = planAfterCompletion(book.findPlan(planId), doneDate, costCents);
  book.plans.set(plan.plan_id, plan);
  return plan.next_due;
}

/**
 * Closes the maintenance session of an item.
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @param {unknown} args
 * @param {string} at
 * @returns {object}
 */
export function completeMaintenanceOperation(store, args, at) {
  const values = validateArguments(args, completeMaintenanceSchema);
  const today = dateOfInstant(at);
  const item = requireItem(store.read(values.org), values.item_id);
  rejectWhen(!isInMaintenance(item), InventoryErrorCode.FAILED_PRECONDITION);
  const doneDate = values.done_date ?? today;
  checkDoneDate(doneDate, item.session.started_at, today);
  const planId = item.session.plan_id;
  const nextDue = completePlan(store.write(values.org), planId, doneDate, values.cost_cents);
  item.maintenance_cost_cents += values.cost_cents;
  item.status = ItemStatus.ACTIVE;
  item.session = null;
  store.committed();
  return successResponse({
    item_id: item.item_id,
    status: item.status,
    plan_id: planId,
    done_date: doneDate,
    cost_cents: values.cost_cents,
    next_due: nextDue,
    maintenance_cost_cents: item.maintenance_cost_cents,
  });
}
