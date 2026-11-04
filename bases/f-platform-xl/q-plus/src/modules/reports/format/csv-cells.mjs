import { padNumber } from '../time/calendar.mjs';
import { roundHalfUp } from '../shared/rounding.mjs';

/**
 * Cell writers of the common CSV format (doc §2.6). Every writer returns
 * the raw field text; quoting is applied by escapeCsvField.
 */

const NEEDS_QUOTES = /[",\r\n]/;

/** Quotes a field that contains `,`, `"`, CR or LF, doubling its quotes. */
export function escapeCsvField(text) {
  if (!NEEDS_QUOTES.test(text)) return text;
  return `"${text.replace(/"/g, '""')}"`;
}

/** Integer in decimal; empty for null. */
export function integerCell(value) {
  return value === null ? '' : String(value);
}

/** Amount `[-]E.CC` from cents; empty for null. */
export function moneyCell(cents) {
  if (cents === null) return '';
  const magnitude = Math.abs(cents);
  const sign = cents < 0 ? '-' : '';
  return `${sign}${Math.floor(magnitude / 100)}.${padNumber(magnitude % 100, 2)}`;
}

/** Percentage from basis points (same writing as an amount); empty for null. */
export function percentCell(basisPoints) {
  return moneyCell(basisPoints);
}

/**
 * Hours from minutes: hundredths of an hour `arrondi(m × 100 / 60)`,
 * written as an amount.
 */
export function hoursCell(minutes) {
  if (minutes === null) return '';
  return moneyCell(roundHalfUp(minutes * 100, 60));
}

/** Text as rendered by the source module; empty for null. */
export function textCell(text) {
  return text === null ? '' : text;
}

/** The empty cell of a column without object for the line. */
export const EMPTY_CELL = '';
