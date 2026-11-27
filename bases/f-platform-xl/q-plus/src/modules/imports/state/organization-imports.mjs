import { ImportStatus } from '../domain/import-status.mjs';
import { orderByCodePoints } from '../support/code-point-strings.mjs';

/**
 * Mappings and imports of one organisation. Maps keep any identifier
 * (including `__proto__`) as an ordinary key.
 */
export class OrganizationImports {
  constructor() {
    /** @type {Map<string, import('../domain/mapping-profile.mjs').MappingProfile>} */
    this.mappings = new Map();
    /** @type {Map<string, import('../domain/import-batch.mjs').ImportBatch>} */
    this.batches = new Map();
  }

  /**
   * @param {string} mappingId
   * @returns {import('../domain/mapping-profile.mjs').MappingProfile | undefined}
   */
  findMapping(mappingId) {
    return this.mappings.get(mappingId);
  }

  /**
   * @param {string} importId
   * @returns {import('../domain/import-batch.mjs').ImportBatch | undefined}
   */
  findBatch(importId) {
    return this.batches.get(importId);
  }

  /**
   * Mappings sorted by identifier, optionally of one target.
   * @param {string | undefined} target
   * @returns {import('../domain/mapping-profile.mjs').MappingProfile[]}
   */
  mappingsSorted(target) {
    return Array.from(this.mappings.values())
      .filter((mapping) => target === undefined || mapping.target === target)
      .sort((a, b) => orderByCodePoints(a.mapping_id, b.mapping_id));
  }

  /**
   * Imports sorted by identifier.
   * @returns {import('../domain/import-batch.mjs').ImportBatch[]}
   */
  batchesSorted() {
    return Array.from(this.batches.values()).sort((a, b) => orderByCodePoints(a.import_id, b.import_id));
  }

  /**
   * Stores (or replaces) a mapping.
   * @param {import('../domain/mapping-profile.mjs').MappingProfile} mapping
   */
  saveMapping(mapping) {
    this.mappings.set(mapping.mapping_id, mapping);
  }

  /**
   * Deletes a mapping; its identifier becomes free again.
   * @param {string} mappingId
   */
  removeMapping(mappingId) {
    this.mappings.delete(mappingId);
  }

  /**
   * Stores a new import.
   * @param {import('../domain/import-batch.mjs').ImportBatch} batch
   */
  saveBatch(batch) {
    this.batches.set(batch.import_id, batch);
  }

  /** @returns {number} number of mappings of the organisation */
  mappingCount() {
    return this.mappings.size;
  }

  /**
   * True when a `validated` import uses the mapping.
   * @param {string} mappingId
   * @returns {boolean}
   */
  mappingPendingUse(mappingId) {
    for (const batch of this.batches.values()) {
      if (batch.status === ImportStatus.VALIDATED && batch.mapping_id === mappingId) {
        return true;
      }
    }
    return false;
  }
}
