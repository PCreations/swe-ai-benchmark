/**
 * Name criteria of the duplicate score (doc §5.7). At most one applies: the first true one of
 * `name`, `name_swapped`, `last_name_initial`, `last_name`.
 */
import { fold } from '../shared/text.mjs';

/**
 * @typedef {{ first: string, last: string }} FoldedName
 */

/**
 * Folds the first and last names of a contact.
 * @param {{ first_name: string, last_name: string }} contact
 * @returns {FoldedName}
 */
export function foldedNameOf(contact) {
  return { first: fold(contact.first_name), last: fold(contact.last_name) };
}

/** Name criteria are only evaluated when the four folded names are non-empty. */
function namesComparable(left, right) {
  return [left.first, left.last, right.first, right.last].every((part) => part !== '');
}

/**
 * The ordered name criteria, each a predicate on two folded names.
 * @type {readonly { code: string, matches: (a: FoldedName, b: FoldedName) => boolean }[]}
 */
const NAME_CRITERIA = Object.freeze([
  { code: 'name', matches: (a, b) => a.first === b.first && a.last === b.last },
  { code: 'name_swapped', matches: (a, b) => a.first === b.last && a.last === b.first },
  { code: 'last_name_initial', matches: (a, b) => a.last === b.last && a.first[0] === b.first[0] },
  { code: 'last_name', matches: (a, b) => a.last === b.last },
]);

/**
 * The single name criterion that applies to two contacts, if any.
 * @param {{ first_name: string, last_name: string }} left
 * @param {{ first_name: string, last_name: string }} right
 * @returns {string | null} the criterion code, or `null`
 */
export function nameCriterionOf(left, right) {
  const a = foldedNameOf(left);
  const b = foldedNameOf(right);
  if (!namesComparable(a, b)) {
    return null;
  }
  const criterion = NAME_CRITERIA.find((candidate) => candidate.matches(a, b));
  return criterion === undefined ? null : criterion.code;
}
