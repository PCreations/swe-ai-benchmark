import { formatCalendarDay, isAcceptedCalendarDay } from '../support/calendar-dates.mjs';
import { RowErrorCode } from '../targets/field-kinds.mjs';
import { conversionFailure, convertedValue } from './conversion-result.mjs';

/**
 * Conversion of date cells (doc §4): `iso` (`AAAA-MM-JJ`) or `dmy`
 * (`J/M/AAAA`, one or two digits for day and month).
 */

/** Accepted date formats of a mapping. */
export const DateFormat = Object.freeze({ ISO: 'iso', DMY: 'dmy' });

/** @type {readonly string[]} */
export const DATE_FORMATS = Object.freeze(Object.values(DateFormat));

const ISO_CELL_PATTERN = /^([0-9]{4})-([0-9]{2})-([0-9]{2})$/;
const DMY_CELL_PATTERN = /^([0-9]{1,2})\/([0-9]{1,2})\/([0-9]{4})$/;

/**
 * Extracts `{ year, month, day }` according to the format, or null when the
 * shape does not match.
 * @param {string} cell
 * @param {string} dateFormat
 * @returns {{ year: number, month: number, day: number } | null}
 */
function splitDateCell(cell, dateFormat) {
  if (dateFormat === DateFormat.DMY) {
    const match = DMY_CELL_PATTERN.exec(cell);
    return match === null ? null : { day: Number(match[1]), month: Number(match[2]), year: Number(match[3]) };
  }
  const match = ISO_CELL_PATTERN.exec(cell);
  return match === null ? null : { year: Number(match[1]), month: Number(match[2]), day: Number(match[3]) };
}

/**
 * Date cell to `AAAA-MM-JJ`: right shape, real day, year 2000..2099.
 * @param {string} cell
 * @param {string} dateFormat `iso` or `dmy`
 * @returns {import('./conversion-result.mjs').ConversionResult}
 */
export function convertDateCell(cell, dateFormat) {
  const parts = splitDateCell(cell, dateFormat);
  if (parts === null || !isAcceptedCalendarDay(parts.year, parts.month, parts.day)) {
    return conversionFailure(RowErrorCode.INVALID_DATE);
  }
  return convertedValue(formatCalendarDay(parts.year, parts.month, parts.day));
}
