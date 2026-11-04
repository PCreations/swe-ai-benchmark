import { codePointCount } from '../shared/unicode-text.mjs';
import { isBoolean, isSafeInteger, isString } from './primitives.mjs';
import { MAX_STRING_VALUE_LENGTH, MAX_RAW_LIST_ITEMS } from './bounds.mjs';

/**
 * Shape of a `RAW_VALUE` (§2.2): a boolean, a safe integer, a string of at
 * most 4 096 code points, or a list of at most 100 such strings. Anything
 * else (null, decimals, objects, mixed lists) is malformed.
 *
 * The length limit applies to the value as received; NFC happens later,
 * when the value is confronted to the type of a definition.
 */

/**
 * @param {unknown} value
 * @returns {boolean}
 */
export function isRawValue(value) {
  if (isBoolean(value) || isSafeInteger(value)) return true;
  if (isString(value)) return isBoundedValueString(value);
  if (Array.isArray(value)) return isRawStringList(value);
  return false;
}

/**
 * @param {unknown} value
 * @returns {boolean}
 */
function isBoundedValueString(value) {
  return isString(value) && codePointCount(value) <= MAX_STRING_VALUE_LENGTH;
}

/**
 * @param {readonly unknown[]} list
 * @returns {boolean}
 */
function isRawStringList(list) {
  return list.length <= MAX_RAW_LIST_ITEMS && list.every(isBoundedValueString);
}
