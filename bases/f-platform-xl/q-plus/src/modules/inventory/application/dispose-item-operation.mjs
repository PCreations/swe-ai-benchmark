import { isActive } from '../domain/item.mjs';
import { bookValueWhileActive } from '../domain/valuation-rules.mjs';
import { ItemStatus, MovementKind } from '../domain/vocabulary.mjs';
import { InventoryErrorCode, successResponse } from '../errors/error-codes.mjs';
import { rejectWhen } from '../errors/operation-error.mjs';
import { dateOfInstant } from '../support/date-arithmetic.mjs';
import { validateArguments } from '../validation/argument-schema.mjs';
import { disposeItemSchema } from '../validation/stock-schemas.mjs';
import { requireItem } from './entity-lookups.mjs';

/**
 * `inventory.dispose_item` (doc §5.15).
 */

/**
 * Disposal record: book value as if still active, and the gain or loss.
 * @param {import('../domain/item.mjs').Item} item
 * @param {string} disposalDate
 * @param {number} proceedsCents
 * @returns {{ date: string, proceeds_cents: number, book_value_cents: number, gain_cents: number }}
 */
function disposalRecord(item, disposalDate, proceedsCents) {
  const bookValue = bookValueWhileActive(item, disposalDate);
  return {
    date: disposalDate,
    proceeds_cents: proceedsCents,
    book_value_cents: bookValue,
    gain_cents: proceedsCents - bookValue,
  };
}

/**
 * Empties the stock with one `disposal` movement per location, in location
 * order; returns the movement identifiers in creation order.
 * @param {import('../state/organization-book.mjs').OrganizationBook} book
 * @param {import('../domain/item.mjs').Item} item
 * @param {string} at
 * @returns {string[]}
 */
function drainStock(book, item, at) {
  const ids = item.stock.map(
    (line) =>
      book.appendMovement({
        itemId: item.item_id,
        kind: MovementKind.DISPOSAL,
        location: line.location,
        quantity: line.quantity,
        delta: -line.quantity,
        at,
      }).movement_id,
  );
  item.stock = [];
  return ids;
}

/**
 * Deactivates every plan of the item.
 * @param {import('../state/organization-book.mjs').OrganizationBook} book
 * @param {string} itemId
 */
function deactivatePlans(book, itemId) {
  for (const plan of book.plansOfItem(itemId)) {
    book.plans.set(plan.plan_id, { ...plan, active: false });
  }
}

/**
 * Retires an active item.
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @param {unknown} args
 * @param {string} at
 * @returns {object}
 */
export function disposeItemOperation(store, args, at) {
  const values = validateArguments(args, disposeItemSchema);
  const item = requireItem(store.read(values.org), values.item_id);
  rejectWhen(!isActive(item), InventoryErrorCode.FAILED_PRECONDITION);
  const date = values.disposal_date;
  rejectWhen(date < item.in_service_date || date > dateOfInstant(at), InventoryErrorCode.OUT_OF_RANGE);
  const disposal = disposalRecord(item, date, values.proceeds_cents ?? 0);
  const book = store.write(values.org);
  const movementIds = drainStock(book, item, at);
  deactivatePlans(book, item.item_id);
  item.status = ItemStatus.RETIRED;
  item.disposal = disposal;
  store.committed();
  return successResponse({ item_id: item.item_id, status: item.status, disposal: { ...disposal }, movements: movementIds });
}
