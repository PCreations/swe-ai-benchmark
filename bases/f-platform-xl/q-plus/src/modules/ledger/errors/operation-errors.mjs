/**
 * Error contract of each operation (§5). The handler table checks every failure against it: an
 * undocumented code is a programming error and propagates instead of becoming a response.
 */
import { LEDGER_ERROR } from './error-codes.mjs';

const { INVALID_ARGUMENT, NOT_FOUND, ALREADY_EXISTS, FAILED_PRECONDITION, CONFLICT, OUT_OF_RANGE, RESOURCE_EXHAUSTED } = LEDGER_ERROR;

/**
 * Documented codes by operation verb.
 * @type {Readonly<Record<string, readonly string[]>>}
 */
export const LEDGER_OPERATION_ERRORS = Object.freeze({
  create_account: Object.freeze([INVALID_ARGUMENT, ALREADY_EXISTS, RESOURCE_EXHAUSTED]),
  update_account: Object.freeze([INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION]),
  list_accounts: Object.freeze([INVALID_ARGUMENT]),
  create_entry: Object.freeze([INVALID_ARGUMENT, ALREADY_EXISTS, NOT_FOUND, FAILED_PRECONDITION]),
  update_entry: Object.freeze([INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION]),
  post_entry: Object.freeze([INVALID_ARGUMENT, NOT_FOUND, CONFLICT, FAILED_PRECONDITION]),
  delete_entry: Object.freeze([INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION]),
  reverse_entry: Object.freeze([INVALID_ARGUMENT, NOT_FOUND, ALREADY_EXISTS, FAILED_PRECONDITION, CONFLICT, OUT_OF_RANGE]),
  get_entry: Object.freeze([INVALID_ARGUMENT, NOT_FOUND]),
  list_entries: Object.freeze([INVALID_ARGUMENT, OUT_OF_RANGE]),
  close_period: Object.freeze([INVALID_ARGUMENT, CONFLICT, FAILED_PRECONDITION]),
  reopen_period: Object.freeze([INVALID_ARGUMENT, FAILED_PRECONDITION]),
  trial_balance: Object.freeze([INVALID_ARGUMENT, OUT_OF_RANGE]),
  account_ledger: Object.freeze([INVALID_ARGUMENT, NOT_FOUND, OUT_OF_RANGE]),
  export: Object.freeze([INVALID_ARGUMENT, OUT_OF_RANGE, RESOURCE_EXHAUSTED]),
  status: Object.freeze([INVALID_ARGUMENT]),
});

/**
 * Whether an operation may answer with a code.
 * @param {string} verb
 * @param {string} code
 * @returns {boolean}
 */
export function isDocumentedLedgerError(verb, code) {
  return (LEDGER_OPERATION_ERRORS[verb] ?? []).includes(code);
}

/**
 * Throws a programming error when a code is outside the contract of an operation.
 * @param {string} verb
 * @param {string} code
 */
export function assertDocumentedLedgerError(verb, code) {
  if (!isDocumentedLedgerError(verb, code)) {
    throw new Error(`ledger.${verb} must not answer ${code}`);
  }
}
