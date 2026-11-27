import { profileOf } from './locale-profiles.mjs';

/**
 * Plural category of an integer (§5.2). With `n = |value|`:
 *
 * | language  | one        | many                              | other     |
 * |-----------|------------|-----------------------------------|-----------|
 * | en, de    | n = 1      | never                             | otherwise |
 * | fr, pt    | n ∈ {0, 1} | n ≠ 0, multiple of 10^6, not one  | otherwise |
 * | es, it    | n = 1      | n ≠ 0, multiple of 10^6           | otherwise |
 */

const MILLION = 1_000_000;

/**
 * @param {string} locale
 * @param {number} value integer
 * @returns {'one'|'many'|'other'}
 */
export function pluralCategory(locale, value) {
  const profile = profileOf(locale);
  const n = Math.abs(value);
  if (isOne(profile.oneRule, n)) return 'one';
  if (profile.hasMany && n !== 0 && n % MILLION === 0) return 'many';
  return 'other';
}

/**
 * @param {string} oneRule
 * @param {number} n
 * @returns {boolean}
 */
function isOne(oneRule, n) {
  return n === 1 || (oneRule === 'one-zero-or-one' && n === 0);
}

/**
 * Picks the form of a category, falling back to `other` when the form of
 * the computed category is absent.
 * @param {Readonly<Record<string, string>>} forms must hold `other`
 * @param {string} category
 * @returns {string}
 */
export function pickPluralForm(forms, category) {
  return Object.hasOwn(forms, category) ? forms[category] : forms.other;
}
