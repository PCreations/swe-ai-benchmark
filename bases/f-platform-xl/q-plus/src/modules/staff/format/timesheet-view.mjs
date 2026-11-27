/**
 * Timesheet response (§8.2).
 */

/**
 * @param {EmployeeRecord} employee
 * @param {string} week
 * @param {number} worked
 * @param {WeeklyPay} pay
 * @param {string[]} shiftIds shifts of the week, in shift order
 * @returns {object}
 */
export function renderTimesheet(employee, week, worked, pay, shiftIds) {
  return {
    ok: true,
    employee_id: employee.employee_id,
    week,
    contract_minutes: employee.contract_minutes,
    hourly_rate_cents: employee.hourly_rate_cents,
    worked_minutes: worked,
    regular_minutes: pay.regularMinutes,
    overtime_tier1_minutes: pay.tier1Minutes,
    overtime_tier2_minutes: pay.tier2Minutes,
    regular_pay_cents: pay.regularPayCents,
    overtime_pay_cents: pay.overtimePayCents,
    total_pay_cents: pay.totalPayCents,
    shift_ids: [...shiftIds],
  };
}
