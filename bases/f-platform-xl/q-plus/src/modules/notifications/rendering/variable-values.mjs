import { failedPrecondition } from '../errors/notification-error.mjs';

/**
 * Typed access to the `vars` of a rendering (§5.1). A missing variable or a
 * value of the wrong type is a rendering error (`FAILED_PRECONDITION`).
 */

/**
 * @param {Readonly<Record<string, string|number>>} vars
 * @param {string} name
 * @returns {string|number}
 */
export function variableValue(vars, name) {
  if (!Object.hasOwn(vars, name)) throw failedPrecondition(`missing variable ${name}`);
  return vars[name];
}

/**
 * @param {string|number} value
 * @param {string} name
 * @returns {string}
 */
export function expectText(value, name) {
  if (typeof value !== 'string') throw failedPrecondition(`${name} must be a string`);
  return value;
}

/**
 * @param {string|number} value
 * @param {string} name
 * @returns {number}
 */
export function expectInteger(value, name) {
  if (typeof value !== 'number') throw failedPrecondition(`${name} must be an integer`);
  return value;
}
