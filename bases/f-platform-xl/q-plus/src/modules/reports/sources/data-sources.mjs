import { createInventoryReader } from './inventory-reader.mjs';
import { createLedgerReader } from './ledger-reader.mjs';
import { createStaffReader } from './staff-reader.mjs';
import { createSupportReader } from './support-reader.mjs';

/**
 * Access to the four modules read by `reports` (doc §1 dependencies).
 * Each api is resolved lazily, at the time of the first read, through
 * `context.resolveModule`.
 */

/** Module identifier → reader factory. */
export const READER_FACTORIES = Object.freeze({
  inventory: createInventoryReader,
  support: createSupportReader,
  staff: createStaffReader,
  ledger: createLedgerReader,
});

/** @returns {{ inventory: object, support: object, staff: object, ledger: object }} */
export function createDataSources(resolveModule) {
  const readers = new Map();
  const readerFor = (moduleId) => {
    if (!readers.has(moduleId)) readers.set(moduleId, READER_FACTORIES[moduleId](resolveModule(moduleId)));
    return readers.get(moduleId);
  };
  return Object.freeze({
    get inventory() {
      return readerFor('inventory');
    },
    get support() {
      return readerFor('support');
    },
    get staff() {
      return readerFor('staff');
    },
    get ledger() {
      return readerFor('ledger');
    },
  });
}
