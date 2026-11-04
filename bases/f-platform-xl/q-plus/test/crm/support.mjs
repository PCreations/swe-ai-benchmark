// Test support for the crm module: module factory, request helper and the seed of the
// example flow of the doc (§6).
import { createModule } from '../../src/modules/crm/index.mjs';

export const T0 = '2026-03-02T09:00:00Z';

export function newCrm(initialState) {
  let dirty = 0;
  const module = createModule({
    initialState,
    markDirty() { dirty += 1; },
    resolveModule() { throw new Error('crm depends on no module'); },
  });
  return {
    module,
    dirtyCount: () => dirty,
    call(op, args, at = T0) {
      return module.handlers[op](args, { id: 'r', period: null, at, op, args });
    },
  };
}

export function reload(crm) {
  return newCrm(JSON.parse(JSON.stringify(crm.module.snapshot())));
}

export function assertOk(response) {
  if (!response.ok) {
    throw new Error(`expected ok, got ${JSON.stringify(response)}`);
  }
  return response;
}

// Requests 1 to 6 of the example flow: CO1, then C1..C4.
export function seedContacts(crm) {
  assertOk(crm.call('crm.create_company', { org: 'acme', company_id: 'CO1', name: '  Durand   Industries ', domain: 'WWW.Durand-Ind.FR' }, '2026-03-02T09:00:00Z'));
  assertOk(crm.call('crm.create_contact', { org: 'acme', contact_id: 'C1', first_name: 'Hélène', last_name: 'Durand', email: ' Helene.Durand+crm@Durand-Ind.fr ', phone: '06 12 34 56 78', tags: ['VIP', 'prospect', 'vip'] }, '2026-03-02T09:02:00Z'));
  assertOk(crm.call('crm.create_contact', { org: 'acme', contact_id: 'C2', first_name: 'helene', last_name: 'DURAND', email: 'helene.durand@durand-ind.fr', country: 'BE' }, '2026-03-02T09:03:00Z'));
  assertOk(crm.call('crm.create_contact', { org: 'acme', contact_id: 'C3', first_name: 'Durand', last_name: 'Hélène', phone: '+33 6 12 34 56 78' }, '2026-03-02T09:04:00Z'));
  assertOk(crm.call('crm.create_contact', { org: 'acme', contact_id: 'C4', first_name: 'Henri', last_name: 'Durand', email: 'h.durand@gmail.com' }, '2026-03-02T09:05:00Z'));
  return crm;
}

// Requests 12 to 15 of the example flow: D1, D2, the call on C2, the merge C2 -> C1.
export function seedDealsAndMerge(crm) {
  assertOk(crm.call('crm.create_deal', { org: 'acme', deal_id: 'D1', contact_id: 'C2', title: 'Licence annuelle', amount_cents: 1250050, expected_close: '2026-04-30' }, '2026-03-02T09:10:00Z'));
  assertOk(crm.call('crm.create_deal', { org: 'acme', deal_id: 'D2', contact_id: 'C1', title: 'Audit', amount_cents: 333333, stage: 'proposal' }, '2026-03-02T09:11:00Z'));
  assertOk(crm.call('crm.log_activity', { org: 'acme', contact_id: 'C2', kind: 'call', subject: 'Premier appel', deal_id: 'D1', occurred_at: '2026-03-01T15:00:00Z' }, '2026-03-02T09:12:00Z'));
  assertOk(crm.call('crm.merge_contacts', { org: 'acme', primary_id: 'C1', secondary_id: 'C2', prefer: ['email'] }, '2026-03-02T09:13:00Z'));
  return crm;
}

export function seededCrm() {
  return seedContacts(newCrm(undefined));
}

// Minimal contact creation in org `o`.
export function addContact(crm, contactId, extra = {}, at = T0) {
  return assertOk(crm.call('crm.create_contact', { org: 'o', contact_id: contactId, first_name: 'Ann', last_name: 'Lee', email: `${contactId.toLowerCase()}@x.org`, ...extra }, at));
}

export function addDeal(crm, dealId, contactId, extra = {}, at = T0) {
  return assertOk(crm.call('crm.create_deal', { org: 'o', deal_id: dealId, contact_id: contactId, title: 'Deal', amount_cents: 1000, ...extra }, at));
}
