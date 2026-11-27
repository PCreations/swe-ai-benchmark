import { codePointLength, nfc } from '../shared/text-units.mjs';
import { tryParseTemplateText } from '../template-language/template-parser.mjs';
import { LOCALES } from '../catalog/vocabulary.mjs';
import { mandatory, objectOf } from './argument-shape.mjs';
import { LIMITS } from './lexical-rules.mjs';

/**
 * Shape of `translations[i]` of `upsert_template` (§7.1): `{ locale,
 * subject, body }`; after NFC the subject has 0 to 200 code points and the
 * body 1 to 2 000, and both are valid template texts (§4).
 */

/**
 * Builds a predicate on a template text with a length range after NFC.
 * @param {number} min
 * @param {number} max
 * @returns {(value: unknown) => boolean}
 */
export function templateTextBetween(min, max) {
  return (value) => {
    if (typeof value !== 'string') return false;
    const normalized = nfc(value);
    const length = codePointLength(normalized);
    return length >= min && length <= max && tryParseTemplateText(normalized) !== undefined;
  };
}

/** Shape of one translation. */
export const TRANSLATION_SHAPE = Object.freeze({
  locale: mandatory(LOCALES.has),
  subject: mandatory(templateTextBetween(0, LIMITS.maxSubject)),
  body: mandatory(templateTextBetween(LIMITS.minBody, LIMITS.maxBody)),
});

/**
 * @param {unknown} value
 * @returns {boolean}
 */
export function isTranslationList(value) {
  if (!Array.isArray(value)) return false;
  if (value.length < LIMITS.minTranslations || value.length > LIMITS.maxTranslations) return false;
  return value.every(objectOf(TRANSLATION_SHAPE));
}
