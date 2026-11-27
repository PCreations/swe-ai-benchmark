/**
 * Snapshot of the whole ledger state (§7). Organisations, accounts and entries are written as
 * lists (in a stable order) so that any identifier survives a JSON round trip.
 */
import { LedgerStore } from '../domain/ledger-store.mjs';
import { createOrganizationState } from '../domain/organization.mjs';
import { decodeAccount, decodeEntry, encodeAccount, encodeEntry } from './record-codec.mjs';

/** Version of the snapshot layout. */
export const LEDGER_SNAPSHOT_VERSION = 1;

/**
 * @param {string} org
 * @param {OrganizationState} organization
 * @returns {object}
 */
export function encodeOrganization(org, organization) {
  return {
    org,
    next_number: organization.nextNumber,
    closed_through: organization.closedThrough,
    accounts: [...organization.accounts.values()].map((account) => encodeAccount(account)),
    entries: [...organization.entries.values()].map((entry) => encodeEntry(entry)),
  };
}

/**
 * @param {any} json
 * @returns {OrganizationState}
 */
export function decodeOrganization(json) {
  const organization = createOrganizationState();
  organization.nextNumber = json.next_number;
  organization.closedThrough = json.closed_through;
  for (const account of json.accounts) {
    organization.accounts.set(account.code, decodeAccount(account));
  }
  for (const entry of json.entries) {
    organization.entries.set(entry.entry_id, decodeEntry(entry));
  }
  return organization;
}

/**
 * JSON-serialisable snapshot of the store.
 * @param {LedgerStore} store
 * @returns {object}
 */
export function encodeLedgerStore(store) {
  return {
    version: LEDGER_SNAPSHOT_VERSION,
    organizations: store.organizationIds().map((org) => encodeOrganization(org, store.organizations.get(org))),
  };
}

/**
 * Rebuilds a store from a snapshot; `undefined` (first start) gives an empty store.
 * @param {any} snapshot
 * @returns {LedgerStore}
 */
export function decodeLedgerStore(snapshot) {
  const store = new LedgerStore();
  for (const json of snapshot?.organizations ?? []) {
    store.organizations.set(json.org, decodeOrganization(json));
  }
  return store;
}
