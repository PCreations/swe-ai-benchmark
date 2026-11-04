import { formatErrorEntriesCsv } from '../csv/csv-writer.mjs';
import { firstErrorEntries } from '../domain/pass-report.mjs';
import { importsSuccess } from '../errors/imports-error-codes.mjs';
import { ImportsLimits } from '../validation/imports-operation-schemas.mjs';

/**
 * Response shapes of the pass-related operations (doc §8.9 to §8.11).
 */

/** Output formats of `imports.errors`. */
export const ErrorsFormat = Object.freeze({ JSON: 'json', CSV: 'csv' });

/**
 * `validate` response.
 * @param {import('../domain/import-batch.mjs').ImportBatch} batch after the transition
 * @returns {object}
 */
export function validateResponse(batch) {
  const { report } = batch;
  return importsSuccess({
    import_id: batch.import_id,
    status: batch.status,
    mapping_id: batch.mapping_id,
    records: report.records,
    valid: report.valid,
    invalid: report.invalid,
    first_errors: firstErrorEntries(report, ImportsLimits.FIRST_ERRORS),
  });
}

/**
 * `apply` response (`applied` is 0 for a rejected import).
 * @param {import('../domain/import-batch.mjs').ImportBatch} batch after the transition
 * @returns {object}
 */
export function applyResponse(batch) {
  const { report } = batch;
  return importsSuccess({
    import_id: batch.import_id,
    status: batch.status,
    mode: report.mode,
    records: report.records,
    applied: report.applied,
    invalid: report.invalid,
    first_errors: firstErrorEntries(report, ImportsLimits.FIRST_ERRORS),
  });
}

/**
 * `errors` response: JSON entries under `errors`, or CSV text under `csv`.
 * @param {import('../domain/import-batch.mjs').ImportBatch} batch with a report
 * @param {{ offset: number, format: string }} request
 * @param {{ entries: object[], nextOffset: number | null }} page
 * @returns {object}
 */
export function errorsResponse(batch, request, page) {
  const body = request.format === ErrorsFormat.CSV ? { csv: formatErrorEntriesCsv(page.entries) } : { errors: page.entries };
  return importsSuccess({
    import_id: batch.import_id,
    kind: batch.report.kind,
    total: batch.report.errors.length,
    offset: request.offset,
    next_offset: page.nextOffset,
    ...body,
  });
}
