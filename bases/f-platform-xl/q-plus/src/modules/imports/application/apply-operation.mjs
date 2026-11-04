import { markApplied, markRejected } from '../domain/import-lifecycle.mjs';
import { canApply } from '../domain/import-status.mjs';
import { ApplyMode, ReportKind, newPassReport } from '../domain/pass-report.mjs';
import { ImportsErrorCode } from '../errors/imports-error-codes.mjs';
import { foundOrReject, rejectImportWhen } from '../errors/imports-operation-error.mjs';
import { runImportPass, simulateImportPass } from '../processing/import-pass.mjs';
import { resolveMapping } from '../processing/resolved-mapping.mjs';
import { checkImportsArguments } from '../validation/imports-argument-schema.mjs';
import { APPLY_RULES } from '../validation/imports-operation-schemas.mjs';
import { applyResponse } from './imports-responses.mjs';

/**
 * `imports.apply` (doc §6.4, §8.10).
 *
 * Atomic: a dry run first; any invalid record rejects the import with the
 * dry-run report and no effect; otherwise the pass is run for real.
 * Partial: a single real pass; valid records are applied, invalid ignored.
 */

/**
 * @param {import('../domain/pass-report.mjs').PassOutcome} outcome
 * @param {string} mode
 * @param {number} applied
 * @returns {import('../domain/pass-report.mjs').PassReport}
 */
function applyReport(outcome, mode, applied) {
  return newPassReport(outcome, { kind: ReportKind.APPLY, mode, applied });
}

/**
 * Atomic application: rejected with the trial report, or applied.
 * @param {import('../domain/import-batch.mjs').ImportBatch} batch
 * @param {import('../processing/resolved-mapping.mjs').ResolvedMapping} resolved
 * @param {import('../processing/import-pass.mjs').PassContext} context
 */
function applyAtomically(batch, resolved, context) {
  const trial = simulateImportPass(batch, resolved, context);
  if (trial.invalid > 0) {
    markRejected(batch, applyReport(trial, ApplyMode.ATOMIC, 0));
    return;
  }
  const outcome = runImportPass(batch, resolved, context);
  markApplied(batch, applyReport(outcome, ApplyMode.ATOMIC, outcome.valid));
}

/**
 * Partial application: always applied, even with no valid record.
 * @param {import('../domain/import-batch.mjs').ImportBatch} batch
 * @param {import('../processing/resolved-mapping.mjs').ResolvedMapping} resolved
 * @param {import('../processing/import-pass.mjs').PassContext} context
 */
function applyPartially(batch, resolved, context) {
  const outcome = runImportPass(batch, resolved, context);
  markApplied(batch, applyReport(outcome, ApplyMode.PARTIAL, outcome.valid));
}

/**
 * `imports.apply`
 * @param {import('./mapping-operations.mjs').ImportsServices} services
 * @param {unknown} args
 * @param {string} at
 * @returns {object}
 */
export function applyImportOperation({ store, gateway }, args, at) {
  const values = checkImportsArguments(args, APPLY_RULES);
  const space = store.read(values.org);
  const batch = foundOrReject(space.findBatch(values.import_id));
  rejectImportWhen(!canApply(batch.status), ImportsErrorCode.FAILED_PRECONDITION);
  const resolved = resolveMapping(space.findMapping(batch.mapping_id), batch);
  const apply = values.mode === ApplyMode.PARTIAL ? applyPartially : applyAtomically;
  apply(batch, resolved, { org: values.org, at, gateway });
  store.committed();
  return applyResponse(batch);
}
