import { compareCodePoints } from '../support/strings.mjs';
import { OrganizationBook } from './organization-book.mjs';

/**
 * JSON encoding of the inventory state (doc §8).
 *
 * Shape: `{ version: 1, organizations: [ { org, categories: [...],
 * items: [...], plans: [...], movements: [...], movement_sequence } ] }`.
 * Arrays (rather than objects keyed by identifier) keep the encoding safe
 * for any identifier and make the snapshot deterministic.
 */

const STATE_FORMAT_VERSION = 1;

/**
 * Deep copy of a JSON-compatible record.
 * @template T
 * @param {T} record
 * @returns {T}
 */
function copyRecord(record) {
  return JSON.parse(JSON.stringify(record));
}

/**
 * @param {Map<string, object>} map
 * @returns {object[]}
 */
function encodeMapValues(map) {
  return Array.from(map.values(), copyRecord);
}

/**
 * @param {object[]} records
 * @param {string} key identifier field
 * @returns {Map<string, object>}
 */
function decodeMapValues(records, key) {
  return new Map(records.map((record) => [record[key], copyRecord(record)]));
}

/**
 * Encodes one organisation book.
 * @param {string} org
 * @param {OrganizationBook} book
 * @returns {object}
 */
function encodeBook(org, book) {
  return {
    org,
    categories: encodeMapValues(book.categories),
    items: encodeMapValues(book.items),
    plans: encodeMapValues(book.plans),
    movements: book.movements.map(copyRecord),
    movement_sequence: book.movementSequence,
  };
}

/**
 * Decodes one organisation book.
 * @param {object} encoded
 * @returns {OrganizationBook}
 */
function decodeBook(encoded) {
  const book = new OrganizationBook();
  book.categories = decodeMapValues(encoded.categories ?? [], 'category_id');
  for (const item of encoded.items ?? []) {
    book.putItem(copyRecord(item));
  }
  book.plans = decodeMapValues(encoded.plans ?? [], 'plan_id');
  book.movements = (encoded.movements ?? []).map(copyRecord);
  book.movementSequence = encoded.movement_sequence ?? book.movements.length;
  return book;
}

/**
 * Encodes every organisation, sorted by `org`.
 * @param {Map<string, OrganizationBook>} organizations
 * @returns {object}
 */
export function encodeInventoryState(organizations) {
  const orgs = Array.from(organizations.keys()).sort(compareCodePoints);
  return {
    version: STATE_FORMAT_VERSION,
    organizations: orgs.map((org) => encodeBook(org, organizations.get(org))),
  };
}

/**
 * Decodes a snapshot; `undefined` or `null` gives an empty state.
 * @param {object | undefined | null} encoded
 * @returns {Map<string, OrganizationBook>}
 */
export function decodeInventoryState(encoded) {
  const organizations = new Map();
  for (const entry of encoded?.organizations ?? []) {
    organizations.set(entry.org, decodeBook(entry));
  }
  return organizations;
}
