import { noCheck } from '../common/range-checks.mjs';
import { computeLedgerByClass } from './ledger-by-class-compute.mjs';
import { LEDGER_BY_CLASS_CSV_HEADER, ledgerByClassCsvRecords } from './ledger-by-class-csv.mjs';
import { checkLedgerByClassRange, LEDGER_BY_CLASS_PARAM_SPECS } from './ledger-by-class-params.mjs';

/** Descriptor of `reports.ledger_by_class`: balance by account class and period. */
export const LEDGER_BY_CLASS_REPORT = Object.freeze({
  name: 'ledger_by_class',
  paginated: true,
  paramSpecs: LEDGER_BY_CLASS_PARAM_SPECS,
  checkRanges: checkLedgerByClassRange,
  checkEntities: noCheck,
  compute: computeLedgerByClass,
  csvHeader: () => LEDGER_BY_CLASS_CSV_HEADER,
  csvRecords: ledgerByClassCsvRecords,
});
