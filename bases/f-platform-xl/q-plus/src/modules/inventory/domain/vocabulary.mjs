/**
 * Enumerations and numeric limits of the inventory model (doc §3).
 */

/** Depreciation methods. */
export const DepreciationMethod = Object.freeze({
  LINEAR: 'linear',
  DECLINING: 'declining',
  NONE: 'none',
});

/** @type {readonly string[]} */
export const DEPRECIATION_METHODS = Object.freeze(Object.values(DepreciationMethod));

/** Item lifecycle statuses (doc §3.5). */
export const ItemStatus = Object.freeze({
  ACTIVE: 'active',
  IN_MAINTENANCE: 'in_maintenance',
  RETIRED: 'retired',
});

/** @type {readonly string[]} */
export const ITEM_STATUSES = Object.freeze(Object.values(ItemStatus));

/** Movement kinds (doc §3.3). */
export const MovementKind = Object.freeze({
  INITIAL: 'initial',
  RECEIPT: 'receipt',
  ISSUE: 'issue',
  TRANSFER: 'transfer',
  ADJUSTMENT: 'adjustment',
  DISPOSAL: 'disposal',
});

/** @type {readonly string[]} every kind, as listed by `list_movements`. */
export const MOVEMENT_KINDS = Object.freeze(Object.values(MovementKind));

/** @type {readonly string[]} kinds accepted by `record_movement`. */
export const RECORDABLE_MOVEMENT_KINDS = Object.freeze([
  MovementKind.RECEIPT,
  MovementKind.ISSUE,
  MovementKind.TRANSFER,
  MovementKind.ADJUSTMENT,
]);

/** Numeric limits used by the validation rules. */
export const InventoryLimits = Object.freeze({
  MAX_CATEGORY_DEPTH: 3,
  CATEGORY_NAME_LENGTH: 80,
  ITEM_NAME_LENGTH: 120,
  PLAN_LABEL_LENGTH: 80,
  NOTE_LENGTH: 200,
  MIN_USEFUL_LIFE: 1,
  MAX_USEFUL_LIFE: 600,
  DEFAULT_USEFUL_LIFE: 60,
  MAX_COST_CENTS: 10_000_000_000,
  MAX_MAINTENANCE_COST_CENTS: 1_000_000_000,
  MAX_QUANTITY: 1_000_000,
  MAX_INTERVAL_DAYS: 3650,
  MAX_HORIZON_DAYS: 365,
  DEFAULT_ITEM_PAGE: 20,
  MAX_ITEM_PAGE: 100,
  DEFAULT_MOVEMENT_PAGE: 50,
  MAX_MOVEMENT_PAGE: 200,
});
