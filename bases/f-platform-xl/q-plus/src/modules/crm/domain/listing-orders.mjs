/**
 * Total orders of the paginated listings (doc §5.16, §5.17). Comparators act on records, so the
 * key of a cursor element is always computed from its current values.
 */
import { compareCodePoints, compareNumbers, comparingBy, descending, thenComparing } from '../shared/ordering.mjs';
import { fold } from '../shared/text.mjs';

/** Sort orders of `crm.search_contacts`. */
export const CONTACT_SORTS = Object.freeze(['name', 'created', 'last_activity']);

/** Default sort of `crm.search_contacts`. */
export const DEFAULT_CONTACT_SORT = 'name';

/** Ascending `contact_id`, the tie-breaker of every contact order. */
const byContactId = comparingBy((contact) => contact.contact_id, compareCodePoints);

/** `name`: folded last name, folded first name, then id, all ascending. */
const byFoldedName = thenComparing(
  comparingBy((contact) => fold(contact.last_name), compareCodePoints),
  comparingBy((contact) => fold(contact.first_name), compareCodePoints),
  byContactId,
);

/** `created`: creation instant descending, then id ascending. */
const byCreationDescending = thenComparing(
  descending(comparingBy((contact) => contact.created_at, compareCodePoints)),
  byContactId,
);

/**
 * Compares two optional activity instants: set values first, most recent first, `null` last.
 * @param {string | null} left
 * @param {string | null} right
 * @returns {number}
 */
export function compareLastActivity(left, right) {
  if (left === null || right === null) {
    return compareNumbers(left === null ? 1 : 0, right === null ? 1 : 0);
  }
  return compareCodePoints(right, left);
}

/** `last_activity`: contacts with an activity first (most recent first), then id. */
const byLastActivity = thenComparing(
  comparingBy((contact) => contact.last_activity_at, compareLastActivity),
  byContactId,
);

/**
 * The comparator of a contact sort.
 * @param {string} sort one of {@link CONTACT_SORTS}
 * @returns {(a: ContactRecord, b: ContactRecord) => number}
 */
export function contactComparator(sort) {
  if (sort === 'created') {
    return byCreationDescending;
  }
  return sort === 'last_activity' ? byLastActivity : byFoldedName;
}

/**
 * Order of `crm.list_activities`: `occurred_at` descending, then sequence number descending
 * (numeric comparison).
 * @type {(a: ActivityRecord, b: ActivityRecord) => number}
 */
export const compareActivitiesForListing = thenComparing(
  descending(comparingBy((activity) => activity.occurred_at, compareCodePoints)),
  descending(comparingBy((activity) => activity.seq, compareNumbers)),
);
