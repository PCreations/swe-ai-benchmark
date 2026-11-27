/**
 * `ledger.account_ledger` (§4.14).
 */
import { computeAccountMovements, isRowAfterLedgerCursor } from '../reports/account-ledger-rows.mjs';
import { paginateSorted } from '../reports/pagination.mjs';
import { parseArguments } from '../validation/arg-parser.mjs';
import { formatLedgerCursor } from '../validation/cursor-rules.mjs';
import { ACCOUNT_LEDGER_SCHEMA } from '../validation/schemas/report-schemas.mjs';
import { requireAccount } from './account-guards.mjs';
import { ensureOrderedBounds } from './entry-guards.mjs';

/**
 * Predicate « strictly after the cursor key », or null without a cursor.
 * @param {LedgerCursor|undefined} cursor
 * @returns {((row: object) => boolean)|null}
 */
export function ledgerCursorPredicate(cursor) {
  return cursor === undefined ? null : (row) => isRowAfterLedgerCursor(row, cursor);
}

/**
 * General ledger of one account between two dates, paginated.
 * @param {LedgerStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function accountLedgerService(store, args) {
  const input = parseArguments(args, ACCOUNT_LEDGER_SCHEMA);
  const organization = store.read(input.org);
  requireAccount(organization, input.account);
  ensureOrderedBounds(input.from, input.to);
  const movements = computeAccountMovements(organization, input);
  const page = paginateSorted(movements.rows, {
    isAfterCursor: ledgerCursorPredicate(input.cursor),
    limit: input.limit,
    keyOf: (row) => formatLedgerCursor(row.date, row.number, row.line),
  });
  return {
    ok: true,
    account: input.account,
    from: input.from,
    to: input.to,
    opening: movements.opening,
    total_debit: movements.totalDebit,
    total_credit: movements.totalCredit,
    closing: movements.closing,
    rows: page.items,
    next_cursor: page.nextCursor,
  };
}
