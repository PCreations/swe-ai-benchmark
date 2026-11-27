/**
 * Store of every organisation log. Reading an unknown organisation yields a transient empty log;
 * writing creates the log on first use.
 */
import { createOrganizationLog } from './organization-log.mjs';
import { sortedByCodePoints } from './compare.mjs';

/** Holds the logs of the audit module, keyed by `org`. */
export class AuditStore {
  /**
   * @param {Map<string, OrganizationLog>} [logs]
   */
  constructor(logs = new Map()) {
    /** @type {Map<string, OrganizationLog>} */
    this.logs = logs;
  }

  /**
   * Log for reading (never stored when unknown).
   * @param {string} org
   * @returns {OrganizationLog}
   */
  read(org) {
    return this.logs.get(org) ?? createOrganizationLog();
  }

  /**
   * Log for writing (created on first use).
   * @param {string} org
   * @returns {OrganizationLog}
   */
  write(org) {
    if (!this.logs.has(org)) {
      this.logs.set(org, createOrganizationLog());
    }
    return this.logs.get(org);
  }

  /**
   * Known organisations, sorted.
   * @returns {string[]}
   */
  organizations() {
    return sortedByCodePoints(this.logs.keys());
  }
}
