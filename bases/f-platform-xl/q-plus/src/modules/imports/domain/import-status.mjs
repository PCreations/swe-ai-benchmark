/**
 * Import lifecycle (doc §7.3).
 *
 *     upload ──▶ uploaded ──validate──▶ validated ──apply──▶ applied (final)
 *            └─▶ failed                        └─apply atomic with errors──▶ rejected
 *     validate: from uploaded, validated, rejected (back to validated)
 *     cancel:   from uploaded, failed, validated, rejected ──▶ cancelled (final)
 */

export const ImportStatus = Object.freeze({
  UPLOADED: 'uploaded',
  FAILED: 'failed',
  VALIDATED: 'validated',
  REJECTED: 'rejected',
  APPLIED: 'applied',
  CANCELLED: 'cancelled',
});

/** @type {readonly string[]} */
export const IMPORT_STATUSES = Object.freeze(Object.values(ImportStatus));

const VALIDATABLE_STATUSES = Object.freeze([ImportStatus.UPLOADED, ImportStatus.VALIDATED, ImportStatus.REJECTED]);
const FINAL_STATUSES = Object.freeze([ImportStatus.APPLIED, ImportStatus.CANCELLED]);

/**
 * @param {string} status
 * @returns {boolean}
 */
export function canValidate(status) {
  return VALIDATABLE_STATUSES.includes(status);
}

/**
 * @param {string} status
 * @returns {boolean}
 */
export function canApply(status) {
  return status === ImportStatus.VALIDATED;
}

/**
 * @param {string} status
 * @returns {boolean}
 */
export function canCancel(status) {
  return !FINAL_STATUSES.includes(status);
}

/**
 * @param {string} status
 * @returns {boolean}
 */
export function canPreview(status) {
  return status !== ImportStatus.FAILED;
}
