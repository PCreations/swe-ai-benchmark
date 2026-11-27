import { markValidated } from '../domain/import-lifecycle.mjs';
import { canValidate } from '../domain/import-status.mjs';
import { ReportKind, newPassReport } from '../domain/pass-report.mjs';
import { ImportsErrorCode } from '../errors/imports-error-codes.mjs';
import { foundOrReject, rejectImportWhen } from '../errors/imports-operation-error.mjs';
import { simulateImportPass } from '../processing/import-pass.mjs';
import { resolveMapping } from '../processing/resolved-mapping.mjs';
import { checkImportsArguments } from '../validation/imports-argument-schema.mjs';
import { VALIDATE_RULES } from '../validation/imports-operation-schemas.mjs';
import { validateResponse } from './imports-responses.mjs';

/**
 * `imports.validate` — dry run (doc §8.9). No effect on inventory.
 */

/**
 * Controls 2 to 6; returns the import and its resolved mapping.
 * @param {import('../state/organization-imports.mjs').OrganizationImports} space
 * @param {{ import_id: string, mapping_id: string }} values
 * @returns {{ batch: import('../domain/import-batch.mjs').ImportBatch, resolved: import('../processing/resolved-mapping.mjs').ResolvedMapping }}
 */
function checkValidation(space, values) {
  const batch = foundOrReject(space.findBatch(values.import_id));
  const mapping = foundOrReject(space.findMapping(values.mapping_id));
  rejectImportWhen(!canValidate(batch.status), ImportsErrorCode.FAILED_PRECONDITION);
  rejectImportWhen(mapping.target !== batch.target, ImportsErrorCode.FAILED_PRECONDITION);
  const resolved = resolveMapping(mapping, batch);
  rejectImportWhen(resolved === null, ImportsErrorCode.FAILED_PRECONDITION);
  return { batch, resolved };
}

/**
 * `imports.validate`
 * @param {import('./mapping-operations.mjs').ImportsServices} services
 * @param {unknown} args
 * @param {string} at
 * @returns {object}
 */
export function validateImportOperation({ store, gateway }, args, at) {
  const values = checkImportsArguments(args, VALIDATE_RULES);
  const { batch, resolved } = checkValidation(store.read(values.org), values);
  const outcome = simulateImportPass(batch, resolved, { org: values.org, at, gateway });
  markValidated(batch, values.mapping_id, newPassReport(outcome, { kind: ReportKind.VALIDATE, mode: null, applied: 0 }));
  store.committed();
  return validateResponse(batch);
}
