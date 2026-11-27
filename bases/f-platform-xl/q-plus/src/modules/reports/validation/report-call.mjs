import { requireArgument } from '../shared/reports-error.mjs';
import { optionalField, requiredField } from './field-schema.mjs';
import { validateObject } from './object-validator.mjs';
import { FORMAT_TYPE, LIMIT_TYPE, ORG_TYPE, REPORT_CURSOR_TYPE } from './scalar-types.mjs';

/**
 * Shape of a report call (doc §2.2, §2.7, §5 introduction).
 *
 * @typedef {object} ReportCall
 * @property {string} org
 * @property {Record<string, unknown>} paramValues validated, defaults applied, unresolved
 * @property {'json' | 'csv'} format
 * @property {number} limit page size (default 50)
 * @property {string | null} cursor 'r:<n>' or null
 */

/** Default page size of the reports. */
export const DEFAULT_REPORT_LIMIT = 50;

/**
 * Every field accepted by a report operation.
 * @param {{ paramSpecs: readonly object[], paginated: boolean }} descriptor
 */
export function reportCallSpecs(descriptor) {
  const specs = [requiredField('org', ORG_TYPE), ...descriptor.paramSpecs, optionalField('format', FORMAT_TYPE, 'json')];
  if (descriptor.paginated) {
    specs.push(optionalField('limit', LIMIT_TYPE, DEFAULT_REPORT_LIMIT), optionalField('cursor', REPORT_CURSOR_TYPE));
  }
  return specs;
}

/** Cross constraint of §2.7: no `limit` nor `cursor` with the CSV format. */
export function requireCsvWithoutPaging(format, hasPaging) {
  requireArgument(!(format === 'csv' && hasPaging));
}

/**
 * Extracts the parameter values from validated call values.
 * @param {{ paramSpecs: readonly object[] }} descriptor
 */
export function extractParamValues(descriptor, values) {
  const paramValues = {};
  for (const spec of descriptor.paramSpecs) paramValues[spec.name] = values[spec.name];
  return paramValues;
}

/**
 * Validates the arguments of a direct report call (step 1 of §2.9).
 * @param {{ paramSpecs: readonly object[], paginated: boolean }} descriptor
 */
export function validateReportCall(descriptor, args) {
  const { values, present } = validateObject(args, reportCallSpecs(descriptor));
  requireCsvWithoutPaging(values.format, present.has('limit') || present.has('cursor'));
  return {
    org: values.org,
    paramValues: extractParamValues(descriptor, values),
    format: values.format,
    limit: values.limit ?? DEFAULT_REPORT_LIMIT,
    cursor: values.cursor ?? null,
  };
}

/**
 * Validates stored definition params against a report's parameter table.
 * @param {{ paramSpecs: readonly object[] }} descriptor
 * @returns {Record<string, unknown>} values with defaults applied
 */
export function validateReportParams(descriptor, params) {
  return validateObject(params, descriptor.paramSpecs).values;
}
