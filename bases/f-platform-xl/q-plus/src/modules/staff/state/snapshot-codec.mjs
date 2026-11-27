/**
 * Decoding of the persisted state. The snapshot is the module's own JSON;
 * decoding copies it and fills structural defaults so that a snapshot from
 * an older layout (or a partially written organisation) still loads.
 */

import { DEFAULT_LABOUR_RULES } from '../rules/labour-rules.mjs';
import { copyJson } from '../shared/deep-copy.mjs';

/**
 * True when the value is a non-null, non-array object.
 * @param {unknown} value
 * @returns {boolean}
 */
export function isRecordObject(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * One decoded organisation, missing parts defaulted.
 * @param {unknown} raw
 * @returns {StaffOrg}
 */
export function decodeStaffOrg(raw) {
  const source = isRecordObject(raw) ? raw : {};
  return {
    rules: { ...DEFAULT_LABOUR_RULES, ...(isRecordObject(source.rules) ? source.rules : {}) },
    employees: isRecordObject(source.employees) ? copyJson(source.employees) : {},
    shifts: isRecordObject(source.shifts) ? copyJson(source.shifts) : {},
  };
}

/**
 * The organisation table of a persisted snapshot (empty when absent).
 * @param {unknown} snapshot
 * @returns {Record<string, StaffOrg>}
 */
export function decodeStaffSnapshot(snapshot) {
  if (!isRecordObject(snapshot) || !isRecordObject(snapshot.orgs)) {
    return {};
  }
  const orgs = {};
  for (const [org, raw] of Object.entries(snapshot.orgs)) {
    orgs[org] = decodeStaffOrg(raw);
  }
  return orgs;
}
