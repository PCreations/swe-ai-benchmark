import { hasOwn, isPlainObject } from '../shared/guards.mjs';
import { requireArgument } from '../shared/reports-error.mjs';

/**
 * Generic shape validation (doc §2.2). Throws INVALID_ARGUMENT on the first
 * violation; checks are pure and have no effect.
 */

/**
 * Validates one field value against its spec.
 * @returns {{ present: boolean, value: unknown }}
 */
export function readField(spec, source) {
  if (!hasOwn(source, spec.name)) {
    requireArgument(!spec.required);
    return { present: false, value: spec.defaultValue };
  }
  const value = source[spec.name];
  if (value === null) {
    requireArgument(spec.nullable);
    return { present: true, value: null };
  }
  requireArgument(spec.type.accepts(value));
  return { present: true, value };
}

/**
 * Validates a JSON object against field specs: no unknown field, required
 * fields present, every present value well typed.
 *
 * @returns {{ values: Record<string, unknown>, present: Set<string> }}
 *   values with defaults applied (null when absent without default)
 */
export function validateObject(source, specs) {
  requireArgument(isPlainObject(source));
  const known = new Set(specs.map((spec) => spec.name));
  for (const key of Object.keys(source)) requireArgument(known.has(key));
  const values = {};
  const present = new Set();
  for (const spec of specs) {
    const field = readField(spec, source);
    values[spec.name] = field.value;
    if (field.present) present.add(spec.name);
  }
  return { values, present };
}
