import { inventoryRefusalEntry } from '../domain/error-entry.mjs';
import { inventoryArgumentsFor } from './inventory-gateway.mjs';
import { convertDataRecord } from './record-conversion.mjs';

/**
 * One pass over the data records of an import (doc §6.2, §6.4).
 *
 * Records are processed sequentially: each valid record is written into
 * inventory before the next one is converted, so later records see the
 * effects of earlier ones.
 */

/**
 * @typedef {object} PassContext
 * @property {string} org organisation of the import
 * @property {string} at instant of the current request
 * @property {import('./inventory-gateway.mjs').InventoryGateway} gateway
 */

/**
 * Processes one record; returns its error entries (empty when valid).
 * @param {import('../csv/csv-document.mjs').DataRecord} record
 * @param {import('../domain/import-batch.mjs').ImportBatch} batch
 * @param {import('./resolved-mapping.mjs').ResolvedMapping} resolved
 * @param {PassContext} context
 * @returns {import('../domain/error-entry.mjs').ErrorEntry[]}
 */
function processRecord(record, batch, resolved, context) {
  const conversion = convertDataRecord(record, resolved, batch.column_count);
  if (conversion.errors.length > 0) {
    return conversion.errors;
  }
  const args = inventoryArgumentsFor(context.org, resolved.target, conversion.values);
  const response = context.gateway.write(resolved.target, args, context.at);
  return response.ok ? [] : [inventoryRefusalEntry(record, response.error)];
}

/**
 * Runs a pass for real (effects stay).
 * @param {import('../domain/import-batch.mjs').ImportBatch} batch
 * @param {import('./resolved-mapping.mjs').ResolvedMapping} resolved
 * @param {PassContext} context
 * @returns {import('../domain/pass-report.mjs').PassOutcome}
 */
export function runImportPass(batch, resolved, context) {
  const outcome = { records: batch.data_records.length, valid: 0, invalid: 0, errors: [] };
  for (const record of batch.data_records) {
    const errors = processRecord(record, batch, resolved, context);
    if (errors.length === 0) {
      outcome.valid += 1;
    } else {
      outcome.invalid += 1;
      outcome.errors.push(...errors);
    }
  }
  return outcome;
}

/**
 * Runs a pass inside inventory's dry run: same report, no effect.
 * @param {import('../domain/import-batch.mjs').ImportBatch} batch
 * @param {import('./resolved-mapping.mjs').ResolvedMapping} resolved
 * @param {PassContext} context
 * @returns {import('../domain/pass-report.mjs').PassOutcome}
 */
export function simulateImportPass(batch, resolved, context) {
  return context.gateway.simulate(() => runImportPass(batch, resolved, context));
}
