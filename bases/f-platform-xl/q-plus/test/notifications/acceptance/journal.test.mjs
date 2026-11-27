import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, seedInvoice, seedU1, sendInvoice, INVALID, NOT_FOUND, FAILED } from '../notifications-harness.mjs';

function journal() {
  const harness = createHarness();
  seedInvoice(harness.call);
  seedU1(harness.call);
  sendInvoice(harness.call, 'n1', '2026-03-02T22:30:00Z');
  sendInvoice(harness.call, 'n2', '2026-03-02T22:40:00Z');
  return harness;
}

test('cancel: doc example then nothing left to cancel', () => {
  const { call } = journal();
  assert.deepEqual(call('notifications.cancel', { org: 'acme', notification_id: 'n2' }), { ok: true, notification_id: 'n2', cancelled: ['email', 'sms'] });
  assert.deepEqual(call('notifications.cancel', { org: 'acme', notification_id: 'n2' }), FAILED);
  const n2 = call('notifications.get_notification', { org: 'acme', notification_id: 'n2' });
  assert.deepEqual(n2.deliveries.map((d) => [d.status, d.release_at]), [['cancelled', '2026-03-03T07:00:00Z'], ['cancelled', '2026-03-03T06:30:00Z'], ['sent', null]]);
});

test('cancel: NOT_FOUND and INVALID_ARGUMENT', () => {
  const { call } = journal();
  assert.deepEqual(call('notifications.cancel', { org: 'acme', notification_id: 'zz' }), NOT_FOUND);
  assert.deepEqual(call('notifications.cancel', { org: 'acme' }), INVALID);
});

test('list_notifications: doc examples (§7.11)', () => {
  const { call } = journal();
  call('notifications.cancel', { org: 'acme', notification_id: 'n2' });
  call('notifications.flush', { org: 'acme' }, '2026-03-03T07:00:00Z');
  assert.deepEqual(call('notifications.list_notifications', { org: 'acme', limit: 1 }), {
    ok: true,
    items: [{ notification_id: 'n1', recipient: 'u1', template_id: 'invoice_due', category: 'billing', created_at: '2026-03-02T22:30:00Z',
      deliveries: [{ channel: 'email', status: 'digested' }, { channel: 'sms', status: 'sent' }, { channel: 'inapp', status: 'sent' }] }],
    next_cursor: '1',
  });
  const cancelled = call('notifications.list_notifications', { org: 'acme', cursor: '1', status: 'cancelled' });
  assert.deepEqual(cancelled.items.map((i) => i.notification_id), ['n2']);
  assert.deepEqual(cancelled.items[0].deliveries, [{ channel: 'email', status: 'cancelled' }, { channel: 'sms', status: 'cancelled' }, { channel: 'inapp', status: 'sent' }]);
  assert.equal(cancelled.next_cursor, null);
});

test('list_notifications: filters by recipient and category', () => {
  const { call } = journal();
  sendInvoice(call, 'n3', '2026-03-02T12:00:00Z', { recipient: 'other' });
  assert.deepEqual(call('notifications.list_notifications', { org: 'acme', recipient: 'other' }).items.map((i) => i.notification_id), ['n3']);
  assert.deepEqual(call('notifications.list_notifications', { org: 'acme', category: 'account' }).items, []);
  assert.deepEqual(call('notifications.list_notifications', { org: 'acme', limit: 2 }).next_cursor, '2');
});

test('list_notifications: INVALID_ARGUMENT', () => {
  const { call } = journal();
  for (const extra of [{ cursor: 'a' }, { cursor: 1 }, { cursor: '1234567890' }, { status: 'read' }, { limit: 101 }, { category: 'x' }]) {
    assert.deepEqual(call('notifications.list_notifications', { org: 'acme', ...extra }), INVALID, JSON.stringify(extra));
  }
});

test('get_notification: view and NOT_FOUND', () => {
  const { call } = journal();
  const view = call('notifications.get_notification', { org: 'acme', notification_id: 'n1' });
  assert.deepEqual(Object.keys(view), ['ok', 'notification_id', 'recipient', 'template_id', 'template_version', 'category', 'locale', 'fallback', 'created_at', 'subject', 'body', 'deliveries']);
  assert.deepEqual(call('notifications.get_notification', { org: 'acme', notification_id: 'zz' }), NOT_FOUND);
  assert.deepEqual(call('notifications.get_notification', { org: 'acme', notification_id: '' }), INVALID);
});

test('mark_read: first instant kept (doc §7.12)', () => {
  const { call } = journal();
  assert.deepEqual(call('notifications.mark_read', { org: 'acme', notification_id: 'n1' }, '2026-03-03T07:03:00Z'),
    { ok: true, notification_id: 'n1', read_at: '2026-03-03T07:03:00Z', changed: true });
  assert.deepEqual(call('notifications.mark_read', { org: 'acme', notification_id: 'n1' }, '2026-03-03T07:04:00Z'),
    { ok: true, notification_id: 'n1', read_at: '2026-03-03T07:03:00Z', changed: false });
  assert.equal(call('notifications.get_notification', { org: 'acme', notification_id: 'n1' }).deliveries[2].read_at, '2026-03-03T07:03:00Z');
});

test('mark_read: FAILED_PRECONDITION without inapp, NOT_FOUND, INVALID_ARGUMENT', () => {
  const { call } = journal();
  call('notifications.set_preferences', { org: 'acme', recipient: 'x', categories: [{ category: 'billing', channels: ['email'], digest: 'immediate' }] });
  sendInvoice(call, 'n9', '2026-03-02T12:00:00Z', { recipient: 'x' });
  assert.deepEqual(call('notifications.mark_read', { org: 'acme', notification_id: 'n9' }), FAILED);
  assert.deepEqual(call('notifications.mark_read', { org: 'acme', notification_id: 'zz' }), NOT_FOUND);
  assert.deepEqual(call('notifications.mark_read', { org: 'acme', notification_id: 'n1', at: 'x' }), INVALID);
});
