import { EMPTY_CELL, integerCell, textCell } from '../../format/csv-cells.mjs';
import { csvRecord } from '../../format/csv-document.mjs';
import { STOCK_QUANTITY_FIELDS } from './stock-movements-cells.mjs';

/** CSV rendering of `reports.stock_movements` (doc §5.2). */

export const STOCK_MOVEMENTS_CSV_HEADER = Object.freeze([
  'row_type', 'location', 'month', 'movements', 'in', 'out', 'transfer_in', 'transfer_out', 'adjustment', 'disposed', 'net',
]);

export function stockQuantityCells(counters) {
  return STOCK_QUANTITY_FIELDS.map((field) => integerCell(counters[field]));
}

/** For each location: its detail lines then its subtotal; finally the total. */
export function stockMovementsCsvRecords(result) {
  const records = [];
  for (const subtotal of result.sections.by_location) {
    for (const row of result.rows.filter((candidate) => candidate.location === subtotal.location)) {
      records.push(csvRecord('detail', [textCell(row.location), textCell(row.month), ...stockQuantityCells(row)]));
    }
    records.push(csvRecord('subtotal', [textCell(subtotal.location), EMPTY_CELL, ...stockQuantityCells(subtotal)]));
  }
  records.push(csvRecord('total', [EMPTY_CELL, EMPTY_CELL, ...stockQuantityCells(result.totals)]));
  return records;
}
