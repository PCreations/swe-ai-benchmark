/** Regular expressions of the base types (doc §2.3). */
export const ORG_PATTERN = /^[a-z0-9][a-z0-9_-]{0,31}$/;
export const INVENTORY_ID_PATTERN = /^[A-Za-z0-9_-]{1,32}$/;
export const EMPLOYEE_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/;
export const LOCATION_PATTERN = /^[A-Za-z0-9_-]{1,16}$/;
export const DEFINITION_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$/;
export const INSTANT_PATTERN = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})Z$/;
export const DATE_PATTERN = /^(\d{4})-(\d{2})-(\d{2})$/;
export const MONTH_PATTERN = /^(\d{4})-(\d{2})$/;
export const WEEK_PATTERN = /^(\d{4})-W(\d{2})$/;
export const REPORT_CURSOR_PATTERN = /^r:[1-9][0-9]{0,6}$/;
export const RUN_CURSOR_PATTERN = /^RUN-[0-9]{6,}$/;
