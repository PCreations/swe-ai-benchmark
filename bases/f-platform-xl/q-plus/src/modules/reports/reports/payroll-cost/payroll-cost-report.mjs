import { noCheck } from '../common/range-checks.mjs';
import { computePayrollCost } from './payroll-cost-compute.mjs';
import { payrollCostCsvHeader, payrollCostCsvRecords } from './payroll-cost-csv.mjs';
import { checkPayrollCostRange, PAYROLL_COST_PARAM_SPECS } from './payroll-cost-params.mjs';

/** Descriptor of `reports.payroll_cost`: estimated payroll cost. */
export const PAYROLL_COST_REPORT = Object.freeze({
  name: 'payroll_cost',
  paginated: true,
  paramSpecs: PAYROLL_COST_PARAM_SPECS,
  checkRanges: checkPayrollCostRange,
  checkEntities: noCheck,
  compute: computePayrollCost,
  csvHeader: payrollCostCsvHeader,
  csvRecords: payrollCostCsvRecords,
});
