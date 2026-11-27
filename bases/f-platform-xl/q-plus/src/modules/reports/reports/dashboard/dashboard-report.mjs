import { noCheck } from '../common/range-checks.mjs';
import { computeDashboard } from './dashboard-compute.mjs';
import { DASHBOARD_CSV_HEADER, dashboardCsvRecords } from './dashboard-csv.mjs';
import { checkDashboardRange, DASHBOARD_PARAM_SPECS } from './dashboard-params.mjs';

/** Descriptor of `reports.dashboard`: monthly cross-module dashboard. */
export const DASHBOARD_REPORT = Object.freeze({
  name: 'dashboard',
  paginated: false,
  paramSpecs: DASHBOARD_PARAM_SPECS,
  checkRanges: checkDashboardRange,
  checkEntities: noCheck,
  compute: computeDashboard,
  csvHeader: () => DASHBOARD_CSV_HEADER,
  csvRecords: dashboardCsvRecords,
});
