import { EMPTY_CELL, hoursCell, integerCell, moneyCell, textCell } from '../../format/csv-cells.mjs';
import { csvRecord } from '../../format/csv-document.mjs';

/** CSV rendering of `reports.payroll_cost` (doc §5.6). */

/** Measure columns shared by both groupings. */
export const PAYROLL_MEASURE_COLUMNS = Object.freeze([
  'lines', 'worked_hours', 'overtime_hours', 'regular_pay', 'overtime_pay', 'gross', 'charges', 'cost', 'avg_hourly_cost',
]);

/**
 * Header for the grouping of the params.
 * @param {{ group_by: string }} params
 */
export function payrollCostCsvHeader(params) {
  const identification = params.group_by === 'week' ? ['week'] : ['employee_id', 'name'];
  return ['row_type', ...identification, ...PAYROLL_MEASURE_COLUMNS];
}

export function payrollMeasureCells(view) {
  return [
    integerCell(view.lines),
    hoursCell(view.worked_minutes),
    hoursCell(view.overtime_minutes),
    moneyCell(view.regular_pay_cents),
    moneyCell(view.overtime_pay_cents),
    moneyCell(view.gross_cents),
    moneyCell(view.charges_cents),
    moneyCell(view.cost_cents),
    moneyCell(view.avg_hourly_cost_cents),
  ];
}

/** Identification cells of a row (or empty cells for the total). */
export function payrollIdentificationCells(row, groupBy) {
  if (groupBy === 'week') return [row === null ? EMPTY_CELL : row.week];
  if (row === null) return [EMPTY_CELL, EMPTY_CELL];
  return [row.employee_id, textCell(row.name)];
}

/**
 * Detail lines then the total line.
 * @param {{ group_by: string }} params
 */
export function payrollCostCsvRecords(result, params) {
  const details = result.rows.map((row) =>
    csvRecord('detail', [...payrollIdentificationCells(row, params.group_by), ...payrollMeasureCells(row)]),
  );
  const total = csvRecord('total', [...payrollIdentificationCells(null, params.group_by), ...payrollMeasureCells(result.totals)]);
  return [...details, total];
}
