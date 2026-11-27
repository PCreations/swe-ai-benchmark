import { parseTemplateText } from '../../template-language/template-parser.mjs';
import { LOCALES } from '../../catalog/vocabulary.mjs';

/**
 * Template version (§3.1): a number, a default language, one to six
 * translations (stored in canonical language order) and a creation
 * instant. Each translation keeps its NFC texts and their parsed form,
 * analysed once and reused by every rendering.
 *
 * @typedef {object} CompiledTranslation
 * @property {string} locale
 * @property {string} subject NFC template text
 * @property {string} body NFC template text
 * @property {readonly object[]} subjectNodes
 * @property {readonly object[]} bodyNodes
 *
 * @typedef {object} TemplateVersion
 * @property {number} version
 * @property {string} default_locale
 * @property {CompiledTranslation[]} translations
 * @property {string} created_at
 */

/**
 * @param {{ locale: string, subject: string, body: string }} translation NFC texts
 * @returns {CompiledTranslation}
 */
export function compileTranslation(translation) {
  return {
    locale: translation.locale,
    subject: translation.subject,
    body: translation.body,
    subjectNodes: parseTemplateText(translation.subject),
    bodyNodes: parseTemplateText(translation.body),
  };
}

/**
 * @param {{ version: number, defaultLocale: string, at: string,
 *   translations: readonly { locale: string, subject: string, body: string }[] }} input
 * @returns {TemplateVersion}
 */
export function createTemplateVersion(input) {
  const sorted = [...input.translations].sort((a, b) => LOCALES.rank(a.locale) - LOCALES.rank(b.locale));
  return {
    version: input.version,
    default_locale: input.defaultLocale,
    translations: sorted.map(compileTranslation),
    created_at: input.at,
  };
}

/**
 * Languages translated by a version, in canonical order.
 * @param {TemplateVersion} version
 * @returns {string[]}
 */
export function versionLocales(version) {
  return version.translations.map((translation) => translation.locale);
}

/**
 * @param {TemplateVersion} version
 * @param {string} locale
 * @returns {CompiledTranslation|undefined}
 */
export function translationIn(version, locale) {
  return version.translations.find((translation) => translation.locale === locale);
}
