import { failedPrecondition } from '../errors/notification-error.mjs';
import { nfc } from '../shared/text-units.mjs';
import { formatInteger } from '../i18n/number-format.mjs';
import { formatMoney } from '../i18n/money-format.mjs';
import { parseCalendarDate } from '../i18n/calendar-date.mjs';
import { formatLongDate } from '../i18n/date-format.mjs';
import { pluralCategory, pickPluralForm } from '../i18n/plural-rules.mjs';
import { fillPluralForm } from '../i18n/digest-phrases.mjs';
import { expectText, expectInteger } from './variable-values.mjs';

/**
 * Filters of the template language (§5.1 table). Each filter takes the raw
 * variable value, its name (for diagnostics), the language and the filter
 * node, and returns the rendered text.
 *
 * @typedef {(value: string|number, name: string, locale: string, filter: object) => string} FilterFunction
 */

/**
 * No filter: NFC string, or plain decimal integer.
 * @type {FilterFunction}
 */
function renderPlain(value) {
  return typeof value === 'string' ? nfc(value) : String(value);
}

/** @type {FilterFunction} */
function renderUpper(value, name) {
  return nfc(expectText(value, name)).toUpperCase();
}

/** @type {FilterFunction} */
function renderLower(value, name) {
  return nfc(expectText(value, name)).toLowerCase();
}

/** @type {FilterFunction} */
function renderNumber(value, name, locale) {
  return formatInteger(locale, expectInteger(value, name));
}

/** @type {FilterFunction} */
function renderMoney(value, name, locale) {
  return formatMoney(locale, expectInteger(value, name));
}

/** @type {FilterFunction} */
function renderDate(value, name, locale) {
  const date = parseCalendarDate(expectText(value, name));
  if (date === undefined) throw failedPrecondition(`${name} is not a valid date`);
  return formatLongDate(locale, date);
}

/** @type {FilterFunction} */
function renderPlural(value, name, locale, filter) {
  const count = expectInteger(value, name);
  const form = pickPluralForm(filter.forms, pluralCategory(locale, count));
  return fillPluralForm(form, formatInteger(locale, count));
}

/** Filter functions by filter kind. */
export const FILTER_FUNCTIONS = Object.freeze({
  plain: renderPlain,
  upper: renderUpper,
  lower: renderLower,
  number: renderNumber,
  money: renderMoney,
  date: renderDate,
  plural: renderPlural,
});
