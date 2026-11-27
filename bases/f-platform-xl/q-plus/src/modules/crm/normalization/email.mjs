/**
 * E-mail normalisation `normEmail` (doc §4.1). The first failing rule gives the `reason`.
 */
import { codePointLength } from '../shared/ordering.mjs';
import { lowerAscii, trimFormatSpaces } from '../shared/whitespace.mjs';
import { isValidDomainName } from './domain.mjs';
import { deriveEmailKey } from './email-key.mjs';

/** Rejection reasons of `normEmail`, in rule order. */
export const EMAIL_REASONS = Object.freeze({
  EMPTY: 'empty',
  LENGTH: 'length',
  AT_SIGN: 'at_sign',
  LOCAL_PART: 'local_part',
  DOMAIN: 'domain',
});

/** Maximum length of an address, in code points. */
const EMAIL_MAX_CODE_POINTS = 254;

/** Local part: 1 to 64 characters of the documented ASCII set. */
const LOCAL_PART_SHAPE = /^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}$/;

/**
 * @typedef {object} EmailOutcome
 * @property {boolean} valid
 * @property {string | null} value normalised address
 * @property {string | null} key duplicate key
 * @property {string | null} reason rejection reason
 */

/** Builds the outcome of a rejected address. */
function rejectedEmail(reason) {
  return { valid: false, value: null, key: null, reason };
}

/**
 * Validates a local part: allowed characters, no dot at either end, no `..`.
 * @param {string} local
 * @returns {boolean}
 */
export function isValidLocalPart(local) {
  const dotsWellPlaced = !local.startsWith('.') && !local.endsWith('.') && !local.includes('..');
  return LOCAL_PART_SHAPE.test(local) && dotsWellPlaced;
}

/**
 * Splits the trimmed address into exactly two pieces around a single `@`.
 * @param {string} address
 * @returns {[string, string] | null} `null` when the address does not have exactly one `@`
 */
function splitOnSingleAtSign(address) {
  const pieces = address.split('@');
  return pieces.length === 2 ? [pieces[0], pieces[1]] : null;
}

/**
 * Builds the outcome of an accepted address.
 * @param {string} local raw local part
 * @param {string} domain lowercased domain
 * @returns {EmailOutcome}
 */
function acceptedEmail(local, domain) {
  const normalizedLocal = lowerAscii(local);
  return {
    valid: true,
    value: `${normalizedLocal}@${domain}`,
    key: deriveEmailKey(normalizedLocal, domain),
    reason: null,
  };
}

/**
 * Normalises an e-mail address.
 * @param {string} input
 * @returns {EmailOutcome}
 */
export function normEmail(input) {
  const address = trimFormatSpaces(input.normalize('NFC'));
  if (address === '') {
    return rejectedEmail(EMAIL_REASONS.EMPTY);
  }
  if (codePointLength(address) > EMAIL_MAX_CODE_POINTS) {
    return rejectedEmail(EMAIL_REASONS.LENGTH);
  }
  const pieces = splitOnSingleAtSign(address);
  if (pieces === null) {
    return rejectedEmail(EMAIL_REASONS.AT_SIGN);
  }
  if (!isValidLocalPart(pieces[0])) {
    return rejectedEmail(EMAIL_REASONS.LOCAL_PART);
  }
  const domain = lowerAscii(pieces[1]);
  if (!isValidDomainName(domain)) {
    return rejectedEmail(EMAIL_REASONS.DOMAIN);
  }
  return acceptedEmail(pieces[0], domain);
}
