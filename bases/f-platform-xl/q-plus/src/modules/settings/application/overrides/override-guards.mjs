import { failedPrecondition, outOfRange } from '../../errors/settings-error.mjs';
import { ORG_SCOPE, definitionAllowsScope } from '../../domain/scopes.mjs';
import { confrontValue } from '../../domain/value-types/typed-values.mjs';

/**
 * Business guards of `settings.set` (§7.5, controls 3, 4, 6 and 7).
 */

/**
 * The level must be allowed by the definition, and a locked setting only
 * accepts org level overrides.
 * @param {Definition} definition
 * @param {string} scope
 */
export function assertScopeWritable(definition, scope) {
  if (!definitionAllowsScope(definition, scope)) {
    throw failedPrecondition(`scope ${scope} is not allowed for ${definition.key}`);
  }
  if (definition.locked && scope !== ORG_SCOPE) {
    throw failedPrecondition(`${definition.key} is locked`);
  }
}

/**
 * Confronts the value to the type (FAILED_PRECONDITION) then to the
 * constraints (OUT_OF_RANGE).
 * @param {Definition} definition
 * @param {unknown} raw
 * @returns {unknown} the normalised value
 */
export function acceptedOverrideValue(definition, raw) {
  const outcome = confrontValue(definition.type, raw, definition.constraints);
  if (!outcome.matchesType) throw failedPrecondition(`value is not a ${definition.type}`);
  if (!outcome.satisfies) throw outOfRange('value violates the constraints');
  return outcome.value;
}
