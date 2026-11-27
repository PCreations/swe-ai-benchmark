import { ASSET_VALUATION_REPORT } from './asset-valuation/asset-valuation-report.mjs';
import { DASHBOARD_REPORT } from './dashboard/dashboard-report.mjs';
import { LEDGER_BY_CLASS_REPORT } from './ledger-by-class/ledger-by-class-report.mjs';
import { PAYROLL_COST_REPORT } from './payroll-cost/payroll-cost-report.mjs';
import { SLA_COMPLIANCE_REPORT } from './sla-compliance/sla-compliance-report.mjs';
import { STAFF_HOURS_REPORT } from './staff-hours/staff-hours-report.mjs';
import { STOCK_MOVEMENTS_REPORT } from './stock-movements/stock-movements-report.mjs';
import { SUPPORT_WORKLOAD_REPORT } from './support-workload/support-workload-report.mjs';

/**
 * The eight reports of the module, in the order of the documentation.
 *
 * @typedef {object} ReportDescriptor
 * @property {string} name short name (operation without the `reports.` prefix)
 * @property {boolean} paginated accepts limit and cursor
 * @property {readonly object[]} paramSpecs parameter table (§5)
 * @property {(params: object) => void} checkRanges step 3 of §2.9
 * @property {(params: object, sources: object, context: object) => void} checkEntities step 4 of §2.9
 * @property {(params: object, sources: object, context: object) => object} compute
 * @property {(params: object) => string[]} csvHeader
 * @property {(result: object, params: object) => string[][]} csvRecords
 */
export const REPORT_DESCRIPTORS = Object.freeze([
  ASSET_VALUATION_REPORT,
  STOCK_MOVEMENTS_REPORT,
  SLA_COMPLIANCE_REPORT,
  SUPPORT_WORKLOAD_REPORT,
  STAFF_HOURS_REPORT,
  PAYROLL_COST_REPORT,
  LEDGER_BY_CLASS_REPORT,
  DASHBOARD_REPORT,
]);

/** Short names of the reports. */
export const REPORT_NAMES = Object.freeze(REPORT_DESCRIPTORS.map((descriptor) => descriptor.name));

/** @param {string} name a short name from REPORT_NAMES */
export function reportDescriptorNamed(name) {
  return REPORT_DESCRIPTORS.find((descriptor) => descriptor.name === name);
}
