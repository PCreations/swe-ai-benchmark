import { test } from 'node:test';
import assert from 'node:assert/strict';
import { addContact, addDeal, newCrm, seedDealsAndMerge, seededCrm } from '../support.mjs';

function dealCrm() {
  const crm = newCrm();
  addContact(crm, 'C');
  return crm;
}

test('crm.create_deal: doc example D2 and flow D1', () => {
  const crm = seededCrm();
  const d1 = crm.call('crm.create_deal', { org: 'acme', deal_id: 'D1', contact_id: 'C2', title: 'Licence annuelle', amount_cents: 1250050, expected_close: '2026-04-30' }, '2026-03-02T09:10:00Z');
  assert.equal(d1.deal.stage, 'lead');
  assert.equal(d1.deal.weighted_cents, 125005);
  assert.equal(d1.deal.company_id, 'CO1');
  assert.deepEqual(crm.call('crm.create_deal', { org: 'acme', deal_id: 'D2', contact_id: 'C1', title: 'Audit', amount_cents: 333333, stage: 'proposal' }, '2026-03-02T09:11:00Z'), {
    ok: true,
    deal: { deal_id: 'D2', contact_id: 'C1', company_id: 'CO1', title: 'Audit', amount_cents: 333333, stage: 'proposal', probability_pct: 50, weighted_cents: 166667, expected_close: null, lost_reason: null, created_at: '2026-03-02T09:11:00Z', updated_at: '2026-03-02T09:11:00Z', closed_at: null, history: [{ stage: 'proposal', at: '2026-03-02T09:11:00Z', amount_cents: 333333 }] },
  });
});

test('crm.create_deal: company_id is a copy, never recomputed', () => {
  const crm = newCrm();
  crm.call('crm.create_company', { org: 'o', company_id: 'K', name: 'K' });
  addContact(crm, 'C', { company_id: 'K' });
  addDeal(crm, 'D', 'C');
  crm.call('crm.update_contact', { org: 'o', contact_id: 'C', company_id: null });
  assert.equal(crm.call('crm.get_deal', { org: 'o', deal_id: 'D' }).deal.company_id, 'K');
});

test('crm.create_deal: INVALID_ARGUMENT', () => {
  const crm = dealCrm();
  const base = { org: 'o', deal_id: 'D', contact_id: 'C', title: 'T', amount_cents: 1 };
  for (const args of [
    { ...base, stage: 'won' },
    { ...base, stage: 'lost' },
    { ...base, amount_cents: -1 },
    { ...base, amount_cents: 10_000_000_001 },
    { ...base, amount_cents: 1.5 },
    { ...base, expected_close: '2026-02-30' },
    { ...base, title: '' },
    { ...base, contact_id: undefined, x: 1 },
  ]) {
    assert.equal(crm.call('crm.create_deal', args).error, 'INVALID_ARGUMENT', JSON.stringify(args));
  }
  assert.equal(crm.call('crm.create_deal', { ...base, amount_cents: 10_000_000_000 }).ok, true);
});

test('crm.create_deal: ALREADY_EXISTS, NOT_FOUND, FAILED_PRECONDITION, OUT_OF_RANGE', () => {
  const crm = dealCrm();
  addContact(crm, 'S');
  addDeal(crm, 'D', 'C');
  assert.equal(crm.call('crm.create_deal', { org: 'o', deal_id: 'D', contact_id: 'X', title: 'T', amount_cents: 1 }).error, 'ALREADY_EXISTS');
  assert.equal(crm.call('crm.create_deal', { org: 'o', deal_id: 'E', contact_id: 'X', title: 'T', amount_cents: 1 }).error, 'NOT_FOUND');
  crm.call('crm.merge_contacts', { org: 'o', primary_id: 'C', secondary_id: 'S' });
  assert.equal(crm.call('crm.create_deal', { org: 'o', deal_id: 'E', contact_id: 'S', title: 'T', amount_cents: 1 }).error, 'FAILED_PRECONDITION');
  const late = { org: 'o', deal_id: 'E', contact_id: 'C', title: 'T', amount_cents: 1, expected_close: '2026-03-01' };
  assert.equal(crm.call('crm.create_deal', late, '2026-03-02T00:00:00Z').error, 'OUT_OF_RANGE');
  assert.equal(crm.call('crm.create_deal', { ...late, expected_close: '2026-03-02' }, '2026-03-02T23:59:59Z').ok, true);
});

test('crm.move_deal: doc examples', () => {
  const crm = seedDealsAndMerge(seededCrm());
  const forward = crm.call('crm.move_deal', { org: 'acme', deal_id: 'D1', stage: 'proposal' }, '2026-03-02T09:15:00Z');
  assert.deepEqual(forward, { ok: true, deal: { deal_id: 'D1', contact_id: 'C1', company_id: 'CO1', title: 'Licence annuelle', amount_cents: 1250050, stage: 'proposal', probability_pct: 50, weighted_cents: 625025, expected_close: '2026-04-30', lost_reason: null, created_at: '2026-03-02T09:10:00Z', updated_at: '2026-03-02T09:15:00Z', closed_at: null, history: [{ stage: 'lead', at: '2026-03-02T09:10:00Z', amount_cents: 1250050 }, { stage: 'proposal', at: '2026-03-02T09:15:00Z', amount_cents: 1250050 }] }, transition: 'forward' });
  assert.deepEqual(crm.call('crm.move_deal', { org: 'acme', deal_id: 'D1', stage: 'lead' }, '2026-03-02T09:16:00Z'), { ok: false, error: 'FAILED_PRECONDITION' });
  assert.deepEqual(crm.call('crm.move_deal', { org: 'acme', deal_id: 'D2', stage: 'lost', reason: 'price' }, '2026-03-02T09:17:00Z'), { ok: true, deal: { deal_id: 'D2', contact_id: 'C1', company_id: 'CO1', title: 'Audit', amount_cents: 333333, stage: 'lost', probability_pct: 0, weighted_cents: 0, expected_close: null, lost_reason: 'price', created_at: '2026-03-02T09:11:00Z', updated_at: '2026-03-02T09:17:00Z', closed_at: '2026-03-02T09:17:00Z', history: [{ stage: 'proposal', at: '2026-03-02T09:11:00Z', amount_cents: 333333 }, { stage: 'lost', at: '2026-03-02T09:17:00Z', amount_cents: 333333 }] }, transition: 'lost' });
});

test('crm.move_deal: backward one step, reopen from lost, win with new amount', () => {
  const crm = dealCrm();
  addDeal(crm, 'D', 'C', { stage: 'negotiation' });
  assert.equal(crm.call('crm.move_deal', { org: 'o', deal_id: 'D', stage: 'proposal' }).transition, 'backward');
  const lost = crm.call('crm.move_deal', { org: 'o', deal_id: 'D', stage: 'lost', reason: 'other' }, '2026-03-03T00:00:00Z');
  assert.equal(lost.deal.closed_at, '2026-03-03T00:00:00Z');
  const reopened = crm.call('crm.move_deal', { org: 'o', deal_id: 'D', stage: 'lead' }, '2026-03-04T00:00:00Z');
  assert.equal(reopened.transition, 'reopened');
  assert.equal(reopened.deal.closed_at, null);
  assert.equal(reopened.deal.lost_reason, null);
  const won = crm.call('crm.move_deal', { org: 'o', deal_id: 'D', stage: 'won', amount_cents: 5000 }, '2026-03-05T00:00:00Z');
  assert.equal(won.transition, 'won');
  assert.equal(won.deal.amount_cents, 5000);
  assert.equal(won.deal.weighted_cents, 5000);
  assert.deepEqual(won.deal.history.map((h) => [h.stage, h.amount_cents]), [['negotiation', 1000], ['proposal', 1000], ['lost', 1000], ['lead', 1000], ['won', 5000]]);
});

test('crm.move_deal: INVALID_ARGUMENT on reason rules and shape', () => {
  const crm = dealCrm();
  addDeal(crm, 'D', 'C');
  for (const args of [
    { org: 'o', deal_id: 'D', stage: 'lost' },
    { org: 'o', deal_id: 'D', stage: 'won', reason: 'price' },
    { org: 'o', deal_id: 'D', stage: 'lost', reason: 'bored' },
    { org: 'o', deal_id: 'D', stage: 'archived' },
    { org: 'o', deal_id: 'X', stage: 'qualified', amount_cents: -5 },
  ]) {
    assert.equal(crm.call('crm.move_deal', args).error, 'INVALID_ARGUMENT', JSON.stringify(args));
  }
});

test('crm.move_deal: NOT_FOUND, FAILED_PRECONDITION from won, CONFLICT, lost to won, zero amount', () => {
  const crm = dealCrm();
  assert.equal(crm.call('crm.move_deal', { org: 'o', deal_id: 'X', stage: 'won' }).error, 'NOT_FOUND');
  addDeal(crm, 'Z', 'C', { amount_cents: 0 });
  assert.equal(crm.call('crm.move_deal', { org: 'o', deal_id: 'Z', stage: 'won' }).error, 'FAILED_PRECONDITION');
  assert.equal(crm.call('crm.move_deal', { org: 'o', deal_id: 'Z', stage: 'won', amount_cents: 1 }).ok, true);
  assert.equal(crm.call('crm.move_deal', { org: 'o', deal_id: 'Z', stage: 'won' }).error, 'FAILED_PRECONDITION');
  assert.equal(crm.call('crm.move_deal', { org: 'o', deal_id: 'Z', stage: 'lead' }).error, 'FAILED_PRECONDITION');
  addDeal(crm, 'L', 'C');
  assert.equal(crm.call('crm.move_deal', { org: 'o', deal_id: 'L', stage: 'lead' }).error, 'CONFLICT');
  crm.call('crm.move_deal', { org: 'o', deal_id: 'L', stage: 'lost', reason: 'price' });
  assert.equal(crm.call('crm.move_deal', { org: 'o', deal_id: 'L', stage: 'lost', reason: 'other' }).error, 'CONFLICT');
  const dirty = crm.dirtyCount();
  assert.equal(crm.call('crm.move_deal', { org: 'o', deal_id: 'L', stage: 'won' }).error, 'FAILED_PRECONDITION');
  assert.equal(crm.dirtyCount(), dirty);
});

test('crm.get_deal: found, NOT_FOUND, INVALID_ARGUMENT', () => {
  const crm = dealCrm();
  addDeal(crm, 'D', 'C');
  assert.equal(crm.call('crm.get_deal', { org: 'o', deal_id: 'D' }).deal.probability_pct, 10);
  assert.equal(crm.call('crm.get_deal', { org: 'o', deal_id: 'E' }).error, 'NOT_FOUND');
  assert.equal(crm.call('crm.get_deal', { org: 'o' }).error, 'INVALID_ARGUMENT');
});

test('crm.pipeline_summary: doc example', () => {
  const crm = seedDealsAndMerge(seededCrm());
  crm.call('crm.move_deal', { org: 'acme', deal_id: 'D1', stage: 'proposal' }, '2026-03-02T09:15:00Z');
  crm.call('crm.move_deal', { org: 'acme', deal_id: 'D2', stage: 'lost', reason: 'price' }, '2026-03-02T09:17:00Z');
  assert.deepEqual(crm.call('crm.pipeline_summary', { org: 'acme' }, '2026-04-10T09:00:00Z'), {
    ok: true,
    stages: [
      { stage: 'lead', count: 0, amount_cents: 0, probability_pct: 10, weighted_cents: 0 },
      { stage: 'qualified', count: 0, amount_cents: 0, probability_pct: 25, weighted_cents: 0 },
      { stage: 'proposal', count: 1, amount_cents: 1250050, probability_pct: 50, weighted_cents: 625025 },
      { stage: 'negotiation', count: 0, amount_cents: 0, probability_pct: 75, weighted_cents: 0 },
      { stage: 'won', count: 0, amount_cents: 0, probability_pct: 100, weighted_cents: 0 },
      { stage: 'lost', count: 1, amount_cents: 333333, probability_pct: 0, weighted_cents: 0 },
    ],
    open_count: 1,
    open_amount_cents: 1250050,
    forecast_cents: 625025,
    won_count: 0,
    won_amount_cents: 0,
    lost_count: 1,
    lost_amount_cents: 333333,
    win_rate_bp: 0,
    stale_count: 1,
    overdue_count: 0,
  });
});

test('crm.pipeline_summary: rounding on stage totals, win rate, stale and overdue, filters', () => {
  const crm = newCrm();
  crm.call('crm.create_company', { org: 'o', company_id: 'K', name: 'K' });
  addContact(crm, 'C', { company_id: 'K' });
  addContact(crm, 'E');
  addDeal(crm, 'A', 'C', { amount_cents: 5, expected_close: '2026-03-10' }, '2026-03-01T00:00:00Z');
  addDeal(crm, 'B', 'C', { amount_cents: 5 }, '2026-03-01T00:00:01Z');
  addDeal(crm, 'W', 'E', { amount_cents: 7 });
  crm.call('crm.move_deal', { org: 'o', deal_id: 'W', stage: 'won' });
  const all = crm.call('crm.pipeline_summary', { org: 'o' }, '2026-03-31T00:00:00Z');
  assert.equal(all.stages[0].weighted_cents, 1);
  assert.equal(all.forecast_cents, 1);
  assert.equal(all.win_rate_bp, 10000);
  assert.equal(all.stale_count, 1);
  assert.equal(all.overdue_count, 1);
  const byCompany = crm.call('crm.pipeline_summary', { org: 'o', company_id: 'K', contact_id: 'C' }, '2026-03-31T00:00:00Z');
  assert.equal(byCompany.open_count, 2);
  assert.equal(byCompany.won_count, 0);
  assert.equal(byCompany.win_rate_bp, null);
  assert.equal(crm.call('crm.pipeline_summary', { org: 'o', contact_id: 'E' }).won_amount_cents, 7);
});

test('crm.pipeline_summary: empty organisation, NOT_FOUND, INVALID_ARGUMENT', () => {
  const crm = seedDealsAndMerge(seededCrm());
  const empty = crm.call('crm.pipeline_summary', { org: 'nobody' });
  assert.equal(empty.open_count, 0);
  assert.equal(empty.win_rate_bp, null);
  assert.equal(crm.call('crm.pipeline_summary', { org: 'acme', company_id: 'NOPE' }).error, 'NOT_FOUND');
  assert.equal(crm.call('crm.pipeline_summary', { org: 'acme', contact_id: 'NOPE' }).error, 'NOT_FOUND');
  assert.equal(crm.call('crm.pipeline_summary', { org: 'acme', contact_id: 'C2' }).open_count, 0);
  assert.equal(crm.call('crm.pipeline_summary', { org: 'acme', contact_id: null }).error, 'INVALID_ARGUMENT');
});
