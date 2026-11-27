import { emptyOverrideSlots, listOverrides, writeOverride } from '../domain/definitions/override-slots.mjs';
import { cloneJson } from '../shared/json-value.mjs';

/**
 * JSON form of the overrides of one setting: a list of
 * `{ scope, scope_id, value }`, org first.
 */

/**
 * @param {OverrideSlots} slots
 * @returns {OverrideEntry[]}
 */
export function encodeOverrideSlots(slots) {
  return listOverrides(slots).map(cloneJson);
}

/**
 * @param {readonly OverrideEntry[]} entries
 * @returns {OverrideSlots}
 */
export function decodeOverrideSlots(entries) {
  return entries.reduce(
    (slots, entry) => writeOverride(slots, entry.scope, entry.scope_id, cloneJson(entry.value)),
    emptyOverrideSlots(),
  );
}
