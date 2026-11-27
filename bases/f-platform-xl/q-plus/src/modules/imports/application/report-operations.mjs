import { markCancelled } from '../domain/import-lifecycle.mjs';
import { canCancel } from '../domain/import-status.mjs';
import { errorEntriesPage } from '../domain/pass-report.mjs';
import { ImportsErrorCode, importsSuccess } from '../errors/imports-error-codes.mjs';
import { foundOrReject, rejectImportWhen } from '../errors/imports-operation-error.mjs';
import { checkImportsArguments } from '../validation/imports-argument-schema.mjs';
import { ERRORS_RULES, IMPORT_REFERENCE_RULES } from '../validation/imports-operation-schemas.mjs';
import { errorsResponse } from './imports-responses.mjs';

/**
 * `imports.errors` and `imports.cancel` (doc §8.11, §8.12).
 */

/**
 * `imports.errors`: a page of the last report's entries, as JSON or CSV.
 * @param {import('./mapping-operations.mjs').ImportsServices} services
 * @param {unknown} args
 * @returns {object}
 */
export function errorsOperation({ store }, args) {
  const values = checkImportsArguments(args, ERRORS_RULES);
  const batch = foundOrReject(store.read(values.org).findBatch(values.import_id));
  rejectImportWhen(batch.report === null, ImportsErrorCode.FAILED_PRECONDITION);
  return errorsResponse(batch, values, errorEntriesPage(batch.report, values.offset, values.limit));
}

/**
 * `imports.cancel`: any non-final import becomes `cancelled`; its records
 * and report stay readable.
 * @param {import('./mapping-operations.mjs').ImportsServices} services
 * @param {unknown} args
 * @returns {object}
 */
export function cancelImportOperation({ store }, args) {
  const values = checkImportsArguments(args, IMPORT_REFERENCE_RULES);
  const batch = foundOrReject(store.read(values.org).findBatch(values.import_id));
  rejectImportWhen(!canCancel(batch.status), ImportsErrorCode.FAILED_PRECONDITION);
  markCancelled(batch);
  store.committed();
  return importsSuccess({ import_id: batch.import_id, status: batch.status });
}
