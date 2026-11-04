import { valueSatisfies } from '../value-types/typed-values.mjs';
import { definitionAllowsScope } from '../scopes.mjs';
import { listOverrides } from './override-slots.mjs';

/**
 * Coherence of a definition with its own default and with the overrides
 * already stored (§7.2, control 5). Overrides neutralised by the lock count
 * as well.
 */

/**
 * @param {Definition} definition
 * @returns {boolean}
 */
export function defaultIsCoherent(definition) {
  return valueSatisfies(definition.type, definition.default, definition.constraints);
}

/**
 * @param {Definition} definition
 * @param {OverrideSlots} slots
 * @returns {boolean}
 */
export function overridesAreCoherent(definition, slots) {
  return listOverrides(slots).every((entry) => (
    definitionAllowsScope(definition, entry.scope)
    && valueSatisfies(definition.type, entry.value, definition.constraints)
  ));
}

/**
 * @param {Definition} definition
 * @param {OverrideSlots} slots
 * @returns {boolean}
 */
export function definitionIsCoherent(definition, slots) {
  return defaultIsCoherent(definition) && overridesAreCoherent(definition, slots);
}
