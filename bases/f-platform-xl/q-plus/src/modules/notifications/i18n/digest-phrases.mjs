import { pluralCategory, pickPluralForm } from './plural-rules.mjs';
import { formatInteger } from './number-format.mjs';

/**
 * Subject of a digest (§6.4): a phrase chosen by the plural category of
 * the count, `#` replaced by the formatted count. Languages without `many`
 * fall back to `other`.
 */
export const DIGEST_SUBJECT_FORMS = Object.freeze({
  fr: Object.freeze({ one: '# nouvelle notification', many: '# de nouvelles notifications', other: '# nouvelles notifications' }),
  en: Object.freeze({ one: '# new notification', other: '# new notifications' }),
  de: Object.freeze({ one: '# neue Benachrichtigung', other: '# neue Benachrichtigungen' }),
  es: Object.freeze({ one: '# notificación nueva', many: '# de notificaciones nuevas', other: '# notificaciones nuevas' }),
  it: Object.freeze({ one: '# nuova notifica', many: '# di nuove notifiche', other: '# nuove notifiche' }),
  pt: Object.freeze({ one: '# nova notificação', many: '# de novas notificações', other: '# novas notificações' }),
});

/**
 * Replaces every `#` of a plural form by the formatted number.
 * @param {string} form
 * @param {string} formattedNumber
 * @returns {string}
 */
export function fillPluralForm(form, formattedNumber) {
  return form.split('#').join(formattedNumber);
}

/**
 * @param {string} locale
 * @param {number} count
 * @returns {string}
 */
export function digestSubject(locale, count) {
  const form = pickPluralForm(DIGEST_SUBJECT_FORMS[locale], pluralCategory(locale, count));
  return fillPluralForm(form, formatInteger(locale, count));
}
