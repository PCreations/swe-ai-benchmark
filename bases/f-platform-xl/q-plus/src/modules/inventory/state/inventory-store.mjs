import { OrganizationBook } from './organization-book.mjs';
import { decodeInventoryState, encodeInventoryState } from './state-codec.mjs';

/**
 * Holder of the module state: one {@link OrganizationBook} per organisation.
 *
 * Reads of an unknown organisation see an empty book that is not stored, so
 * that a read (or a failed write) never creates an organisation.
 */
export class InventoryStore {
  /**
   * @param {object | undefined} initialState snapshot read back at start-up
   * @param {() => void} onWrite called after every committed write
   */
  constructor(initialState, onWrite) {
    this.organizations = decodeInventoryState(initialState);
    this.onWrite = onWrite;
    this.dryRunDepth = 0;
  }

  /**
   * Book of `org` for reading (an empty, detached book when unknown).
   * @param {string} org
   * @returns {OrganizationBook}
   */
  read(org) {
    return this.organizations.get(org) ?? new OrganizationBook();
  }

  /**
   * Book of `org` for writing (created when unknown). Call only once every
   * control has passed.
   * @param {string} org
   * @returns {OrganizationBook}
   */
  write(org) {
    let book = this.organizations.get(org);
    if (book === undefined) {
      book = new OrganizationBook();
      this.organizations.set(org, book);
    }
    return book;
  }

  /**
   * Signals a committed write to the application (not during a dry run,
   * whose effects are rolled back anyway).
   */
  committed() {
    if (this.dryRunDepth === 0) {
      this.onWrite();
    }
  }

  /**
   * JSON snapshot of the whole state.
   * @returns {object}
   */
  snapshot() {
    return encodeInventoryState(this.organizations);
  }

  /**
   * Runs `body`, then restores the state exactly as it was before (doc §9.1
   * `dryRun`), movement counters included, even if `body` throws.
   * @template T
   * @param {() => T} body
   * @returns {T}
   */
  withRollback(body) {
    const saved = this.snapshot();
    this.dryRunDepth += 1;
    try {
      return body();
    } finally {
      this.dryRunDepth -= 1;
      this.organizations = decodeInventoryState(saved);
    }
  }
}
