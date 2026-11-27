import { invalidArgument } from '../../errors/settings-error.mjs';
import { toNfc } from '../../shared/unicode-text.mjs';
import { normalizeConstraintsFor, confrontValue } from '../../domain/value-types/typed-values.mjs';

/**
 * Argument level checks of `define` and `redefine` that can be decided on
 * the arguments alone (§7.1 and §7.2, control 1): all of them answer
 * `INVALID_ARGUMENT`.
 */

/**
 * Normalises the `constraints` argument for `type`; omitted constraints
 * yield the defaults of the type.
 * @param {string} type
 * @param {unknown} raw
 * @returns {object}
 */
export function constraintsArgument(type, raw) {
  const constraints = normalizeConstraintsFor(type, raw);
  if (constraints === undefined) throw invalidArgument(`invalid constraints for ${type}`);
  return constraints;
}

/**
 * Confronts the `default` argument to `type` and, when known, to the
 * constraints.
 * @param {string} type
 * @param {unknown} raw
 * @param {object|undefined} constraints `undefined` to skip the constraint check
 * @returns {unknown} the normalised default
 */
export function defaultArgument(type, raw, constraints) {
  const outcome = confrontValue(type, raw, constraints ?? {});
  if (!outcome.matchesType) throw invalidArgument(`default does not have type ${type}`);
  if (constraints !== undefined && !outcome.satisfies) {
    throw invalidArgument('default violates the constraints');
  }
  return outcome.value;
}

/**
 * NFC form of an optional description.
 * @param {string|undefined} raw
 * @returns {string|undefined}
 */
export function descriptionArgument(raw) {
  return raw === undefined ? undefined : toNfc(raw);
}
