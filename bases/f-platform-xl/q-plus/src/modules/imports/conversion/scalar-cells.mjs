import { lowerAsciiLetters } from '../support/code-point-strings.mjs';
import { RowErrorCode } from '../targets/field-kinds.mjs';
import { conversionFailure, convertedValue } from './conversion-result.mjs';

/**
 * Conversion of text, enumeration and integer cells (doc §4).
 * Cells are already trimmed and non-empty.
 */

const INTEGER_CELL_PATTERN = /^[0-9]{1,9}$/;

/**
 * Text: kept as is (inventory validates and normalises it).
 * @param {string} cell
 * @returns {import('./conversion-result.mjs').ConversionResult}
 */
export function convertTextCell(cell) {
  return convertedValue(cell);
}

/**
 * Enumeration: ASCII letters lower-cased, then one of the allowed values.
 * @param {string} cell
 * @param {readonly string[]} allowed
 * @returns {import('./conversion-result.mjs').ConversionResult}
 */
export function convertEnumCell(cell, allowed) {
  const lowered = lowerAsciiLetters(cell);
  return allowed.includes(lowered) ? convertedValue(lowered) : conversionFailure(RowErrorCode.INVALID_ENUM);
}

/**
 * Integer: 1 to 9 ASCII digits, nothing else; leading zeros allowed.
 * @param {string} cell
 * @returns {import('./conversion-result.mjs').ConversionResult}
 */
export function convertIntegerCell(cell) {
  if (!INTEGER_CELL_PATTERN.test(cell)) {
    return conversionFailure(RowErrorCode.INVALID_INTEGER);
  }
  return convertedValue(Number.parseInt(cell, 10));
}
