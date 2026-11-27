import { noCheck } from '../common/range-checks.mjs';
import { computeSlaCompliance } from './sla-compliance-compute.mjs';
import { SLA_COMPLIANCE_CSV_HEADER, slaComplianceCsvRecords } from './sla-compliance-csv.mjs';
import { checkSlaComplianceRange, SLA_COMPLIANCE_PARAM_SPECS } from './sla-compliance-params.mjs';

/** Descriptor of `reports.sla_compliance`: SLA compliance by month and priority. */
export const SLA_COMPLIANCE_REPORT = Object.freeze({
  name: 'sla_compliance',
  paginated: true,
  paramSpecs: SLA_COMPLIANCE_PARAM_SPECS,
  checkRanges: checkSlaComplianceRange,
  checkEntities: noCheck,
  compute: computeSlaCompliance,
  csvHeader: () => SLA_COMPLIANCE_CSV_HEADER,
  csvRecords: slaComplianceCsvRecords,
});
