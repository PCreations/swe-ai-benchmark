import { toNfc, codePointCount } from '../shared/unicode-text.mjs';
import { SCOPE_ORDER } from '../domain/scopes.mjs';
import { TYPE_NAMES } from '../domain/value-types/type-registry.mjs';
import {
  isPlainObject, isIntegerBetween, isString, isBoolean, isIdentifier, isSettingKey, hasDuplicates,
} from './primitives.mjs';
import { isRawValue } from './raw-value.mjs';
import { DECIMAL_CURSOR_PATTERN } from './patterns.mjs';
import {
  MAX_DESCRIPTION_LENGTH, MAX_PREFIX_LENGTH, MAX_EXPECTED_REVISION, PAGE_LIMIT_BOUNDS,
  ROLLOUT_BOUNDS, MAX_FLAG_LIST_ITEMS,
} from './bounds.mjs';

/**
 * Field rules used by the operation schemas. A rule is a frozen
 * `{ required, accepts }` pair: `accepts` is a pure predicate on a present,
 * non-null value.
 *
 * @typedef {{ required: boolean, accepts: (value: unknown) => boolean }} FieldRule
 */

/**
 * @param {(value: unknown) => boolean} accepts
 * @returns {FieldRule}
 */
export function requiredField(accepts) {
  return Object.freeze({ required: true, accepts });
}

/**
 * @param {(value: unknown) => boolean} accepts
 * @returns {FieldRule}
 */
export function optionalField(accepts) {
  return Object.freeze({ required: false, accepts });
}

/**
 * @param {readonly string[]} allowed
 * @returns {(value: unknown) => boolean}
 */
export function oneOf(allowed) {
  return (value) => isString(value) && allowed.includes(value);
}

/**
 * @param {number} min
 * @param {number} max
 * @returns {(value: unknown) => boolean}
 */
export function integerBetween(min, max) {
  return (value) => isIntegerBetween(value, min, max);
}

/**
 * Description: a string of at most 200 code points after NFC.
 * @param {unknown} value
 * @returns {boolean}
 */
export function isDescription(value) {
  return isString(value) && codePointCount(toNfc(value)) <= MAX_DESCRIPTION_LENGTH;
}

/**
 * Listing prefix: any string of at most 64 code points.
 * @param {unknown} value
 * @returns {boolean}
 */
export function isPrefix(value) {
  return isString(value) && codePointCount(value) <= MAX_PREFIX_LENGTH;
}

/**
 * Non empty list of scopes without duplicates.
 * @param {unknown} value
 * @returns {boolean}
 */
export function isScopeList(value) {
  if (!Array.isArray(value) || value.length === 0) return false;
  return value.every(oneOf(SCOPE_ORDER)) && !hasDuplicates(value);
}

/**
 * Flag list: at most 100 identifiers without duplicates.
 * @param {unknown} value
 * @returns {boolean}
 */
export function isIdentifierList(value) {
  if (!Array.isArray(value) || value.length > MAX_FLAG_LIST_ITEMS) return false;
  return value.every(isIdentifier) && !hasDuplicates(value);
}

/**
 * @param {unknown} value
 * @returns {boolean}
 */
export function isDecimalCursor(value) {
  return isString(value) && DECIMAL_CURSOR_PATTERN.test(value);
}

/** Ready-made rules shared by several schemas. */
export const FIELD = Object.freeze({
  org: requiredField(isIdentifier),
  actor: requiredField(isIdentifier),
  key: requiredField(isSettingKey),
  flag: requiredField(isSettingKey),
  type: requiredField(oneOf(TYPE_NAMES)),
  scope: requiredField(oneOf(SCOPE_ORDER)),
  value: requiredField(isRawValue),
  optionalRawValue: optionalField(isRawValue),
  optionalScopeId: optionalField(isIdentifier),
  optionalIdentifier: optionalField(isIdentifier),
  optionalKey: optionalField(isSettingKey),
  optionalScope: optionalField(oneOf(SCOPE_ORDER)),
  optionalScopes: optionalField(isScopeList),
  optionalConstraints: optionalField(isPlainObject),
  optionalDescription: optionalField(isDescription),
  optionalPrefix: optionalField(isPrefix),
  optionalBoolean: optionalField(isBoolean),
  optionalRevision: optionalField(integerBetween(0, MAX_EXPECTED_REVISION)),
  optionalLimit: optionalField(integerBetween(PAGE_LIMIT_BOUNDS.min, PAGE_LIMIT_BOUNDS.max)),
  optionalRollout: optionalField(integerBetween(ROLLOUT_BOUNDS.min, ROLLOUT_BOUNDS.max)),
  optionalIdList: optionalField(isIdentifierList),
  optionalDecimalCursor: optionalField(isDecimalCursor),
  requiredBoolean: requiredField(isBoolean),
  subject: requiredField(isIdentifier),
});
