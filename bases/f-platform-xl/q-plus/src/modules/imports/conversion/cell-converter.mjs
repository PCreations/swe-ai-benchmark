import { FieldKind } from '../targets/field-kinds.mjs';
import { convertDateCell } from './date-cells.mjs';
import { convertMoneyCell } from './money-cells.mjs';
import { convertEnumCell, convertIntegerCell, convertTextCell } from './scalar-cells.mjs';

/**
 * Dispatches the conversion of a trimmed, non-empty cell by field kind
 * (doc §4).
 */

/**
 * @typedef {object} ConversionOptions
 * @property {string} decimal_separator `.` or `,`
 * @property {string} date_format `iso` or `dmy`
 */

/**
 * Converts one cell for one target field.
 * @param {string} cell trimmed, non-empty
 * @param {import('../targets/import-targets.mjs').TargetField} field
 * @param {ConversionOptions} options mapping options
 * @returns {import('./conversion-result.mjs').ConversionResult}
 */
export function convertCell(cell, field, options) {
  switch (field.kind) {
    case FieldKind.ENUM:
      return convertEnumCell(cell, field.allowed);
    case FieldKind.INTEGER:
      return convertIntegerCell(cell);
    case FieldKind.DATE:
      return convertDateCell(cell, options.date_format);
    case FieldKind.MONEY:
      return convertMoneyCell(cell, options.decimal_separator);
    default:
      return convertTextCell(cell);
  }
}
