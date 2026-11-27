/**
 * Phone normalisation `normPhone` to simplified E.164 (doc §4.2). The first failing rule gives
 * the `reason`.
 */
import { asciiDigitsOf, isAsciiDigit, trimFormatSpaces } from '../shared/whitespace.mjs';
import { nsnLengthAllowed, phoneCountryByCallingPrefix, phoneCountryOf } from './phone-countries.mjs';

/** Rejection reasons of `normPhone`. */
export const PHONE_REASONS = Object.freeze({
  EMPTY: 'empty',
  CHARACTERS: 'characters',
  LENGTH: 'length',
  LEADING_ZERO: 'leading_zero',
});

/** Separators allowed anywhere in a phone number. */
const PHONE_SEPARATORS = ' -.()';

/** Bounds of the international digits. */
const INTERNATIONAL_MIN_DIGITS = 8;
const INTERNATIONAL_MAX_DIGITS = 15;

/**
 * @typedef {object} PhoneOutcome
 * @property {boolean} valid
 * @property {string | null} value E.164 form `"+" + digits`
 * @property {string | null} reason rejection reason
 */

/**
 * @param {string} reason
 * @returns {PhoneOutcome}
 */
function rejectedPhone(reason) {
  return { valid: false, value: null, reason };
}

/**
 * @param {string} digits the digits following `+`
 * @returns {PhoneOutcome}
 */
function acceptedPhone(digits) {
  return { valid: true, value: `+${digits}`, reason: null };
}

/**
 * Rule 2: digits, separators, and `+` in first position only.
 * @param {string} text trimmed input
 * @returns {boolean}
 */
export function hasOnlyPhoneCharacters(text) {
  return [...text].every((character, index) =>
    isAsciiDigit(character) || PHONE_SEPARATORS.includes(character) || (character === '+' && index === 0));
}

/**
 * Rule 4: the international digits when the input is in international form, else `null`.
 * @param {string} text trimmed input
 * @param {string} digits all its digits
 * @returns {string | null}
 */
export function internationalDigitsOf(text, digits) {
  if (text.startsWith('+')) {
    return digits;
  }
  return digits.startsWith('00') ? digits.slice(2) : null;
}

/**
 * Checks a national significant number against a country's length range and leading zero.
 * @param {PhoneCountry} entry
 * @param {string} nsn
 * @returns {string | null} a rejection reason, or `null` when the number is acceptable
 */
function nsnRejection(entry, nsn) {
  if (!nsnLengthAllowed(entry, nsn)) {
    return PHONE_REASONS.LENGTH;
  }
  return nsn.startsWith('0') ? PHONE_REASONS.LEADING_ZERO : null;
}

/**
 * Rules 4.1 to 4.5: international form.
 * @param {string} intl digits after `+` or `00`
 * @returns {PhoneOutcome}
 */
export function normalizeInternationalPhone(intl) {
  if (intl.length < INTERNATIONAL_MIN_DIGITS || intl.length > INTERNATIONAL_MAX_DIGITS) {
    return rejectedPhone(PHONE_REASONS.LENGTH);
  }
  if (intl.startsWith('0')) {
    return rejectedPhone(PHONE_REASONS.LEADING_ZERO);
  }
  const entry = phoneCountryByCallingPrefix(intl);
  const reason = entry === null ? null : nsnRejection(entry, intl.slice(entry.callingCode.length));
  return reason === null ? acceptedPhone(intl) : rejectedPhone(reason);
}

/**
 * Rule 5: national form, interpreted with the given country.
 * @param {string} digits
 * @param {string} country an accepted country code
 * @returns {PhoneOutcome}
 */
export function normalizeNationalPhone(digits, country) {
  const entry = phoneCountryOf(country);
  const hasTrunk = entry.trunkPrefix !== null && digits.startsWith(entry.trunkPrefix);
  const nsn = hasTrunk ? digits.slice(entry.trunkPrefix.length) : digits;
  const reason = nsnRejection(entry, nsn);
  return reason === null ? acceptedPhone(entry.callingCode + nsn) : rejectedPhone(reason);
}

/**
 * Normalises a phone number.
 * @param {string} input
 * @param {string} country accepted country code used for national numbers
 * @returns {PhoneOutcome}
 */
export function normPhone(input, country) {
  const text = trimFormatSpaces(input.normalize('NFC'));
  if (text === '') {
    return rejectedPhone(PHONE_REASONS.EMPTY);
  }
  if (!hasOnlyPhoneCharacters(text)) {
    return rejectedPhone(PHONE_REASONS.CHARACTERS);
  }
  const digits = asciiDigitsOf(text);
  const intl = internationalDigitsOf(text, digits);
  return intl === null ? normalizeNationalPhone(digits, country) : normalizeInternationalPhone(intl);
}
