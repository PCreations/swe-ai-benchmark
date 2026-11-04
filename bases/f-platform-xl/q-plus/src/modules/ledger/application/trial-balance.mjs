/**
 * `ledger.trial_balance` (§4.13).
 */
import { outOfRange } from '../errors/ledger-error.mjs';
import { TRIAL_BALANCE_MONTH_LIMIT } from '../domain/limits.mjs';
import { monthDistance } from '../domain/periods.mjs';
import { buildAllTrialRows, isZeroTrialRow } from '../reports/trial-balance-rows.mjs';
import { buildByType, buildTrialTotals, computeNetIncome } from '../reports/trial-balance-summary.mjs';
import { parseArguments } from '../validation/arg-parser.mjs';
import { TRIAL_BALANCE_SCHEMA } from '../validation/schemas/report-schemas.mjs';

/**
 * Check 2: ordered bounds and a span below 24 months.
 * @param {string} from
 * @param {string} to
 */
export function ensureTrialRange(from, to) {
  if (from > to || monthDistance(from, to) >= TRIAL_BALANCE_MONTH_LIMIT) {
    throw outOfRange('trial balance range is invalid');
  }
}

/**
 * Computes the trial balance of posted entries between two periods.
 * @param {LedgerStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function trialBalanceService(store, args) {
  const input = parseArguments(args, TRIAL_BALANCE_SCHEMA);
  ensureTrialRange(input.from, input.to);
  const allRows = buildAllTrialRows(store.read(input.org), { from: input.from, to: input.to });
  const rows = input.include_zero ? allRows : allRows.filter((row) => !isZeroTrialRow(row));
  return {
    ok: true,
    from: input.from,
    to: input.to,
    rows,
    by_type: buildByType(allRows),
    totals: buildTrialTotals(allRows),
    net_income: computeNetIncome(allRows),
  };
}
