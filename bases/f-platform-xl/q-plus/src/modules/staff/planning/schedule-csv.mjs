/**
 * CSV rendering of the weekly schedule (§8.1): CRLF after every line, fields
 * quoted only when they contain a comma, a quote, CR or LF.
 */

/** Header line of the CSV schedule. */
export const SCHEDULE_CSV_HEADER = Object.freeze([
  'employee_id',
  'name',
  'date',
  'start',
  'end',
  'break_minutes',
  'worked_minutes',
  'skill',
  'forced',
]);

const CSV_LINE_END = '\r\n';
const NEEDS_QUOTING = /[",\r\n]/;

/**
 * Escapes one CSV field.
 * @param {string} value
 * @returns {string}
 */
export function escapeCsvField(value) {
  return NEEDS_QUOTING.test(value) ? `"${value.replaceAll('"', '""')}"` : value;
}

/**
 * One CSV line, terminated by CRLF.
 * @param {string[]} fields
 * @returns {string}
 */
export function csvLine(fields) {
  return fields.map(escapeCsvField).join(',') + CSV_LINE_END;
}

/**
 * The CSV fields of a shift.
 * @param {EmployeeRecord} employee
 * @param {{ shift: ShiftRecord, metrics: ShiftMetrics }} entry
 * @returns {string[]}
 */
export function shiftCsvFields(employee, { shift, metrics }) {
  return [
    employee.employee_id,
    employee.name,
    shift.date,
    shift.start,
    shift.end,
    String(shift.break_minutes),
    String(metrics.workedMinutes),
    shift.skill ?? '',
    shift.forced ? 'true' : 'false',
  ];
}

/**
 * Full CSV text: header, then one line per shift.
 * @param {ScheduleRow[]} rows
 * @returns {string}
 */
export function renderScheduleCsv(rows) {
  let text = csvLine([...SCHEDULE_CSV_HEADER]);
  for (const row of rows) {
    for (const entry of row.entries) {
      text += csvLine(shiftCsvFields(row.employee, entry));
    }
  }
  return text;
}
