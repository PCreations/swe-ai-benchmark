import { EMPTY_CELL, integerCell, percentCell, textCell } from '../../format/csv-cells.mjs';
import { csvRecord } from '../../format/csv-document.mjs';

/** CSV rendering of `reports.sla_compliance` (doc §5.3). */

export const SLA_COMPLIANCE_CSV_HEADER = Object.freeze([
  'row_type', 'month', 'priority', 'tickets', 'fr_met', 'fr_breached', 'res_met', 'res_breached', 'sla_met',
  'compliance_pct', 'avg_resolution_minutes',
]);

/** @param {object} view a row, subtotal or total */
export function slaMeasureCells(view) {
  return [
    integerCell(view.tickets),
    integerCell(view.first_response_met),
    integerCell(view.first_response_breached),
    integerCell(view.resolution_met),
    integerCell(view.resolution_breached),
    integerCell(view.sla_met),
    percentCell(view.compliance_bp),
    integerCell(view.avg_resolution_minutes),
  ];
}

/** For each month: its detail lines then its subtotal; finally the total. */
export function slaComplianceCsvRecords(result) {
  const records = [];
  for (const subtotal of result.sections.by_month) {
    for (const row of result.rows.filter((candidate) => candidate.month === subtotal.month)) {
      records.push(csvRecord('detail', [textCell(row.month), textCell(row.priority), ...slaMeasureCells(row)]));
    }
    records.push(csvRecord('subtotal', [textCell(subtotal.month), EMPTY_CELL, ...slaMeasureCells(subtotal)]));
  }
  records.push(csvRecord('total', [EMPTY_CELL, EMPTY_CELL, ...slaMeasureCells(result.totals)]));
  return records;
}
