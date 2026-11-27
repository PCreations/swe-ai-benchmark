import { EMPTY_CELL, integerCell, percentCell, textCell } from '../../format/csv-cells.mjs';
import { csvRecord } from '../../format/csv-document.mjs';
import { WORKLOAD_COUNT_FIELDS } from './workload-tally.mjs';

/** CSV rendering of `reports.support_workload` (doc §5.4). */

export const SUPPORT_WORKLOAD_CSV_HEADER = Object.freeze([
  'row_type', 'assignee', 'tickets', 'active', 'resolved', 'cancelled', 'breached', 'escalated',
  'avg_resolution_minutes', 'share_pct',
]);

export function workloadMeasureCells(view) {
  return [
    ...WORKLOAD_COUNT_FIELDS.map((field) => integerCell(view[field])),
    integerCell(view.avg_resolution_minutes),
  ];
}

/** Detail lines (empty assignee for null), then the total line. */
export function supportWorkloadCsvRecords(result) {
  const details = result.rows.map((row) =>
    csvRecord('detail', [textCell(row.assignee), ...workloadMeasureCells(row), percentCell(row.share_bp)]),
  );
  return [...details, csvRecord('total', [EMPTY_CELL, ...workloadMeasureCells(result.totals), EMPTY_CELL])];
}
