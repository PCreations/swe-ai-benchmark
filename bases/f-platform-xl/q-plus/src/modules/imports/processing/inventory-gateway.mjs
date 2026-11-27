import { ImportTarget, TARGET_FIELDS } from '../targets/import-targets.mjs';

/**
 * Adapter over the write accesses of `inventory` (inventory doc §9.1).
 *
 * The inventory api is resolved lazily, on first use, so that the order in
 * which the application instantiates modules does not matter.
 */

const WRITER_BY_TARGET = Object.freeze({
  [ImportTarget.CATEGORIES]: 'createCategory',
  [ImportTarget.ITEMS]: 'createItem',
  [ImportTarget.MOVEMENTS]: 'recordMovement',
});

/**
 * Inventory arguments of a valid record: `org` plus every field that has a
 * value, renamed to its inventory argument. Fields without value are absent.
 * @param {string} org
 * @param {string} target
 * @param {Map<string, string | number>} values
 * @returns {Record<string, string | number>}
 */
export function inventoryArgumentsFor(org, target, values) {
  const args = { org };
  for (const field of TARGET_FIELDS[target]) {
    if (values.has(field.name)) {
      args[field.argument] = values.get(field.name);
    }
  }
  return args;
}

/**
 * Gateway to inventory writes.
 */
export class InventoryGateway {
  /**
   * @param {(id: string) => object} resolveModule
   */
  constructor(resolveModule) {
    this.resolveModule = resolveModule;
    this.cachedApi = null;
  }

  /**
   * The inventory api object.
   * @returns {object}
   */
  api() {
    if (this.cachedApi === null) {
      this.cachedApi = this.resolveModule('inventory');
    }
    return this.cachedApi;
  }

  /**
   * Writes one record into inventory for the target.
   * @param {string} target
   * @param {Record<string, string | number>} args
   * @param {string} at instant of the current request
   * @returns {{ ok: boolean, error?: string }}
   */
  write(target, args, at) {
    return this.api()[WRITER_BY_TARGET[target]](args, at);
  }

  /**
   * Runs `fn` and restores inventory exactly afterwards.
   * @template T
   * @param {() => T} fn
   * @returns {T}
   */
  simulate(fn) {
    return this.api().dryRun(fn);
  }
}
