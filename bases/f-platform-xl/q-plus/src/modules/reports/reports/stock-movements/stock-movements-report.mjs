import { computeStockMovements } from './stock-movements-compute.mjs';
import { STOCK_MOVEMENTS_CSV_HEADER, stockMovementsCsvRecords } from './stock-movements-csv.mjs';
import { checkStockItemExists, checkStockMovementsRange, STOCK_MOVEMENTS_PARAM_SPECS } from './stock-movements-params.mjs';

/** Descriptor of `reports.stock_movements`: movements by location and month. */
export const STOCK_MOVEMENTS_REPORT = Object.freeze({
  name: 'stock_movements',
  paginated: true,
  paramSpecs: STOCK_MOVEMENTS_PARAM_SPECS,
  checkRanges: checkStockMovementsRange,
  checkEntities: checkStockItemExists,
  compute: computeStockMovements,
  csvHeader: () => STOCK_MOVEMENTS_CSV_HEADER,
  csvRecords: stockMovementsCsvRecords,
});
