import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, reload, seedInvoice, seedU1, sendInvoice } from '../notifications-harness.mjs';

test('persistence: reloaded module answers identically and keeps counters', () => {
  const original = createHarness();
  seedInvoice(original.call);
  seedU1(original.call);
  sendInvoice(original.call, 'n1', '2026-03-02T22:30:00Z');
  sendInvoice(original.call, 'n2', '2026-03-02T22:40:00Z');
  original.call('notifications.flush', { org: 'acme' }, '2026-03-03T07:00:00Z');
  const copy = reload(original);
  for (const [op, args] of [
    ['notifications.list_notifications', { org: 'acme' }],
    ['notifications.get_notification', { org: 'acme', notification_id: 'n2' }],
    ['notifications.get_digest', { org: 'acme', digest_id: 'DG-000001' }],
    ['notifications.get_preferences', { org: 'acme', recipient: 'u1' }],
    ['notifications.get_template', { org: 'acme', template_id: 'invoice_due' }],
  ]) {
    assert.deepEqual(copy.call(op, args), original.call(op, args), op);
  }
  const preview = { org: 'acme', template_id: 'invoice_due', locale: 'en', vars: { ref: 'r', name: 'A', count: 2, amount: 5, due: '2026-01-01' } };
  assert.deepEqual(copy.call('notifications.preview', preview), original.call('notifications.preview', preview));
  sendInvoice(copy.call, 'n3', '2026-03-03T22:30:00Z');
  assert.deepEqual(copy.call('notifications.list_notifications', { org: 'acme', cursor: '2' }).items.map((i) => i.notification_id), ['n3']);
  assert.equal(copy.call('notifications.flush', { org: 'acme' }, '2026-03-04T07:00:00Z').digests[0].digest_id, 'DG-000002');
});

test('persistence: reads and failures never mark dirty nor create organisations', () => {
  const harness = createHarness();
  harness.call('notifications.get_preferences', { org: 'ghost', recipient: 'r' });
  harness.call('notifications.flush', { org: 'ghost' });
  harness.call('notifications.send', { org: 'ghost', notification_id: 'n', recipient: 'r', template_id: 't', vars: {} });
  harness.call('notifications.set_preferences', { org: 'ghost', recipient: 'r', categories: [{ category: 'security', channels: [], digest: 'immediate' }] });
  assert.equal(harness.dirtyCount(), 0);
  assert.deepEqual(harness.module.snapshot(), { format: 1, organisations: [] });
});

test('module contract: id, handlers and read api', () => {
  const { module, call } = createHarness();
  assert.equal(module.id, 'notifications');
  assert.equal(Object.keys(module.handlers).length, 14);
  seedInvoice(call);
  assert.equal(module.api.getTemplate({ org: 'acme', template_id: 'invoice_due' }).version, 1);
  assert.equal(module.api.listTemplates({ org: 'acme' }).items.length, 1);
  assert.equal(module.api.getPreferences({ org: 'acme', recipient: 'r' }).customized, false);
  assert.equal(module.api.preview({ org: 'acme', template_id: 'invoice_due', vars: {} }).error, 'FAILED_PRECONDITION');
  assert.equal(module.api.getNotification({ org: 'acme', notification_id: 'x' }).error, 'NOT_FOUND');
  assert.deepEqual(module.api.listNotifications({ org: 'acme' }).items, []);
  assert.equal(module.api.getDigest({ org: 'acme', digest_id: 'DG-000001' }).error, 'NOT_FOUND');
});
