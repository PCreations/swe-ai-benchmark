import { EMPTY_CELL, hoursCell, integerCell, textCell } from '../../format/csv-cells.mjs';
import { csvRecord } from '../../format/csv-document.mjs';

/** CSV rendering of `reports.staff_hours` (doc §5.5). */

export const STAFF_HOURS_CSV_HEADER = Object.freeze([
  'row_type', 'employee_id', 'name', 'week', 'shifts', 'worked_hours', 'regular_hours', 'overtime_hours',
]);

export function staffHoursMeasureCells(view) {
  return [
    integerCell(view.shift_count),
    hoursCell(view.worked_minutes),
    hoursCell(view.regular_minutes),
    hoursCell(view.overtime_minutes),
  ];
}

/** For each employee: detail lines then a subtotal (empty week); finally the total. */
export function staffHoursCsvRecords(result) {
  const records = [];
  for (const subtotal of result.sections.by_employee) {
    for (const row of result.rows.filter((candidate) => candidate.employee_id === subtotal.employee_id)) {
      records.push(csvRecord('detail', [row.employee_id, textCell(row.name), row.week, ...staffHoursMeasureCells(row)]));
    }
    records.push(
      csvRecord('subtotal', [subtotal.employee_id, textCell(subtotal.name), EMPTY_CELL, ...staffHoursMeasureCells(subtotal)]),
    );
  }
  records.push(csvRecord('total', [EMPTY_CELL, EMPTY_CELL, EMPTY_CELL, ...staffHoursMeasureCells(result.totals)]));
  return records;
}
