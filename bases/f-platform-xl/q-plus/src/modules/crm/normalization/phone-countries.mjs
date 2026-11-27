/**
 * The table of known countries (doc §4.2). It is also the list of accepted `country` arguments.
 */

/**
 * @typedef {object} PhoneCountry
 * @property {string} country ISO code used as argument
 * @property {string} callingCode international calling code, digits only
 * @property {string | null} trunkPrefix national ("trunk") prefix, or `null` when there is none
 * @property {number} minNsnLength shortest national significant number
 * @property {number} maxNsnLength longest national significant number
 */

/** @type {readonly PhoneCountry[]} */
export const PHONE_COUNTRIES = Object.freeze([
  Object.freeze({ country: 'BE', callingCode: '32', trunkPrefix: '0', minNsnLength: 8, maxNsnLength: 9 }),
  Object.freeze({ country: 'CH', callingCode: '41', trunkPrefix: '0', minNsnLength: 9, maxNsnLength: 9 }),
  Object.freeze({ country: 'DE', callingCode: '49', trunkPrefix: '0', minNsnLength: 6, maxNsnLength: 13 }),
  Object.freeze({ country: 'ES', callingCode: '34', trunkPrefix: null, minNsnLength: 9, maxNsnLength: 9 }),
  Object.freeze({ country: 'FR', callingCode: '33', trunkPrefix: '0', minNsnLength: 9, maxNsnLength: 9 }),
  Object.freeze({ country: 'GB', callingCode: '44', trunkPrefix: '0', minNsnLength: 9, maxNsnLength: 10 }),
  Object.freeze({ country: 'LU', callingCode: '352', trunkPrefix: null, minNsnLength: 6, maxNsnLength: 11 }),
  Object.freeze({ country: 'US', callingCode: '1', trunkPrefix: '1', minNsnLength: 10, maxNsnLength: 10 }),
]);

/** Accepted values of the `country` argument. */
export const COUNTRY_CODES = Object.freeze(PHONE_COUNTRIES.map((entry) => entry.country));

/** Country used when the caller gives none. */
export const DEFAULT_COUNTRY = 'FR';

/**
 * Looks up a country of the table.
 * @param {string} country an element of {@link COUNTRY_CODES}
 * @returns {PhoneCountry}
 */
export function phoneCountryOf(country) {
  return PHONE_COUNTRIES.find((entry) => entry.country === country);
}

/**
 * Finds the country whose calling code prefixes the given international digits. Calling codes
 * share no prefix, so at most one matches.
 * @param {string} internationalDigits
 * @returns {PhoneCountry | null}
 */
export function phoneCountryByCallingPrefix(internationalDigits) {
  return PHONE_COUNTRIES.find((entry) => internationalDigits.startsWith(entry.callingCode)) ?? null;
}

/** Tells whether a national significant number has an allowed length for a country. */
export function nsnLengthAllowed(entry, nsn) {
  return nsn.length >= entry.minNsnLength && nsn.length <= entry.maxNsnLength;
}
