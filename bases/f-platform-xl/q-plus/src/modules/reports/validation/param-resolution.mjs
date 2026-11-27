import { failOutOfRange } from '../shared/reports-error.mjs';
import { resolveTemporalValue } from '../time/relative-values.mjs';

/** Resolution of validated report parameters (doc §2.4, §2.8, §2.9 step 2). */

/**
 * Resolves one parameter value: relative temporal values are resolved with
 * `at`; normalizable types (locations) are normalized.
 */
export function resolveParamValue(spec, value, at) {
  if (value === null) return null;
  if (spec.type.temporalKind !== undefined) {
    const resolved = resolveTemporalValue(value, spec.type.temporalKind, at);
    if (!resolved.inRange) failOutOfRange();
    return resolved.value;
  }
  if (spec.type.normalize !== undefined) return spec.type.normalize(value);
  return value;
}

/**
 * Builds the resolved `params` object of a report: every parameter present,
 * defaults applied, relative values resolved, locations normalized.
 * Throws OUT_OF_RANGE when a relative value resolves outside 2000–2099.
 *
 * @param {Record<string, unknown>} values validated values, defaults applied
 */
export function resolveParams(specs, values, at) {
  const params = {};
  for (const spec of specs) params[spec.name] = resolveParamValue(spec, values[spec.name], at);
  return params;
}
