import { isIntegerBetween, isMatchingString, isPlainObject } from '../shared/guards.mjs';
import {
  DEFINITION_ID_PATTERN,
  EMPLOYEE_ID_PATTERN,
  INVENTORY_ID_PATTERN,
  LOCATION_PATTERN,
  ORG_PATTERN,
  REPORT_CURSOR_PATTERN,
  RUN_CURSOR_PATTERN,
} from './patterns.mjs';
import { isAbsoluteInstant } from './temporal-types.mjs';

/** Argument types. A type is `{ name, accepts(value), normalize?(value) }`. */

/** @returns {{ name: string, accepts: (value: unknown) => boolean }} */
export function patternType(name, pattern) {
  return Object.freeze({ name, accepts: (value) => isMatchingString(value, pattern) });
}

/** @returns {{ name: string, accepts: (value: unknown) => boolean }} */
export function integerType(min, max) {
  return Object.freeze({ name: `integer ${min}..${max}`, accepts: (value) => isIntegerBetween(value, min, max) });
}

/** @returns {{ name: string, values: readonly string[], accepts: (value: unknown) => boolean }} */
export function enumType(values) {
  return Object.freeze({ name: values.join('|'), values, accepts: (value) => values.includes(value) });
}

/** Normalizes an emplacement: ASCII lowercase letters become uppercase. */
export function normalizeLocation(location) {
  return location.replace(/[a-z]/g, (letter) => String.fromCharCode(letter.charCodeAt(0) - 32));
}

export const ORG_TYPE = patternType('org', ORG_PATTERN);
export const INVENTORY_ID_TYPE = patternType('inventory id', INVENTORY_ID_PATTERN);
export const EMPLOYEE_ID_TYPE = patternType('employee id', EMPLOYEE_ID_PATTERN);
export const DEFINITION_ID_TYPE = patternType('definition id', DEFINITION_ID_PATTERN);
export const REPORT_CURSOR_TYPE = patternType('report cursor', REPORT_CURSOR_PATTERN);
export const RUN_CURSOR_TYPE = patternType('run cursor', RUN_CURSOR_PATTERN);
export const LIMIT_TYPE = integerType(1, 100);
export const FORMAT_TYPE = enumType(['json', 'csv']);

export const LOCATION_TYPE = Object.freeze({
  name: 'location',
  accepts: (value) => isMatchingString(value, LOCATION_PATTERN),
  normalize: normalizeLocation,
});

export const BOOLEAN_TYPE = Object.freeze({
  name: 'boolean',
  accepts: (value) => typeof value === 'boolean',
});

export const INSTANT_TYPE = Object.freeze({ name: 'instant', accepts: isAbsoluteInstant });

export const STRING_TYPE = Object.freeze({ name: 'string', accepts: (value) => typeof value === 'string' });

export const OBJECT_TYPE = Object.freeze({ name: 'object', accepts: isPlainObject });
