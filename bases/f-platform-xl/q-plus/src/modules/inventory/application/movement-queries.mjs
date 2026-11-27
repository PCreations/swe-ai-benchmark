import { compareMovementNumbers, movementView } from '../domain/movement.mjs';
import { InventoryLimits } from '../domain/vocabulary.mjs';
import { successResponse } from '../errors/error-codes.mjs';
import { validateArguments } from '../validation/argument-schema.mjs';
import { listMovementsSchema } from '../validation/stock-schemas.mjs';
import { requireOptionalItem } from './entity-lookups.mjs';
import { paginateAfterCursor } from './pagination.mjs';

/**
 * Movement filtering shared by `inventory.list_movements` (doc §5.8) and the
 * `listMovements` read access (doc §9.2).
 */

/**
 * @typedef {object} MovementFilter
 * @property {string} [item_id]
 * @property {string} [kind]
 * @property {string} [location] normalised; matches `location` or `to_location`
 * @property {string} [from] inclusive lower bound on `at`
 * @property {string} [to] exclusive upper bound on `at`
 */

/**
 * @param {import('../domain/movement.mjs').Movement} movement
 * @param {string | undefined} location
 * @returns {boolean}
 */
function touchesLocation(movement, location) {
  return location === undefined || movement.location === location || movement.to_location === location;
}

/**
 * @param {import('../domain/movement.mjs').Movement} movement
 * @param {MovementFilter} filter
 * @returns {boolean}
 */
function withinPeriod(movement, filter) {
  return (filter.from === undefined || movement.at >= filter.from) && (filter.to === undefined || movement.at < filter.to);
}

/**
 * True when the movement satisfies every present filter key.
 * @param {import('../domain/movement.mjs').Movement} movement
 * @param {MovementFilter} filter
 * @returns {boolean}
 */
export function movementMatches(movement, filter) {
  return (
    (filter.item_id === undefined || movement.item_id === filter.item_id) &&
    (filter.kind === undefined || movement.kind === filter.kind) &&
    touchesLocation(movement, filter.location) &&
    withinPeriod(movement, filter)
  );
}

/**
 * Filtered movements in number order (the storage order).
 * @param {import('../state/organization-book.mjs').OrganizationBook} book
 * @param {MovementFilter} filter
 * @returns {import('../domain/movement.mjs').Movement[]}
 */
export function filterMovements(book, filter) {
  return book.movements.filter((movement) => movementMatches(movement, filter));
}

/**
 * Lists movements with filters and numeric cursor pagination.
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function listMovementsOperation(store, args) {
  const values = validateArguments(args, listMovementsSchema);
  const book = store.read(values.org);
  requireOptionalItem(book, values.item_id);
  const { page, nextCursor } = paginateAfterCursor(filterMovements(book, values), {
    cursor: values.cursor,
    limit: values.limit ?? InventoryLimits.DEFAULT_MOVEMENT_PAGE,
    keyOf: (movement) => movement.movement_id,
    isAfter: (key, cursor) => compareMovementNumbers(key, cursor) > 0,
  });
  return successResponse({ movements: page.map(movementView), next_cursor: nextCursor });
}
