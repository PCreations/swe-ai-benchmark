import { EMPTY_CELL, integerCell, moneyCell, textCell } from '../../format/csv-cells.mjs';
import { csvRecord } from '../../format/csv-document.mjs';

/** CSV rendering of `reports.ledger_by_class` (doc §5.7). */

export const LEDGER_BY_CLASS_CSV_HEADER = Object.freeze([
  'row_type', 'class', 'label', 'period', 'opening', 'debit', 'credit', 'closing',
]);

export function balanceCells(view) {
  return [moneyCell(view.opening_cents), moneyCell(view.debit_cents), moneyCell(view.credit_cents), moneyCell(view.closing_cents)];
}

/** For each class: its detail lines then its subtotal; finally the total. */
export function ledgerByClassCsvRecords(result) {
  const records = [];
  for (const subtotal of result.sections.by_class) {
    for (const row of result.rows.filter((candidate) => candidate.class === subtotal.class)) {
      records.push(csvRecord('detail', [integerCell(row.class), textCell(row.label), row.period, ...balanceCells(row)]));
    }
    records.push(csvRecord('subtotal', [integerCell(subtotal.class), textCell(subtotal.label), EMPTY_CELL, ...balanceCells(subtotal)]));
  }
  records.push(csvRecord('total', [EMPTY_CELL, EMPTY_CELL, EMPTY_CELL, ...balanceCells(result.totals)]));
  return records;
}
