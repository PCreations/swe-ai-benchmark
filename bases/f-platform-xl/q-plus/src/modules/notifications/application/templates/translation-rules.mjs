import { invalidArgument } from '../../errors/notification-error.mjs';
import { nfc } from '../../shared/text-units.mjs';

/**
 * Argument level rules of `upsert_template` beyond the shape (§7.1,
 * control 1): no language twice, and the default language among the
 * translated ones. Both answer `INVALID_ARGUMENT`.
 */

/**
 * @param {readonly { locale: string }[]} translations
 * @param {string} defaultLocale
 */
export function assertTranslationSet(translations, defaultLocale) {
  const locales = translations.map((translation) => translation.locale);
  if (new Set(locales).size !== locales.length) throw invalidArgument('duplicate translation locale');
  if (!locales.includes(defaultLocale)) throw invalidArgument('default_locale is not translated');
}

/**
 * NFC copies of the translations.
 * @param {readonly { locale: string, subject: string, body: string }[]} translations
 * @returns {{ locale: string, subject: string, body: string }[]}
 */
export function normalizeTranslations(translations) {
  return translations.map((translation) => ({
    locale: translation.locale,
    subject: nfc(translation.subject),
    body: nfc(translation.body),
  }));
}
