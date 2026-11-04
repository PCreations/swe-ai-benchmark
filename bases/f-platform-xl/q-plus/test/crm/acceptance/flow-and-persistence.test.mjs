import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createModule } from '../../../src/modules/crm/index.mjs';
import { newCrm, reload } from '../support.mjs';

// The 25 requests of the example flow (doc §6), with the documented result code.
const FLOW = [
  ['crm.create_company', '2026-03-02T09:00:00Z', { org: 'acme', company_id: 'CO1', name: '  Durand   Industries ', domain: 'WWW.Durand-Ind.FR' }, true],
  ['crm.create_company', '2026-03-02T09:01:00Z', { org: 'acme', company_id: 'CO2', name: 'Autre', domain: 'durand-ind.fr' }, 'CONFLICT'],
  ['crm.create_contact', '2026-03-02T09:02:00Z', { org: 'acme', contact_id: 'C1', first_name: 'Hélène', last_name: 'Durand', email: ' Helene.Durand+crm@Durand-Ind.fr ', phone: '06 12 34 56 78', tags: ['VIP', 'prospect', 'vip'] }, true],
  ['crm.create_contact', '2026-03-02T09:03:00Z', { org: 'acme', contact_id: 'C2', first_name: 'helene', last_name: 'DURAND', email: 'helene.durand@durand-ind.fr', country: 'BE' }, true],
  ['crm.create_contact', '2026-03-02T09:04:00Z', { org: 'acme', contact_id: 'C3', first_name: 'Durand', last_name: 'Hélène', phone: '+33 6 12 34 56 78' }, true],
  ['crm.create_contact', '2026-03-02T09:05:00Z', { org: 'acme', contact_id: 'C4', first_name: 'Henri', last_name: 'Durand', email: 'h.durand@gmail.com' }, true],
  ['crm.normalize', '2026-03-02T09:06:00Z', { org: 'acme', email: 'J.Doe+News@GoogleMail.com', phone: '0041 (0)79 123 45 67' }, true],
  ['crm.normalize', '2026-03-02T09:06:00Z', { org: 'acme', phone: '(212) 555-0100', country: 'US' }, true],
  ['crm.find_duplicates', '2026-03-02T09:07:00Z', { org: 'acme', contact_id: 'C1', min_score: 10 }, true],
  ['crm.scan_duplicates', '2026-03-02T09:08:00Z', { org: 'acme', min_score: 10, limit: 2 }, true],
  ['crm.scan_duplicates', '2026-03-02T09:08:00Z', { org: 'acme', min_score: 10, limit: 2, cursor: 'C1:C3' }, true],
  ['crm.create_deal', '2026-03-02T09:10:00Z', { org: 'acme', deal_id: 'D1', contact_id: 'C2', title: 'Licence annuelle', amount_cents: 1250050, expected_close: '2026-04-30' }, true],
  ['crm.create_deal', '2026-03-02T09:11:00Z', { org: 'acme', deal_id: 'D2', contact_id: 'C1', title: 'Audit', amount_cents: 333333, stage: 'proposal' }, true],
  ['crm.log_activity', '2026-03-02T09:12:00Z', { org: 'acme', contact_id: 'C2', kind: 'call', subject: 'Premier appel', deal_id: 'D1', occurred_at: '2026-03-01T15:00:00Z' }, true],
  ['crm.merge_contacts', '2026-03-02T09:13:00Z', { org: 'acme', primary_id: 'C1', secondary_id: 'C2', prefer: ['email'] }, true],
  ['crm.get_contact', '2026-03-02T09:14:00Z', { org: 'acme', contact_id: 'C2' }, true],
  ['crm.move_deal', '2026-03-02T09:15:00Z', { org: 'acme', deal_id: 'D1', stage: 'proposal' }, true],
  ['crm.move_deal', '2026-03-02T09:16:00Z', { org: 'acme', deal_id: 'D1', stage: 'lead' }, 'FAILED_PRECONDITION'],
  ['crm.move_deal', '2026-03-02T09:17:00Z', { org: 'acme', deal_id: 'D2', stage: 'lost', reason: 'price' }, true],
  ['crm.pipeline_summary', '2026-04-10T09:00:00Z', { org: 'acme' }, true],
  ['crm.list_activities', '2026-04-10T09:01:00Z', { org: 'acme', contact_id: 'C1', limit: 1 }, true],
  ['crm.list_activities', '2026-04-10T09:01:00Z', { org: 'acme', contact_id: 'C1', limit: 1, cursor: 'ACT-000002' }, true],
  ['crm.search_contacts', '2026-04-10T09:02:00Z', { org: 'acme', query: 'dur he' }, true],
  ['crm.search_contacts', '2026-04-10T09:02:00Z', { org: 'acme', query: '6 12 34', status: 'any', sort: 'last_activity', limit: 1 }, true],
  ['crm.update_contact', '2026-04-10T09:03:00Z', { org: 'acme', contact_id: 'C3', phone: null }, 'FAILED_PRECONDITION'],
];

function replay(steps, restartEvery) {
  let crm = newCrm();
  return steps.map(([op, at, args], index) => {
    if (restartEvery && index > 0 && index % restartEvery === 0) {
      crm = reload(crm);
    }
    return crm.call(op, args, at);
  });
}

test('example flow (§6): every documented result code', () => {
  const responses = replay(FLOW, 0);
  FLOW.forEach(([op, , , expected], index) => {
    const got = responses[index];
    assert.equal(got.ok ? true : got.error, expected, `#${index + 1} ${op}`);
  });
  assert.equal(responses[11].deal.weighted_cents, 125005);
});

test('persistence: restarting after every request gives the same responses (§7)', () => {
  const straight = replay(FLOW, 0);
  for (const every of [1, 3, 7]) {
    assert.deepEqual(replay(FLOW, every), straight, `restart every ${every}`);
  }
});

test('persistence: the snapshot is JSON, deterministic, and reloads as an equivalent module', () => {
  const crm = newCrm();
  for (const [op, at, args] of FLOW) {
    crm.call(op, args, at);
  }
  const snapshot = crm.module.snapshot();
  assert.deepEqual(JSON.parse(JSON.stringify(snapshot)), snapshot);
  const reloaded = reload(crm);
  assert.deepEqual(reloaded.module.snapshot(), snapshot);
  assert.equal(reloaded.call('crm.log_activity', { org: 'acme', contact_id: 'C1', kind: 'note', subject: 'n' }, '2026-05-01T00:00:00Z').activity.activity_id, 'ACT-000003');
});

test('module contract: id, sixteen handlers, api, markDirty only after successful writes', () => {
  let dirty = 0;
  const module = createModule({ initialState: undefined, markDirty() { dirty += 1; }, resolveModule() {} });
  assert.equal(module.id, 'crm');
  assert.equal(Object.keys(module.handlers).length, 16);
  assert.equal(typeof module.api, 'object');
  module.handlers['crm.normalize']({ org: 'o', email: 'a@b.fr' }, { at: '2026-01-01T00:00:00Z' });
  module.handlers['crm.create_company']({ org: 'o' }, { at: '2026-01-01T00:00:00Z' });
  assert.equal(dirty, 0);
  module.handlers['crm.create_company']({ org: 'o', company_id: 'A', name: 'A' }, { at: '2026-01-01T00:00:00Z' });
  assert.equal(dirty, 1);
});

test('module contract: programming errors are not swallowed', () => {
  const module = createModule({ initialState: undefined, markDirty() {}, resolveModule() {} });
  assert.throws(() => module.handlers['crm.create_company']({ org: 'o', company_id: 'A', name: 'A' }, undefined), TypeError);
});

test('module contract: an empty or foreign initial state starts empty', () => {
  for (const initialState of [undefined, null, {}, { orgs: 'nope' }]) {
    const module = createModule({ initialState, markDirty() {}, resolveModule() {} });
    assert.deepEqual(module.snapshot().orgs, []);
  }
});
