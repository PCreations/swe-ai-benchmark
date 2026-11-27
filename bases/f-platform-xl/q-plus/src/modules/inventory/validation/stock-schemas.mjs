import { InventoryLimits, MOVEMENT_KINDS, MovementKind, RECORDABLE_MOVEMENT_KINDS } from '../domain/vocabulary.mjs';
import { optional, required } from './argument-schema.mjs';
import {
  dateField,
  enumField,
  identifierField,
  instantField,
  integerField,
  locationField,
  movementCursorField,
  textField,
} from './field-types.mjs';

/**
 * Argument schemas of the movement, valuation and disposal operations
 * (doc §5.7, §5.8, §5.13 to §5.15).
 */

/**
 * The counted quantity of an adjustment may be 0; every other kind moves at
 * least one unit.
 * @param {{ kind: string, quantity: number }} values
 * @returns {boolean}
 */
function quantityFitsKind(values) {
  return values.kind === MovementKind.ADJUSTMENT || values.quantity >= 1;
}

/**
 * `to_location` is required for a transfer, forbidden otherwise, and must
 * differ from `location` once normalised.
 * @param {{ kind: string, location: string, to_location?: string }} values
 * @returns {boolean}
 */
function destinationFitsKind(values) {
  if (values.kind !== MovementKind.TRANSFER) {
    return values.to_location === undefined;
  }
  return values.to_location !== undefined && values.to_location !== values.location;
}

/** `inventory.record_movement` */
export const recordMovementSchema = Object.freeze({
  fields: {
    org: required(identifierField),
    item_id: required(identifierField),
    kind: required(enumField(RECORDABLE_MOVEMENT_KINDS)),
    quantity: required(integerField(0, InventoryLimits.MAX_QUANTITY)),
    location: required(locationField),
    to_location: optional(locationField),
    note: optional(textField(InventoryLimits.NOTE_LENGTH)),
  },
  refine: [quantityFitsKind, destinationFitsKind],
});

/** `inventory.list_movements` */
export const listMovementsSchema = Object.freeze({
  fields: {
    org: required(identifierField),
    item_id: optional(identifierField),
    kind: optional(enumField(MOVEMENT_KINDS)),
    location: optional(locationField),
    from: optional(instantField),
    to: optional(instantField),
    limit: optional(integerField(1, InventoryLimits.MAX_MOVEMENT_PAGE)),
    cursor: optional(movementCursorField),
  },
  refine: [(values) => values.from === undefined || values.to === undefined || values.from <= values.to],
});

/** `inventory.depreciation_schedule` */
export const depreciationScheduleSchema = Object.freeze({
  fields: {
    org: required(identifierField),
    item_id: required(identifierField),
  },
});

/** `inventory.valuation` */
export const valuationSchema = Object.freeze({
  fields: {
    org: required(identifierField),
    as_of: optional(dateField),
    category_id: optional(identifierField),
  },
});

/** `inventory.dispose_item` */
export const disposeItemSchema = Object.freeze({
  fields: {
    org: required(identifierField),
    item_id: required(identifierField),
    disposal_date: required(dateField),
    proceeds_cents: optional(integerField(0, InventoryLimits.MAX_COST_CENTS)),
  },
});
