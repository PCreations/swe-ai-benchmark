/**
 * The `query` filter of `crm.search_contacts` (doc §5.17): three modes, the first applicable
 * wins — e-mail, phone, name.
 */
import { CRM_ERROR_CODES, ensureCrm } from '../shared/errors.mjs';
import { foldTokens } from '../shared/text.mjs';
import { asciiDigitsOf, lowerAscii } from '../shared/whitespace.mjs';

/** Query modes. */
export const QUERY_MODES = Object.freeze({ EMAIL: 'email', PHONE: 'phone', NAME: 'name' });

/** Characters allowed in a phone query. */
const PHONE_QUERY_SHAPE = /^[0-9 +.()-]*$/;

/** Minimum number of digits of a phone query. */
const PHONE_QUERY_MIN_DIGITS = 4;

/**
 * @typedef {(contact: ContactRecord) => boolean} ContactPredicate
 */

/** Tells whether a normalised query is a phone query. */
export function isPhoneQuery(query) {
  return PHONE_QUERY_SHAPE.test(query) && asciiDigitsOf(query).length >= PHONE_QUERY_MIN_DIGITS;
}

/**
 * Determines the mode of a normalised query.
 * @param {string} query
 * @returns {string}
 */
export function queryModeOf(query) {
  if (query.includes('@')) {
    return QUERY_MODES.EMAIL;
  }
  return isPhoneQuery(query) ? QUERY_MODES.PHONE : QUERY_MODES.NAME;
}

/**
 * E-mail mode: the stored address contains the ASCII-lowercased query.
 * @param {string} query
 * @returns {ContactPredicate}
 */
export function emailQueryPredicate(query) {
  const needle = lowerAscii(query);
  return (contact) => contact.email !== null && contact.email.includes(needle);
}

/**
 * Phone mode: the stored number without `+` contains the digits of the query (no national
 * prefix conversion).
 * @param {string} query
 * @returns {ContactPredicate}
 */
export function phoneQueryPredicate(query) {
  const needle = asciiDigitsOf(query);
  return (contact) => contact.phone !== null && contact.phone.slice(1).includes(needle);
}

/**
 * Name mode: every query token prefixes some token of the folded first or last name. A query
 * without tokens is an INVALID_ARGUMENT.
 * @param {string} query
 * @returns {ContactPredicate}
 */
export function nameQueryPredicate(query) {
  const queryTokens = foldTokens(query);
  ensureCrm(queryTokens.length > 0, CRM_ERROR_CODES.INVALID_ARGUMENT);
  return (contact) => {
    const nameTokens = [...foldTokens(contact.first_name), ...foldTokens(contact.last_name)];
    return queryTokens.every((token) => nameTokens.some((nameToken) => nameToken.startsWith(token)));
  };
}

/**
 * Compiles a normalised query into a contact predicate.
 * @param {string} query `normText(query)`
 * @returns {ContactPredicate}
 */
export function compileContactQuery(query) {
  const mode = queryModeOf(query);
  if (mode === QUERY_MODES.EMAIL) {
    return emailQueryPredicate(query);
  }
  return mode === QUERY_MODES.PHONE ? phoneQueryPredicate(query) : nameQueryPredicate(query);
}
