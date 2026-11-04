import { serialKey } from '../domain/item.mjs';
import { newMovement } from '../domain/movement.mjs';
import { compareCodePoints } from '../support/strings.mjs';

/**
 * All the data of one organisation (doc §2.7, §8).
 *
 * Maps are used rather than plain objects so that identifiers such as
 * `__proto__` or `constructor` (valid per §2.3) are ordinary keys.
 */
export class OrganizationBook {
  constructor() {
    /** @type {Map<string, import('../domain/category.mjs').Category>} */
    this.categories = new Map();
    /** @type {Map<string, import('../domain/item.mjs').Item>} */
    this.items = new Map();
    /** @type {Map<string, import('../domain/maintenance-plan.mjs').MaintenancePlan>} */
    this.plans = new Map();
    /** @type {import('../domain/movement.mjs').Movement[]} */
    this.movements = [];
    /** Number of movements created so far (last used sequence). */
    this.movementSequence = 0;
    /** @type {Map<string, string>} serial key (ASCII upper case) to item_id */
    this.serialOwners = new Map();
  }

  /**
   * Stores (or replaces) an item and keeps the serial index in step.
   * @param {import('../domain/item.mjs').Item} item
   */
  putItem(item) {
    const previous = this.items.get(item.item_id);
    if (previous !== undefined && previous.serial !== null) {
      this.serialOwners.delete(serialKey(previous.serial));
    }
    this.items.set(item.item_id, item);
    if (item.serial !== null) {
      this.serialOwners.set(serialKey(item.serial), item.item_id);
    }
  }

  /**
   * @param {string} categoryId
   * @returns {import('../domain/category.mjs').Category | undefined}
   */
  findCategory(categoryId) {
    return this.categories.get(categoryId);
  }

  /**
   * @param {string} itemId
   * @returns {import('../domain/item.mjs').Item | undefined}
   */
  findItem(itemId) {
    return this.items.get(itemId);
  }

  /**
   * @param {string} planId
   * @returns {import('../domain/maintenance-plan.mjs').MaintenancePlan | undefined}
   */
  findPlan(planId) {
    return this.plans.get(planId);
  }

  /**
   * Items sorted by identifier (code points).
   * @returns {import('../domain/item.mjs').Item[]}
   */
  itemsInIdOrder() {
    return Array.from(this.items.values()).sort((a, b) => compareCodePoints(a.item_id, b.item_id));
  }

  /**
   * Plans of one item, in creation order.
   * @param {string} itemId
   * @returns {import('../domain/maintenance-plan.mjs').MaintenancePlan[]}
   */
  plansOfItem(itemId) {
    return Array.from(this.plans.values()).filter((plan) => plan.item_id === itemId);
  }

  /**
   * Identifier of the item holding a serial (ASCII upper-case match), or null.
   * @param {string} serial
   * @returns {string | null}
   */
  serialHolder(serial) {
    return this.serialOwners.get(serialKey(serial)) ?? null;
  }

  /**
   * Number of items per direct category.
   * @returns {Map<string, number>}
   */
  itemCountsByCategory() {
    const counts = new Map();
    for (const item of this.items.values()) {
      counts.set(item.category_id, (counts.get(item.category_id) ?? 0) + 1);
    }
    return counts;
  }

  /**
   * Appends a movement with the next sequence number of the organisation.
   * @param {Omit<Parameters<typeof newMovement>[0], 'sequence'>} spec
   * @returns {import('../domain/movement.mjs').Movement}
   */
  appendMovement(spec) {
    this.movementSequence += 1;
    const movement = newMovement({ ...spec, sequence: this.movementSequence });
    this.movements.push(movement);
    return movement;
  }
}
