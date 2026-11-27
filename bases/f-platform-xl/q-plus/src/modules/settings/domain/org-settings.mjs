import { emptyOverrideSlots } from './definitions/override-slots.mjs';
import { sealHistoryEntry } from './history/history-entry.mjs';

/**
 * Aggregate of one organisation: definitions, overrides, flags, history
 * and the history counter. Organisations are isolated from each other.
 */

export class OrgSettings {
  constructor() {
    /** @type {Map<string, Definition>} */
    this.definitions = new Map();
    /** @type {Map<string, OverrideSlots>} */
    this.overrides = new Map();
    /** @type {Map<string, Flag>} */
    this.flags = new Map();
    /** @type {HistoryEntry[]} */
    this.history = [];
    this.lastSeq = 0;
  }

  /**
   * @param {string} key
   * @returns {Definition|undefined}
   */
  findDefinition(key) {
    return this.definitions.get(key);
  }

  /**
   * Overrides of a setting (empty slots when none).
   * @param {string} key
   * @returns {OverrideSlots}
   */
  overridesOf(key) {
    return this.overrides.get(key) ?? emptyOverrideSlots();
  }

  /**
   * Stores a definition and, optionally, its overrides.
   * @param {Definition} definition
   * @param {OverrideSlots} [slots]
   */
  saveDefinition(definition, slots) {
    this.definitions.set(definition.key, definition);
    if (slots !== undefined) this.overrides.set(definition.key, slots);
  }

  /**
   * @param {string} name
   * @returns {Flag|undefined}
   */
  findFlag(name) {
    return this.flags.get(name);
  }

  /** @param {Flag} flag */
  saveFlag(flag) {
    this.flags.set(flag.flag, flag);
  }

  /**
   * Appends a history entry with the next sequence number.
   * @param {HistoryDraft} draft
   * @returns {HistoryEntry}
   */
  record(draft) {
    this.lastSeq += 1;
    const entry = sealHistoryEntry(draft, this.lastSeq);
    this.history.push(entry);
    return entry;
  }
}
