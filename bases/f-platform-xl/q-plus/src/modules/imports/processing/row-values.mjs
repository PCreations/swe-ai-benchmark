/**
 * Working values of one data record while it is converted (doc §6.2):
 * the converted value of each field, the fields in error and the error
 * entries produced so far, in production order.
 */
export class RowValues {
  constructor() {
    /** @type {Map<string, string | number>} */
    this.values = new Map();
    /** @type {Set<string>} */
    this.failedFields = new Set();
    /** @type {import('../domain/error-entry.mjs').ErrorEntry[]} */
    this.errors = [];
  }

  /**
   * Records a converted value.
   * @param {string} field
   * @param {string | number} value
   */
  assign(field, value) {
    this.values.set(field, value);
  }

  /**
   * Records a conversion failure: the field is "in error".
   * @param {string} field
   * @param {import('../domain/error-entry.mjs').ErrorEntry} entry
   */
  fail(field, entry) {
    this.failedFields.add(field);
    this.errors.push(entry);
  }

  /**
   * Records an error that does not put a field in error (missing value).
   * @param {import('../domain/error-entry.mjs').ErrorEntry} entry
   */
  report(entry) {
    this.errors.push(entry);
  }

  /**
   * True when the field has neither a value nor an error, i.e. it may
   * still take a default or be reported missing.
   * @param {string} field
   * @returns {boolean}
   */
  isUnset(field) {
    return !this.values.has(field) && !this.failedFields.has(field);
  }
}
