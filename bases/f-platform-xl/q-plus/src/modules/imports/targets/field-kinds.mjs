/**
 * Kinds of importable fields (doc §3, §4).
 */
export const FieldKind = Object.freeze({
  TEXT: 'text',
  ENUM: 'enum',
  INTEGER: 'integer',
  DATE: 'date',
  MONEY: 'money',
});

/**
 * Row-level error codes (doc §6.3). Never operation responses.
 */
export const RowErrorCode = Object.freeze({
  COLUMN_COUNT: 'column_count',
  INVALID_INTEGER: 'invalid_integer',
  INVALID_MONEY: 'invalid_money',
  INVALID_DATE: 'invalid_date',
  INVALID_ENUM: 'invalid_enum',
  MISSING_VALUE: 'missing_value',
});

/**
 * Row error code reporting a refusal of `inventory`.
 * @param {string} inventoryError e.g. `NOT_FOUND`
 * @returns {string} e.g. `inventory:NOT_FOUND`
 */
export function inventoryRowErrorCode(inventoryError) {
  return `inventory:${inventoryError}`;
}
