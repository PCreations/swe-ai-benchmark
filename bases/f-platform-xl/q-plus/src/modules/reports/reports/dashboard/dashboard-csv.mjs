import { EMPTY_CELL, hoursCell, integerCell, moneyCell, percentCell } from '../../format/csv-cells.mjs';
import { csvRecord } from '../../format/csv-document.mjs';

/** CSV rendering of `reports.dashboard` (doc §5.8). */

export const DASHBOARD_CSV_HEADER = Object.freeze([
  'row_type', 'month', 'assets_count', 'assets_book_value', 'stock_movements', 'tickets_created', 'tickets_sla_met',
  'sla_compliance_pct', 'worked_hours', 'overtime_hours', 'revenue', 'expense', 'net_income',
]);

export function dashboardMeasureCells(view) {
  return [
    integerCell(view.assets_count),
    moneyCell(view.assets_book_value_cents),
    integerCell(view.stock_movements),
    integerCell(view.tickets_created),
    integerCell(view.tickets_sla_met),
    percentCell(view.sla_compliance_bp),
    hoursCell(view.worked_minutes),
    hoursCell(view.overtime_minutes),
    moneyCell(view.revenue_cents),
    moneyCell(view.expense_cents),
    moneyCell(view.net_income_cents),
  ];
}

/** One detail line per month then the total line. */
export function dashboardCsvRecords(result) {
  const details = result.rows.map((row) => csvRecord('detail', [row.month, ...dashboardMeasureCells(row)]));
  return [...details, csvRecord('total', [EMPTY_CELL, ...dashboardMeasureCells(result.totals)])];
}
