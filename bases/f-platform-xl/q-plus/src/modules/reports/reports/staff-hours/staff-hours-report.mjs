import { computeStaffHours } from './staff-hours-compute.mjs';
import { STAFF_HOURS_CSV_HEADER, staffHoursCsvRecords } from './staff-hours-csv.mjs';
import { checkStaffEmployeeExists, checkStaffHoursRange, STAFF_HOURS_PARAM_SPECS } from './staff-hours-params.mjs';

/** Descriptor of `reports.staff_hours`: hours by employee and ISO week. */
export const STAFF_HOURS_REPORT = Object.freeze({
  name: 'staff_hours',
  paginated: true,
  paramSpecs: STAFF_HOURS_PARAM_SPECS,
  checkRanges: checkStaffHoursRange,
  checkEntities: checkStaffEmployeeExists,
  compute: computeStaffHours,
  csvHeader: () => STAFF_HOURS_CSV_HEADER,
  csvRecords: staffHoursCsvRecords,
});
