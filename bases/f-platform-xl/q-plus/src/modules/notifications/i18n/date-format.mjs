import { monthName } from './month-names.mjs';

/**
 * Long date formats per language (§5.5). The day has no leading zero, the
 * year keeps its four digits; French writes `1er` for the first day.
 */

/** @type {Readonly<Record<string, (day: number, month: string, year: string) => string>>} */
const DATE_LAYOUTS = Object.freeze({
  fr: (day, month, year) => `${day === 1 ? '1er' : day} ${month} ${year}`,
  en: (day, month, year) => `${month} ${day}, ${year}`,
  de: (day, month, year) => `${day}. ${month} ${year}`,
  es: (day, month, year) => `${day} de ${month} de ${year}`,
  it: (day, month, year) => `${day} ${month} ${year}`,
  pt: (day, month, year) => `${day} de ${month} de ${year}`,
});

/**
 * @param {string} locale
 * @param {CalendarDate} date
 * @returns {string}
 */
export function formatLongDate(locale, date) {
  return DATE_LAYOUTS[locale](date.day, monthName(locale, date.month), date.yearText);
}
