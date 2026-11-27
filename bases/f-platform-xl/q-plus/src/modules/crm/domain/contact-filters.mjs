/**
 * Cumulative filters of `crm.search_contacts` (doc §5.17). Every provided filter must match.
 */
import { compileContactQuery } from './search-query.mjs';

/** Status filter values. */
export const STATUS_FILTERS = Object.freeze(['active', 'merged', 'any']);

/** Status filter used when none is given. */
export const DEFAULT_STATUS_FILTER = 'active';

/**
 * @typedef {(contact: ContactRecord) => boolean} ContactPredicate
 *
 * @typedef {object} ContactCriteria
 * @property {string} [query] normalised query
 * @property {string} [company_id]
 * @property {string} [tag] normalised tag
 * @property {string} status `active`, `merged` or `any`
 * @property {boolean} [has_email]
 * @property {boolean} [has_phone]
 */

/**
 * @param {string} status
 * @returns {ContactPredicate}
 */
export function statusPredicate(status) {
  return (contact) => status === 'any' || contact.status === status;
}

/**
 * @param {'email' | 'phone'} field
 * @param {boolean} expected whether the field must be set
 * @returns {ContactPredicate}
 */
export function presencePredicate(field, expected) {
  return (contact) => (contact[field] !== null) === expected;
}

/** Builds the optional predicates whose criterion is provided. */
function optionalPredicates(criteria) {
  const predicates = [];
  if (criteria.query !== undefined) {
    predicates.push(compileContactQuery(criteria.query));
  }
  if (criteria.company_id !== undefined) {
    predicates.push((contact) => contact.company_id === criteria.company_id);
  }
  if (criteria.tag !== undefined) {
    predicates.push((contact) => contact.tags.includes(criteria.tag));
  }
  if (criteria.has_email !== undefined) {
    predicates.push(presencePredicate('email', criteria.has_email));
  }
  if (criteria.has_phone !== undefined) {
    predicates.push(presencePredicate('phone', criteria.has_phone));
  }
  return predicates;
}

/**
 * Compiles the criteria into one predicate (logical AND). Throws INVALID_ARGUMENT for a name
 * query without tokens.
 * @param {ContactCriteria} criteria
 * @returns {ContactPredicate}
 */
export function compileContactFilter(criteria) {
  const predicates = [statusPredicate(criteria.status), ...optionalPredicates(criteria)];
  return (contact) => predicates.every((predicate) => predicate(contact));
}
