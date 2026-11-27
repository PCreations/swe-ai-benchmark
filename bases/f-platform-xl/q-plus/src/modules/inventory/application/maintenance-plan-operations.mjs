import { isRetired } from '../domain/item.mjs';
import { dueMaintenanceRow, newMaintenancePlan, planLabelKey, planView } from '../domain/maintenance-plan.mjs';
import { InventoryErrorCode, successResponse } from '../errors/error-codes.mjs';
import { rejectWhen } from '../errors/operation-error.mjs';
import { addDays, dateOfInstant } from '../support/date-arithmetic.mjs';
import { compareByKeys } from '../support/strings.mjs';
import { nameKeyOf } from '../support/text-normalization.mjs';
import { validateArguments } from '../validation/argument-schema.mjs';
import { listDueMaintenanceSchema, scheduleMaintenanceSchema } from '../validation/maintenance-schemas.mjs';
import { requireItem, requireOptionalItem } from './entity-lookups.mjs';

/**
 * `inventory.schedule_maintenance` and `inventory.list_due_maintenance`
 * (doc §5.9, §5.12).
 */

const compareDueRows = compareByKeys([(row) => row.next_due, (row) => row.item_id, (row) => row.plan_id]);

/**
 * True when an active plan of the item already uses the label's name key.
 * @param {import('../state/organization-book.mjs').OrganizationBook} book
 * @param {string} itemId
 * @param {string} label
 * @returns {boolean}
 */
function activeLabelTaken(book, itemId, label) {
  const key = nameKeyOf(label);
  return book.plansOfItem(itemId).some((plan) => plan.active && planLabelKey(plan) === key);
}

/**
 * Creates a maintenance plan.
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @param {unknown} args
 * @param {string} at
 * @returns {object}
 */
export function scheduleMaintenanceOperation(store, args, at) {
  const values = validateArguments(args, scheduleMaintenanceSchema);
  const book = store.read(values.org);
  rejectWhen(book.findPlan(values.plan_id) !== undefined, InventoryErrorCode.ALREADY_EXISTS);
  const item = requireItem(book, values.item_id);
  rejectWhen(isRetired(item), InventoryErrorCode.FAILED_PRECONDITION);
  rejectWhen(activeLabelTaken(book, item.item_id, values.label), InventoryErrorCode.CONFLICT);
  const firstDue = values.first_due ?? addDays(dateOfInstant(at), values.interval_days);
  const plan = newMaintenancePlan(values, firstDue);
  store.write(values.org).plans.set(plan.plan_id, plan);
  store.committed();
  return successResponse({ plan: planView(plan) });
}

/**
 * Active plans due on or before `until`, optionally for one item.
 * @param {import('../state/organization-book.mjs').OrganizationBook} book
 * @param {string} until
 * @param {string | undefined} itemId
 * @returns {import('../domain/maintenance-plan.mjs').MaintenancePlan[]}
 */
function plansDueBy(book, until, itemId) {
  return Array.from(book.plans.values()).filter(
    (plan) => plan.active && plan.next_due <= until && (itemId === undefined || plan.item_id === itemId),
  );
}

/**
 * Lists the maintenance due within the horizon.
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @param {unknown} args
 * @param {string} at
 * @returns {object}
 */
export function listDueMaintenanceOperation(store, args, at) {
  const values = validateArguments(args, listDueMaintenanceSchema);
  const book = store.read(values.org);
  requireOptionalItem(book, values.item_id);
  const asOf = values.as_of ?? dateOfInstant(at);
  const until = addDays(asOf, values.horizon_days ?? 0);
  const rows = plansDueBy(book, until, values.item_id).map((plan) =>
    dueMaintenanceRow(plan, asOf, book.findItem(plan.item_id).status),
  );
  return successResponse({ as_of: asOf, until, plans: rows.sort(compareDueRows) });
}
