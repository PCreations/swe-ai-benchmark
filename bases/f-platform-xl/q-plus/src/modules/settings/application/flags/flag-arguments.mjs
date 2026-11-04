import { invalidArgument } from '../../errors/settings-error.mjs';
import { toNfc } from '../../shared/unicode-text.mjs';
import { listsAreDisjoint, MUTABLE_FLAG_FIELDS } from '../../domain/flags/flag.mjs';

/**
 * Argument helpers of `define_flag` and `update_flag`.
 */

/**
 * Extracts the provided mutable fields, description in NFC.
 * @param {Record<string, any>} args validated arguments
 * @returns {FlagChanges}
 */
export function flagChangesFrom(args) {
  const changes = {};
  for (const field of MUTABLE_FLAG_FIELDS) {
    if (args[field] !== undefined) changes[field] = args[field];
  }
  if (changes.description !== undefined) changes.description = toNfc(changes.description);
  return changes;
}

/**
 * When both `allow` and `deny` are provided they must be disjoint
 * (INVALID_ARGUMENT, decided on the arguments alone).
 * @param {FlagChanges} changes
 */
export function assertProvidedListsDisjoint(changes) {
  if (changes.allow === undefined || changes.deny === undefined) return;
  if (!listsAreDisjoint(changes.allow, changes.deny)) {
    throw invalidArgument('a subject cannot be both allowed and denied');
  }
}
