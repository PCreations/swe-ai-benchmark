/**
 * Argument schemas of the employee operations (§6).
 */

import { atLeastOneOf } from './argument-check.mjs';
import { mandatory, optional } from './argument-fields.mjs';
import { normalizeEmployeeName } from './name-normalizer.mjs';
import {
  boundedInteger,
  oneOf,
  parseSkill,
  parseSkillList,
  parseStaffDate,
  parseStaffIdentifier,
} from './value-parsers.mjs';

/** Employee statuses. */
export const EMPLOYEE_STATUSES = Object.freeze(['active', 'inactive']);

/** Bounds of the weekly contract, in minutes. */
export const CONTRACT_BOUNDS = Object.freeze({ min: 0, max: 4800 });

/** Bounds of the hourly rate, in cents. */
export const RATE_BOUNDS = Object.freeze({ min: 1, max: 100000 });

/** Page size of `list_employees`. */
export const EMPLOYEE_PAGE = Object.freeze({ min: 1, max: 100, fallback: 20 });

const EMPLOYEE_KEY = Object.freeze({
  org: mandatory(parseStaffIdentifier),
  employee_id: mandatory(parseStaffIdentifier),
});
const parseContract = boundedInteger(CONTRACT_BOUNDS.min, CONTRACT_BOUNDS.max);
const parseRate = boundedInteger(RATE_BOUNDS.min, RATE_BOUNDS.max);
const EDITABLE_EMPLOYEE_FIELDS = Object.freeze(['name', 'contract_minutes', 'hourly_rate_cents', 'skills']);

/** `staff.hire` */
export const HIRE_ARGS = Object.freeze({
  fields: {
    ...EMPLOYEE_KEY,
    name: mandatory(normalizeEmployeeName),
    contract_minutes: mandatory(parseContract),
    hourly_rate_cents: mandatory(parseRate),
    skills: optional(parseSkillList, []),
  },
});

/** `staff.update_employee`: at least one editable field. */
export const UPDATE_EMPLOYEE_ARGS = Object.freeze({
  fields: {
    ...EMPLOYEE_KEY,
    name: optional(normalizeEmployeeName),
    contract_minutes: optional(parseContract),
    hourly_rate_cents: optional(parseRate),
    skills: optional(parseSkillList),
  },
  constraints: [atLeastOneOf(EDITABLE_EMPLOYEE_FIELDS)],
});

/** `staff.deactivate` */
export const DEACTIVATE_ARGS = Object.freeze({
  fields: { ...EMPLOYEE_KEY, effective_date: mandatory(parseStaffDate) },
});

/** `staff.get_employee` */
export const GET_EMPLOYEE_ARGS = Object.freeze({ fields: { ...EMPLOYEE_KEY } });

/** `staff.list_employees` */
export const LIST_EMPLOYEES_ARGS = Object.freeze({
  fields: {
    org: mandatory(parseStaffIdentifier),
    status: optional(oneOf(EMPLOYEE_STATUSES)),
    skill: optional(parseSkill),
    limit: optional(boundedInteger(EMPLOYEE_PAGE.min, EMPLOYEE_PAGE.max), EMPLOYEE_PAGE.fallback),
    cursor: optional(parseStaffIdentifier),
  },
});
