import { translationIn } from '../templates/template-version.mjs';

/**
 * Choice of the language of a rendering (§6.1).
 *
 * - requested and translated → that language, no fallback;
 * - requested but not translated → default language, fallback;
 * - nothing requested → default language, no fallback.
 */

/**
 * @param {TemplateVersion} version
 * @param {string|null|undefined} requested
 * @returns {{ locale: string, fallback: boolean }}
 */
export function chooseLocale(version, requested) {
  if (requested === undefined || requested === null) {
    return { locale: version.default_locale, fallback: false };
  }
  if (translationIn(version, requested) !== undefined) return { locale: requested, fallback: false };
  return { locale: version.default_locale, fallback: true };
}

/**
 * Requested language of a `send`: the argument, else the recipient's
 * preferred language, else none.
 * @param {string|undefined} argumentLocale
 * @param {string|null} preferredLocale
 * @returns {string|null}
 */
export function requestedSendLocale(argumentLocale, preferredLocale) {
  return argumentLocale ?? preferredLocale;
}
