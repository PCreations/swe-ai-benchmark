import { EMPTY_CELL, integerCell, moneyCell, percentCell, textCell } from '../../format/csv-cells.mjs';
import { csvRecord } from '../../format/csv-document.mjs';

/** CSV rendering of `reports.asset_valuation` (doc §5.1). */

export const ASSET_VALUATION_CSV_HEADER = Object.freeze([
  'row_type', 'category_id', 'name', 'count', 'cost', 'accumulated', 'book_value', 'depreciation_pct',
]);

/** Measure cells shared by detail and total lines. */
export function assetMeasureCells(tally) {
  return [
    integerCell(tally.count),
    moneyCell(tally.cost_cents),
    moneyCell(tally.accumulated_cents),
    moneyCell(tally.book_value_cents),
    percentCell(tally.depreciation_bp),
  ];
}

/** Detail lines in the order of the report, then the total line. */
export function assetValuationCsvRecords(result) {
  const details = result.rows.map((row) =>
    csvRecord('detail', [textCell(row.category_id), textCell(row.name), ...assetMeasureCells(row)]),
  );
  return [...details, csvRecord('total', [EMPTY_CELL, EMPTY_CELL, ...assetMeasureCells(result.totals)])];
}
