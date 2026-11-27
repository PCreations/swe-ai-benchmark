import { sumCounters } from '../../shared/collections.mjs';
import { buildClassSeries } from './class-series.mjs';

/** Rows, subtotals and totals of `reports.ledger_by_class` (doc §5.7). */

/** Summed balance fields. */
export const BALANCE_FIELDS = Object.freeze(['opening_cents', 'debit_cents', 'credit_cents', 'closing_cents']);

/** Classes entering the net income: charges (6) and revenue (7). */
export const INCOME_CLASSES = Object.freeze([6, 7]);

/**
 * True when a line must be kept: some of opening, debit, credit is non-zero,
 * or zero lines are requested.
 */
export function isLedgerLineKept(line, includeZero) {
  return includeZero || line.opening_cents !== 0 || line.debit_cents !== 0 || line.credit_cents !== 0;
}

/** Subtotal of a class over the whole series (omitted lines included). */
export function classSubtotal(series) {
  const first = series[0];
  const last = series[series.length - 1];
  const sums = sumCounters(series, ['debit_cents', 'credit_cents']);
  return {
    class: first.class,
    label: first.label,
    opening_cents: first.opening_cents,
    debit_cents: sums.debit_cents,
    credit_cents: sums.credit_cents,
    closing_cents: last.closing_cents,
  };
}

/** Totals: sums of the subtotals and net income of classes 6 and 7. */
export function ledgerTotals(subtotals) {
  const income = subtotals.filter((subtotal) => INCOME_CLASSES.includes(subtotal.class));
  const netIncome = income.reduce((sum, subtotal) => sum + subtotal.credit_cents - subtotal.debit_cents, 0);
  return { ...sumCounters(subtotals, BALANCE_FIELDS), net_income_cents: netIncome };
}

/** @param {{ org: string }} context */
export function computeLedgerByClass(params, sources, context) {
  const rows = [];
  const subtotals = [];
  for (const series of buildClassSeries(sources.ledger, context.org, params)) {
    const kept = series.filter((line) => isLedgerLineKept(line, params.include_zero));
    if (kept.length === 0) continue;
    rows.push(...kept);
    subtotals.push(classSubtotal(series));
  }
  return { rows, sections: { by_class: subtotals }, totals: ledgerTotals(subtotals) };
}
