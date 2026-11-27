import { runImportsOperation } from '../errors/imports-operation-error.mjs';
import { applyImportOperation } from './apply-operation.mjs';
import { getImportOperation, listImportsOperation, previewOperation } from './import-queries.mjs';
import {
  createMappingOperation,
  deleteMappingOperation,
  getMappingOperation,
  listMappingsOperation,
} from './mapping-operations.mjs';
import { cancelImportOperation, errorsOperation } from './report-operations.mjs';
import { uploadOperation } from './upload-operation.mjs';
import { validateImportOperation } from './validate-operation.mjs';

/**
 * The twelve documented operations, keyed by verb (doc §8). Each has the
 * signature `(services, args, at) => response`.
 */
export const IMPORTS_OPERATIONS = Object.freeze({
  create_mapping: createMappingOperation,
  get_mapping: getMappingOperation,
  list_mappings: listMappingsOperation,
  delete_mapping: deleteMappingOperation,
  upload: uploadOperation,
  get_import: getImportOperation,
  list_imports: listImportsOperation,
  preview: previewOperation,
  validate: validateImportOperation,
  apply: applyImportOperation,
  errors: errorsOperation,
  cancel: cancelImportOperation,
});

/**
 * Protocol handlers `imports.<verb>`.
 * @param {import('./mapping-operations.mjs').ImportsServices} services
 * @returns {Record<string, (args: unknown, request: { at: string }) => object>}
 */
export function buildImportsHandlers(services) {
  const handlers = {};
  for (const [verb, operation] of Object.entries(IMPORTS_OPERATIONS)) {
    handlers[`imports.${verb}`] = (args, request) => runImportsOperation(() => operation(services, args, request.at));
  }
  return handlers;
}
