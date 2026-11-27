/**
 * Result of converting one cell: either a value or a row error code.
 */

/**
 * @typedef {{ ok: true, value: string | number } | { ok: false, code: string }} ConversionResult
 */

/**
 * @param {string | number} value
 * @returns {ConversionResult}
 */
export function convertedValue(value) {
  return { ok: true, value };
}

/**
 * @param {string} code a row error code
 * @returns {ConversionResult}
 */
export function conversionFailure(code) {
  return { ok: false, code };
}
