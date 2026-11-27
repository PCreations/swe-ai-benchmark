import { importBatchListRow, importBatchView, previewRow } from '../domain/import-batch.mjs';
import { canPreview } from '../domain/import-status.mjs';
import { ImportsErrorCode, importsSuccess } from '../errors/imports-error-codes.mjs';
import { foundOrReject, rejectImportWhen } from '../errors/imports-operation-error.mjs';
import { orderByCodePoints } from '../support/code-point-strings.mjs';
import { checkImportsArguments } from '../validation/imports-argument-schema.mjs';
import { IMPORT_REFERENCE_RULES, LIST_IMPORTS_RULES, PREVIEW_RULES } from '../validation/imports-operation-schemas.mjs';

/**
 * Read operations on imports (doc §8.6 to §8.8).
 */

/**
 * `imports.get_import`
 * @param {import('./mapping-operations.mjs').ImportsServices} services
 * @param {unknown} args
 * @returns {object}
 */
export function getImportOperation({ store }, args) {
  const values = checkImportsArguments(args, IMPORT_REFERENCE_RULES);
  const batch = foundOrReject(store.read(values.org).findBatch(values.import_id));
  return importsSuccess({ import: importBatchView(batch) });
}

/**
 * Page of imports after the cursor (same rule as `inventory.list_items`).
 * @param {import('../domain/import-batch.mjs').ImportBatch[]} sorted filtered, sorted by id
 * @param {string | undefined} cursor
 * @param {number} limit
 * @returns {{ page: import('../domain/import-batch.mjs').ImportBatch[], nextCursor: string | null }}
 */
export function pageOfImports(sorted, cursor, limit) {
  const after = cursor === undefined ? sorted : sorted.filter((batch) => orderByCodePoints(batch.import_id, cursor) > 0);
  const page = after.slice(0, limit);
  const nextCursor = after.length > page.length && page.length > 0 ? page[page.length - 1].import_id : null;
  return { page, nextCursor };
}

/**
 * `imports.list_imports`
 * @param {import('./mapping-operations.mjs').ImportsServices} services
 * @param {unknown} args
 * @returns {object}
 */
export function listImportsOperation({ store }, args) {
  const values = checkImportsArguments(args, LIST_IMPORTS_RULES);
  const filtered = store
    .read(values.org)
    .batchesSorted()
    .filter((batch) => (values.status === undefined || batch.status === values.status) && (values.target === undefined || batch.target === values.target));
  const { page, nextCursor } = pageOfImports(filtered, values.cursor, values.limit);
  return importsSuccess({ imports: page.map(importBatchListRow), next_cursor: nextCursor });
}

/**
 * `imports.preview`
 * @param {import('./mapping-operations.mjs').ImportsServices} services
 * @param {unknown} args
 * @returns {object}
 */
export function previewOperation({ store }, args) {
  const values = checkImportsArguments(args, PREVIEW_RULES);
  const batch = foundOrReject(store.read(values.org).findBatch(values.import_id));
  rejectImportWhen(!canPreview(batch.status), ImportsErrorCode.FAILED_PRECONDITION);
  const view = importBatchView(batch);
  return importsSuccess({
    import_id: batch.import_id,
    columns: view.columns,
    records: view.records,
    rows: batch.data_records.slice(0, values.limit).map(previewRow),
  });
}
