import { test } from 'node:test';
import assert from 'node:assert/strict';
import { assessDuplicate, duplicateLevel } from '../../../src/modules/crm/domain/duplicate-scoring.mjs';
import { nameCriterionOf } from '../../../src/modules/crm/domain/name-matching.mjs';
import { mergedPrimaryFields } from '../../../src/modules/crm/domain/merge-policy.mjs';
import { classifyTransition, moveRejection } from '../../../src/modules/crm/domain/deal-transitions.mjs';
import { countOverdueDeals, countStaleDeals, stageTotals, winRateBasisPoints } from '../../../src/modules/crm/domain/pipeline-summary.mjs';
import { weightedCents } from '../../../src/modules/crm/domain/money.mjs';
import { PIPELINE_STAGES } from '../../../src/modules/crm/domain/stages.mjs';
import { formatActivityId } from '../../../src/modules/crm/domain/activity-record.mjs';
import { compareLastActivity, contactComparator } from '../../../src/modules/crm/domain/listing-orders.mjs';
import { isPhoneQuery, queryModeOf } from '../../../src/modules/crm/domain/search-query.mjs';
import { parsePairCursor } from '../../../src/modules/crm/domain/duplicate-pairs.mjs';

function person(first, last, extra = {}) {
  return { first_name: first, last_name: last, email: null, phone: null, company_id: null, ...extra };
}

test('name criteria: first true wins, empty folds disable them', () => {
  assert.equal(nameCriterionOf(person('Hélène', 'Durand'), person('helene', 'DURAND')), 'name');
  assert.equal(nameCriterionOf(person('Anne', 'Anne'), person('Anne', 'Anne')), 'name');
  assert.equal(nameCriterionOf(person('Durand', 'Hélène'), person('Hélène', 'Durand')), 'name_swapped');
  assert.equal(nameCriterionOf(person('Henri', 'Durand'), person('Hélène', 'Durand')), 'last_name_initial');
  assert.equal(nameCriterionOf(person('Paul', 'Durand'), person('Hélène', 'Durand')), 'last_name');
  assert.equal(nameCriterionOf(person('Paul', 'Martin'), person('Hélène', 'Durand')), null);
  assert.equal(nameCriterionOf(person('ß', 'Durand'), person('ß', 'Durand')), null);
});

test('duplicate score: symmetric, levels, e-mail keys', () => {
  const a = person('A', 'B', { email: 'j.doe@gmail.com' });
  const b = person('C', 'D', { email: 'jdoe+x@googlemail.com' });
  assert.deepEqual(assessDuplicate(a, b), { score: 50, level: 'medium', reasons: ['email'] });
  assert.deepEqual(assessDuplicate(b, a), assessDuplicate(a, b));
  assert.equal(duplicateLevel(80), 'high');
  assert.equal(duplicateLevel(79), 'medium');
  assert.equal(duplicateLevel(49), 'low');
  assert.deepEqual(assessDuplicate(person('A', 'B'), person('C', 'D')), { score: 0, level: 'low', reasons: [] });
});

test('merge policy: prefer and fallbacks', () => {
  const p = { ...person('P', 'P', { email: null, phone: '+1', company_id: 'K' }), country: 'US', tags: ['x'], created_at: '2026-01-02T00:00:00Z' };
  const s = { ...person('S', 'S', { email: 's@x.fr', phone: '+2', company_id: null }), country: 'FR', tags: ['a'], created_at: '2026-01-03T00:00:00Z' };
  const merged = mergedPrimaryFields(p, s, ['company_id', 'phone'], '2026-02-01T00:00:00Z');
  assert.deepEqual(merged, {
    first_name: 'P', last_name: 'P', email: 's@x.fr', phone: '+2', company_id: 'K', country: 'FR', tags: ['a', 'x'],
    created_at: '2026-01-02T00:00:00Z', last_activity_at: '2026-02-01T00:00:00Z', updated_at: '2026-02-01T00:00:00Z',
  });
});

test('deal transitions: rejections and names', () => {
  assert.equal(moveRejection('won', 'won', 5), 'FAILED_PRECONDITION');
  assert.equal(moveRejection('lead', 'lead', 5), 'CONFLICT');
  assert.equal(moveRejection('lost', 'won', 5), 'FAILED_PRECONDITION');
  assert.equal(moveRejection('negotiation', 'qualified', 5), 'FAILED_PRECONDITION');
  assert.equal(moveRejection('negotiation', 'proposal', 5), null);
  assert.equal(moveRejection('lead', 'negotiation', 5), null);
  assert.equal(moveRejection('lead', 'won', 0), 'FAILED_PRECONDITION');
  assert.equal(moveRejection('lost', 'lead', 0), null);
  assert.equal(classifyTransition('lost', 'lost'), 'lost');
  assert.equal(classifyTransition('lost', 'negotiation'), 'reopened');
  assert.equal(classifyTransition('lead', 'proposal'), 'forward');
  assert.equal(classifyTransition('proposal', 'qualified'), 'backward');
});

test('money and pipeline helpers', () => {
  assert.equal(weightedCents(333333, 50), 166667);
  assert.equal(weightedCents(1, 50), 1);
  assert.equal(weightedCents(10_000_000_000, 75), 7_500_000_000);
  assert.equal(winRateBasisPoints(1, 2), 3333);
  assert.equal(winRateBasisPoints(0, 0), null);
  const deals = [{ stage: 'lead', amount_cents: 5 }, { stage: 'lead', amount_cents: 5 }];
  assert.deepEqual(stageTotals(PIPELINE_STAGES[0], deals), { stage: 'lead', count: 2, amount_cents: 10, probability_pct: 10, weighted_cents: 1 });
  const open = [{ updated_at: '2026-03-01T00:00:00Z', expected_close: '2026-03-30' }, { updated_at: '2026-03-01T00:00:01Z', expected_close: '2026-03-31' }];
  assert.equal(countStaleDeals(open, '2026-03-31T00:00:00Z'), 1);
  assert.equal(countOverdueDeals(open, '2026-03-31T12:00:00Z'), 1);
});

test('activity ids and listing orders', () => {
  assert.equal(formatActivityId(1), 'ACT-000001');
  assert.equal(formatActivityId(1000000), 'ACT-1000000');
  assert.ok(compareLastActivity(null, '2026-01-01T00:00:00Z') > 0);
  assert.ok(compareLastActivity('2026-01-01T00:00:00Z', null) < 0);
  assert.equal(compareLastActivity(null, null), 0);
  assert.ok(compareLastActivity('2026-01-02T00:00:00Z', '2026-01-01T00:00:00Z') < 0);
  const byName = contactComparator('name');
  assert.ok(byName({ last_name: 'Ábel', first_name: 'Z', contact_id: 'B' }, { last_name: 'abel', first_name: 'z', contact_id: 'A' }) > 0);
});

test('search query modes and pair cursors', () => {
  assert.equal(queryModeOf('a@b'), 'email');
  assert.equal(queryModeOf('+33 (6) 12'), 'phone');
  assert.equal(queryModeOf('123'), 'name');
  assert.equal(isPhoneQuery('12-34'), true);
  assert.equal(isPhoneQuery('12a34'), false);
  assert.deepEqual(parsePairCursor('A:B'), { a: 'A', b: 'B' });
  assert.equal(parsePairCursor('B:A'), null);
  assert.equal(parsePairCursor('A::B'), null);
});
