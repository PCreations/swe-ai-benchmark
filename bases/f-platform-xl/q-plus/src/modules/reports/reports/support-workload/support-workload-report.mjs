import { noCheck } from '../common/range-checks.mjs';
import { computeSupportWorkload } from './support-workload-compute.mjs';
import { SUPPORT_WORKLOAD_CSV_HEADER, supportWorkloadCsvRecords } from './support-workload-csv.mjs';
import { checkSupportWorkloadRange, SUPPORT_WORKLOAD_PARAM_SPECS } from './support-workload-params.mjs';

/** Descriptor of `reports.support_workload`: support load by agent. */
export const SUPPORT_WORKLOAD_REPORT = Object.freeze({
  name: 'support_workload',
  paginated: true,
  paramSpecs: SUPPORT_WORKLOAD_PARAM_SPECS,
  checkRanges: checkSupportWorkloadRange,
  checkEntities: noCheck,
  compute: computeSupportWorkload,
  csvHeader: () => SUPPORT_WORKLOAD_CSV_HEADER,
  csvRecords: supportWorkloadCsvRecords,
});
