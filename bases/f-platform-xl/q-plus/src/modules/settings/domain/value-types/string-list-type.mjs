import { toNfc, codePointCount, sortByCodePoints } from '../../shared/unicode-text.mjs';
import { MAX_STRING_VALUE_LENGTH, MAX_RAW_LIST_ITEMS } from '../../validation/bounds.mjs';
import { hasOnlyFields, readOptionalInteger, INVALID_CONSTRAINTS } from './constraint-reader.mjs';

/**
 * `string_list` setting type: a list of strings, each normalised to NFC,
 * then sorted by code points. The sorted order is canonical, which makes
 * list equality order-independent for callers.
 */

const STRING_LIST_CONSTRAINT_FIELDS = Object.freeze(['max_items', 'max_item_len']);

const MAX_ITEMS_BOUNDS = Object.freeze({ min: 0, max: MAX_RAW_LIST_ITEMS, fallback: 20 });

const MAX_ITEM_LEN_BOUNDS = Object.freeze({ min: 1, max: MAX_STRING_VALUE_LENGTH, fallback: 64 });

/**
 * @param {unknown} raw
 * @returns {{ max_items: number, max_item_len: number }|undefined}
 */
function normalizeStringListConstraints(raw) {
  if (!hasOnlyFields(raw, STRING_LIST_CONSTRAINT_FIELDS)) return INVALID_CONSTRAINTS;
  const items = readOptionalInteger(raw, 'max_items', MAX_ITEMS_BOUNDS);
  const itemLength = readOptionalInteger(raw, 'max_item_len', MAX_ITEM_LEN_BOUNDS);
  if (!items.valid || !itemLength.valid) return INVALID_CONSTRAINTS;
  return { max_items: items.value, max_item_len: itemLength.value };
}

/**
 * @param {unknown} raw
 * @returns {string[]|undefined}
 */
function normalizeStringListValue(raw) {
  if (!Array.isArray(raw) || !raw.every((item) => typeof item === 'string')) return undefined;
  return sortByCodePoints(raw.map(toNfc));
}

/**
 * @param {readonly string[]} sorted a normalised (sorted) list
 * @returns {boolean}
 */
function hasAdjacentDuplicate(sorted) {
  return sorted.some((item, index) => index > 0 && sorted[index - 1] === item);
}

/**
 * @param {readonly string[]} value
 * @param {{ max_items: number, max_item_len: number }} constraints
 * @returns {boolean}
 */
function stringListSatisfies(value, constraints) {
  if (value.length > constraints.max_items) return false;
  const lengthsOk = value.every((item) => {
    const length = codePointCount(item);
    return length >= 1 && length <= constraints.max_item_len;
  });
  return lengthsOk && !hasAdjacentDuplicate(value);
}

/** Descriptor of the `string_list` type. */
export const STRING_LIST_TYPE = Object.freeze({
  name: 'string_list',
  normalizeConstraints: normalizeStringListConstraints,
  normalizeValue: normalizeStringListValue,
  satisfies: stringListSatisfies,
});
