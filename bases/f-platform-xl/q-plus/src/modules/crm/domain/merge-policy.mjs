/**
 * Field conservation rules of `crm.merge_contacts` (doc §5.10). Pure functions of the two
 * contacts before the merge.
 */
import { compareCodePoints } from '../shared/ordering.mjs';
import { unionTagLists } from '../normalization/tags.mjs';

/** Fields the caller may ask to take from the secondary contact. */
export const MERGE_PREFERABLE_FIELDS = Object.freeze(['first_name', 'last_name', 'email', 'phone', 'company_id']);

/**
 * Chooses the contact a preferable field is taken from. Absent from `prefer`: the primary when
 * its value is not `null`, else the secondary. Present: the secondary when its value is not
 * `null`, else the primary.
 * @param {string} field one of {@link MERGE_PREFERABLE_FIELDS}
 * @param {ContactRecord} primary
 * @param {ContactRecord} secondary
 * @param {ReadonlySet<string>} preferred
 * @returns {ContactRecord}
 */
export function mergeSourceOf(field, primary, secondary, preferred) {
  const [first, second] = preferred.has(field) ? [secondary, primary] : [primary, secondary];
  return first[field] !== null ? first : second;
}

/**
 * Country after the merge: the one of the contact the retained phone comes from, or the
 * primary's when no phone is retained.
 * @param {ContactRecord} primary
 * @param {ContactRecord} secondary
 * @param {ReadonlySet<string>} preferred
 * @returns {string}
 */
export function mergedCountry(primary, secondary, preferred) {
  const phoneSource = mergeSourceOf('phone', primary, secondary, preferred);
  return phoneSource.phone !== null ? phoneSource.country : primary.country;
}

/** The older of two creation instants. */
function earliestInstant(left, right) {
  return compareCodePoints(left, right) <= 0 ? left : right;
}

/**
 * Computes the new values of the primary contact.
 * @param {ContactRecord} primary
 * @param {ContactRecord} secondary
 * @param {string[]} prefer the `prefer` argument (repeats count once)
 * @param {string} at
 * @returns {Partial<ContactRecord>} the fields to assign to the primary
 */
export function mergedPrimaryFields(primary, secondary, prefer, at) {
  const preferred = new Set(prefer);
  const fields = {};
  for (const field of MERGE_PREFERABLE_FIELDS) {
    fields[field] = mergeSourceOf(field, primary, secondary, preferred)[field];
  }
  return {
    ...fields,
    country: mergedCountry(primary, secondary, preferred),
    tags: unionTagLists(primary.tags, secondary.tags),
    created_at: earliestInstant(primary.created_at, secondary.created_at),
    last_activity_at: at,
    updated_at: at,
  };
}
