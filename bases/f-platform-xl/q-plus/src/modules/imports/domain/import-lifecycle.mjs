import { ImportStatus, canApply, canCancel, canValidate } from './import-status.mjs';

/**
 * State transitions of an import (doc §7.3). Each transition checks its
 * source status (a programming error otherwise: the operations check the
 * documented controls first) and updates the import in place.
 */

/**
 * Throws when a transition is attempted from a forbidden status. Never
 * reached through the operations, which check the status beforehand.
 * @param {boolean} allowed
 * @param {string} transition
 * @param {string} status
 */
function assertTransition(allowed, transition, status) {
  if (!allowed) {
    throw new Error(`illegal import transition ${transition} from ${status}`);
  }
}

/**
 * `validate`: uploaded / validated / rejected → validated, with the
 * mapping used and the new report.
 * @param {import('./import-batch.mjs').ImportBatch} batch
 * @param {string} mappingId
 * @param {import('./pass-report.mjs').PassReport} report
 */
export function markValidated(batch, mappingId, report) {
  assertTransition(canValidate(batch.status), 'validate', batch.status);
  batch.status = ImportStatus.VALIDATED;
  batch.mapping_id = mappingId;
  batch.report = report;
}

/**
 * `apply`: validated → applied.
 * @param {import('./import-batch.mjs').ImportBatch} batch
 * @param {import('./pass-report.mjs').PassReport} report
 */
export function markApplied(batch, report) {
  assertTransition(canApply(batch.status), 'apply', batch.status);
  batch.status = ImportStatus.APPLIED;
  batch.report = report;
}

/**
 * Atomic `apply` with invalid records: validated → rejected.
 * @param {import('./import-batch.mjs').ImportBatch} batch
 * @param {import('./pass-report.mjs').PassReport} report
 */
export function markRejected(batch, report) {
  assertTransition(canApply(batch.status), 'reject', batch.status);
  batch.status = ImportStatus.REJECTED;
  batch.report = report;
}

/**
 * `cancel`: any non-final status → cancelled; records and report are kept.
 * @param {import('./import-batch.mjs').ImportBatch} batch
 */
export function markCancelled(batch) {
  assertTransition(canCancel(batch.status), 'cancel', batch.status);
  batch.status = ImportStatus.CANCELLED;
}
