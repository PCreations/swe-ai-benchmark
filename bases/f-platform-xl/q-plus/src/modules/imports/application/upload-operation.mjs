import { readCsvDocument } from '../csv/csv-document.mjs';
import { importBatchView, newImportBatch } from '../domain/import-batch.mjs';
import { ImportsErrorCode, importsSuccess } from '../errors/imports-error-codes.mjs';
import { rejectImportWhen } from '../errors/imports-operation-error.mjs';
import { exceedsCodePoints } from '../support/code-point-strings.mjs';
import { checkImportsArguments } from '../validation/imports-argument-schema.mjs';
import { ImportsLimits, UPLOAD_RULES } from '../validation/imports-operation-schemas.mjs';

/**
 * `imports.upload` (doc §8.5).
 *
 * A read error is not an operation error: the import is stored with status
 * `failed` and its `parse_error`, and the response is a success.
 */

/**
 * Reads the content and rejects a successful read with too many records.
 * @param {{ content: string, delimiter: string, has_header: boolean }} values
 * @returns {import('../csv/csv-document.mjs').CsvDocument}
 */
function readUploadedContent(values) {
  rejectImportWhen(exceedsCodePoints(values.content, ImportsLimits.MAX_CONTENT_CODE_POINTS), ImportsErrorCode.RESOURCE_EXHAUSTED);
  const document = readCsvDocument(values.content, { delimiter: values.delimiter, hasHeader: values.has_header });
  rejectImportWhen(
    document.parseError === null && document.records.length > ImportsLimits.MAX_DATA_RECORDS,
    ImportsErrorCode.RESOURCE_EXHAUSTED,
  );
  return document;
}

/**
 * `imports.upload`
 * @param {import('./mapping-operations.mjs').ImportsServices} services
 * @param {unknown} args
 * @param {string} at
 * @returns {object}
 */
export function uploadOperation({ store }, args, at) {
  const values = checkImportsArguments(args, UPLOAD_RULES);
  rejectImportWhen(store.read(values.org).findBatch(values.import_id) !== undefined, ImportsErrorCode.ALREADY_EXISTS);
  const document = readUploadedContent(values);
  const batch = newImportBatch(values, document, at);
  store.write(values.org).saveBatch(batch);
  store.committed();
  return importsSuccess({ import: importBatchView(batch) });
}
