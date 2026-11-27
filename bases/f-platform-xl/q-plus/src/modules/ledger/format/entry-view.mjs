/**
 * Rendered views of entries (§3.2): full view (« vue écriture ») and summary (« résumé »).
 */
import { totalsOfLines } from '../domain/entry-totals.mjs';
import { periodOfDate } from '../domain/periods.mjs';

/**
 * Line view with its 1-based position.
 * @param {LineRecord} line
 * @param {number} index 0-based position
 * @returns {object}
 */
export function toLineView(line, index) {
  return {
    line: index + 1,
    account: line.account,
    side: line.side,
    amount: line.amount,
    label: line.label,
  };
}

/**
 * Full entry view, fields in documented order.
 * @param {EntryRecord} entry
 * @returns {object}
 */
export function toEntryView(entry) {
  const totals = totalsOfLines(entry.lines);
  return {
    entry_id: entry.entry_id,
    status: entry.status,
    number: entry.number,
    date: entry.date,
    period: periodOfDate(entry.date),
    memo: entry.memo,
    lines: entry.lines.map((line, index) => toLineView(line, index)),
    debit_total: totals.debit,
    credit_total: totals.credit,
    balanced: totals.debit === totals.credit,
    created_at: entry.created_at,
    updated_at: entry.updated_at,
    posted_at: entry.posted_at,
    reverses: entry.reverses,
    reversed_by: entry.reversed_by,
  };
}

/**
 * Entry summary, fields in documented order.
 * @param {EntryRecord} entry
 * @returns {object}
 */
export function toEntrySummary(entry) {
  const totals = totalsOfLines(entry.lines);
  return {
    entry_id: entry.entry_id,
    status: entry.status,
    number: entry.number,
    date: entry.date,
    memo: entry.memo,
    debit_total: totals.debit,
    credit_total: totals.credit,
    line_count: entry.lines.length,
    reverses: entry.reverses,
    reversed_by: entry.reversed_by,
  };
}
