/**
 * Per-language formatting profile (§5.2 to §5.5). Everything the module
 * needs to format numbers, amounts, dates and plurals is defined here, and
 * nothing is delegated to `Intl`.
 *
 * @typedef {object} LocaleProfile
 * @property {string} groupSeparator thousands separator
 * @property {number} groupingThreshold minimum number of digits before grouping
 * @property {'one-zero-or-one'|'one-is-one'} oneRule how `one` is decided
 * @property {boolean} hasMany whether multiples of one million are `many`
 * @property {'prefix'|'suffix'} currencyPosition position of the euro sign
 */

/** Narrow no-break space U+202F, the French thousands separator. */
export const NARROW_NO_BREAK_SPACE = ' ';

/** No-break space U+00A0, placed before a suffixed euro sign. */
export const NO_BREAK_SPACE = ' ';

/** @type {Readonly<Record<string, LocaleProfile>>} */
export const LOCALE_PROFILES = Object.freeze({
  fr: Object.freeze({ groupSeparator: NARROW_NO_BREAK_SPACE, groupingThreshold: 4, oneRule: 'one-zero-or-one', hasMany: true, currencyPosition: 'suffix' }),
  en: Object.freeze({ groupSeparator: ',', groupingThreshold: 4, oneRule: 'one-is-one', hasMany: false, currencyPosition: 'prefix' }),
  de: Object.freeze({ groupSeparator: '.', groupingThreshold: 4, oneRule: 'one-is-one', hasMany: false, currencyPosition: 'suffix' }),
  es: Object.freeze({ groupSeparator: '.', groupingThreshold: 5, oneRule: 'one-is-one', hasMany: true, currencyPosition: 'suffix' }),
  it: Object.freeze({ groupSeparator: '.', groupingThreshold: 4, oneRule: 'one-is-one', hasMany: true, currencyPosition: 'suffix' }),
  pt: Object.freeze({ groupSeparator: '.', groupingThreshold: 4, oneRule: 'one-zero-or-one', hasMany: true, currencyPosition: 'suffix' }),
});

/**
 * @param {string} locale
 * @returns {LocaleProfile}
 */
export function profileOf(locale) {
  const profile = LOCALE_PROFILES[locale];
  if (profile === undefined) throw new TypeError(`unsupported locale ${locale}`);
  return profile;
}
