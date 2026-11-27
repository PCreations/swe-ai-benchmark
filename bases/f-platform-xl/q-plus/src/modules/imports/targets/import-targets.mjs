import { FieldKind } from './field-kinds.mjs';

/**
 * Import targets and their ordered field tables (doc §3).
 *
 * Each field has a kind, a `required` flag, an optional list of allowed
 * values (enumerations) and the `inventory` argument that receives it.
 */

/**
 * @typedef {object} TargetField
 * @property {string} name field name used by mappings
 * @property {string} kind one of {@link FieldKind}
 * @property {boolean} required
 * @property {string} argument name of the inventory argument
 * @property {readonly string[]} [allowed] enumeration values
 */

/**
 * @param {string} name
 * @param {string} kind
 * @param {boolean} required
 * @param {{ argument?: string, allowed?: readonly string[] }} [extra]
 * @returns {Readonly<TargetField>}
 */
function targetField(name, kind, required, extra = {}) {
  return Object.freeze({ name, kind, required, argument: extra.argument ?? name, allowed: extra.allowed });
}

const METHOD_VALUES = Object.freeze(['linear', 'declining', 'none']);
const KIND_VALUES = Object.freeze(['receipt', 'issue', 'transfer', 'adjustment']);

/** Names of the targets. */
export const ImportTarget = Object.freeze({
  CATEGORIES: 'categories',
  ITEMS: 'items',
  MOVEMENTS: 'movements',
});

/** @type {readonly string[]} */
export const IMPORT_TARGETS = Object.freeze(Object.values(ImportTarget));

/** Ordered field tables, by target. */
export const TARGET_FIELDS = Object.freeze({
  [ImportTarget.CATEGORIES]: Object.freeze([
    targetField('category_id', FieldKind.TEXT, true),
    targetField('name', FieldKind.TEXT, true),
    targetField('parent_id', FieldKind.TEXT, false),
    targetField('method', FieldKind.ENUM, false, { allowed: METHOD_VALUES }),
    targetField('useful_life_months', FieldKind.INTEGER, false),
  ]),
  [ImportTarget.ITEMS]: Object.freeze([
    targetField('item_id', FieldKind.TEXT, true),
    targetField('name', FieldKind.TEXT, true),
    targetField('category_id', FieldKind.TEXT, true),
    targetField('cost', FieldKind.MONEY, true, { argument: 'cost_cents' }),
    targetField('salvage', FieldKind.MONEY, false, { argument: 'salvage_cents' }),
    targetField('in_service_date', FieldKind.DATE, true),
    targetField('method', FieldKind.ENUM, false, { allowed: METHOD_VALUES }),
    targetField('useful_life_months', FieldKind.INTEGER, false),
    targetField('quantity', FieldKind.INTEGER, false),
    targetField('location', FieldKind.TEXT, true),
    targetField('serial', FieldKind.TEXT, false),
  ]),
  [ImportTarget.MOVEMENTS]: Object.freeze([
    targetField('item_id', FieldKind.TEXT, true),
    targetField('kind', FieldKind.ENUM, true, { allowed: KIND_VALUES }),
    targetField('quantity', FieldKind.INTEGER, true),
    targetField('location', FieldKind.TEXT, true),
    targetField('to_location', FieldKind.TEXT, false),
    targetField('note', FieldKind.TEXT, false),
  ]),
});

/**
 * The field of a target with this name, or undefined.
 * @param {string} target
 * @param {string} fieldName
 * @returns {TargetField | undefined}
 */
export function findTargetField(target, fieldName) {
  return TARGET_FIELDS[target].find((field) => field.name === fieldName);
}

/**
 * Required fields of a target, in table order.
 * @param {string} target
 * @returns {TargetField[]}
 */
export function requiredTargetFields(target) {
  return TARGET_FIELDS[target].filter((field) => field.required);
}
