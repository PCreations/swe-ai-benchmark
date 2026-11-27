/**
 * Operation table of the ledger module: maps each documented operation to its service, converts
 * typed errors into failure responses and marks the state dirty after successful writes.
 */
import { isLedgerError, toErrorResponse } from '../errors/ledger-error.mjs';
import { assertDocumentedLedgerError } from '../errors/operation-errors.mjs';
import { accountLedgerService } from '../application/account-ledger.mjs';
import { closePeriodService } from '../application/close-period.mjs';
import { createAccountService } from '../application/create-account.mjs';
import { createEntryService } from '../application/create-entry.mjs';
import { deleteEntryService } from '../application/delete-entry.mjs';
import { exportJournalService } from '../application/export-journal.mjs';
import { getEntryService } from '../application/get-entry.mjs';
import { ledgerStatusService } from '../application/ledger-status.mjs';
import { listAccountsService } from '../application/list-accounts.mjs';
import { listEntriesService } from '../application/list-entries.mjs';
import { postEntryService } from '../application/post-entry.mjs';
import { reopenPeriodService } from '../application/reopen-period.mjs';
import { reverseEntryService } from '../application/reverse-entry.mjs';
import { trialBalanceService } from '../application/trial-balance.mjs';
import { updateAccountService } from '../application/update-account.mjs';
import { updateEntryService } from '../application/update-entry.mjs';

/** Operation prefix of this module. */
export const LEDGER_MODULE_ID = 'ledger';

/**
 * Every documented operation with its service and whether it writes.
 * @type {ReadonlyArray<{verb: string, service: Function, writes: boolean}>}
 */
export const LEDGER_OPERATIONS = Object.freeze([
  { verb: 'create_account', service: createAccountService, writes: true },
  { verb: 'update_account', service: updateAccountService, writes: true },
  { verb: 'list_accounts', service: listAccountsService, writes: false },
  { verb: 'create_entry', service: createEntryService, writes: true },
  { verb: 'update_entry', service: updateEntryService, writes: true },
  { verb: 'post_entry', service: postEntryService, writes: true },
  { verb: 'delete_entry', service: deleteEntryService, writes: true },
  { verb: 'reverse_entry', service: reverseEntryService, writes: true },
  { verb: 'get_entry', service: getEntryService, writes: false },
  { verb: 'list_entries', service: listEntriesService, writes: false },
  { verb: 'close_period', service: closePeriodService, writes: true },
  { verb: 'reopen_period', service: reopenPeriodService, writes: true },
  { verb: 'trial_balance', service: trialBalanceService, writes: false },
  { verb: 'account_ledger', service: accountLedgerService, writes: false },
  { verb: 'export', service: exportJournalService, writes: false },
  { verb: 'status', service: ledgerStatusService, writes: false },
]);

/**
 * Runs one operation, translating documented typed errors; anything else propagates.
 * @param {{verb: string, service: Function, writes: boolean}} operation
 * @param {{store: object, markDirty: () => void}} runtime
 * @param {unknown} args
 * @param {{at: string}} request
 * @returns {object}
 */
export function runLedgerOperation(operation, runtime, args, request) {
  try {
    const response = operation.service(runtime.store, args, request);
    if (operation.writes) {
      runtime.markDirty();
    }
    return response;
  } catch (error) {
    if (isLedgerError(error)) {
      assertDocumentedLedgerError(operation.verb, error.code);
      return toErrorResponse(error);
    }
    throw error;
  }
}

/**
 * Builds the handler map `{ 'ledger.<verb>': (args, request) => response }`.
 * @param {{store: object, markDirty: () => void}} runtime
 * @returns {Record<string, (args: unknown, request: object) => object>}
 */
export function buildLedgerHandlers(runtime) {
  const handlers = {};
  for (const operation of LEDGER_OPERATIONS) {
    handlers[`${LEDGER_MODULE_ID}.${operation.verb}`] = (args, request) =>
      runLedgerOperation(operation, runtime, args, request);
  }
  return handlers;
}
