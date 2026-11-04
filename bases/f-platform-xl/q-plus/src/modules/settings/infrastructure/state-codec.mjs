import { OrgSettings } from '../domain/org-settings.mjs';
import { cloneJson } from '../shared/json-value.mjs';
import { encodeOverrideSlots, decodeOverrideSlots } from './override-codec.mjs';

/**
 * Snapshot format of the module (§9). Collections are written as arrays so
 * that no identifier is ever used as an object key.
 *
 * @typedef {object} OrgSnapshot
 * @property {string} org
 * @property {object[]} definitions
 * @property {{ key: string, entries: object[] }[]} overrides
 * @property {object[]} flags
 * @property {object[]} history
 * @property {number} last_seq
 *
 * @typedef {{ format: number, organisations: OrgSnapshot[] }} SettingsSnapshot
 */

/** Version of the snapshot format. */
export const SNAPSHOT_FORMAT = 1;

/**
 * @param {Iterable<[string, OrgSettings]>} organisations
 * @returns {SettingsSnapshot}
 */
export function encodeSettingsState(organisations) {
  const encoded = [];
  for (const [org, state] of organisations) encoded.push(encodeOrg(org, state));
  return { format: SNAPSHOT_FORMAT, organisations: encoded };
}

/**
 * @param {string} org
 * @param {OrgSettings} state
 * @returns {OrgSnapshot}
 */
function encodeOrg(org, state) {
  return {
    org,
    definitions: cloneJson([...state.definitions.values()]),
    overrides: [...state.overrides].map(([key, slots]) => ({ key, entries: encodeOverrideSlots(slots) })),
    flags: cloneJson([...state.flags.values()]),
    history: cloneJson(state.history),
    last_seq: state.lastSeq,
  };
}

/**
 * Rebuilds the organisations from a snapshot; `undefined` (first start)
 * yields no organisation.
 * @param {SettingsSnapshot|undefined} snapshot
 * @returns {Map<string, OrgSettings>}
 */
export function decodeSettingsState(snapshot) {
  const organisations = new Map();
  if (snapshot === undefined || snapshot === null) return organisations;
  for (const encoded of snapshot.organisations ?? []) {
    organisations.set(encoded.org, decodeOrg(encoded));
  }
  return organisations;
}

/**
 * @param {OrgSnapshot} encoded
 * @returns {OrgSettings}
 */
function decodeOrg(encoded) {
  const state = new OrgSettings();
  for (const definition of encoded.definitions) state.definitions.set(definition.key, cloneJson(definition));
  for (const item of encoded.overrides) state.overrides.set(item.key, decodeOverrideSlots(item.entries));
  for (const flag of encoded.flags) state.flags.set(flag.flag, cloneJson(flag));
  state.history = cloneJson(encoded.history);
  state.lastSeq = encoded.last_seq;
  return state;
}
