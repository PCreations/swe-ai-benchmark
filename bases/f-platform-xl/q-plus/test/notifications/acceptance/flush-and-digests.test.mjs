import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, seedInvoice, seedU1, sendInvoice, INVALID, NOT_FOUND } from '../notifications-harness.mjs';

function docScenario() {
  const harness = createHarness();
  seedInvoice(harness.call);
  seedU1(harness.call);
  sendInvoice(harness.call, 'n1', '2026-03-02T22:30:00Z');
  sendInvoice(harness.call, 'n2', '2026-03-02T22:40:00Z', { vars: { ref: 'a2', name: 'Udo', count: 1, amount: 1, due: '2026-03-11' } });
  harness.call('notifications.cancel', { org: 'acme', notification_id: 'n2' });
  return harness;
}

test('flush: releases deferred then forms digests (doc §7.9)', () => {
  const { call } = docScenario();
  assert.deepEqual(call('notifications.flush', { org: 'acme' }, '2026-03-03T06:29:59Z'), { ok: true, released: [], digests: [] });
  assert.deepEqual(call('notifications.flush', { org: 'acme' }, '2026-03-03T06:31:00Z'), {
    ok: true, released: [{ notification_id: 'n1', channel: 'sms', release_at: '2026-03-03T06:30:00Z' }], digests: [],
  });
  assert.deepEqual(call('notifications.flush', { org: 'acme' }, '2026-03-03T07:00:00Z'), {
    ok: true, released: [], digests: [{ digest_id: 'DG-000001', recipient: 'u1', category: 'billing', count: 1 }],
  });
  const n1 = call('notifications.get_notification', { org: 'acme', notification_id: 'n1' });
  assert.deepEqual(n1.deliveries.map((d) => [d.status, d.digest_id, d.release_at]), [
    ['digested', 'DG-000001', '2026-03-03T07:00:00Z'], ['sent', null, '2026-03-03T06:30:00Z'], ['sent', null, null],
  ]);
});

test('get_digest: doc example (§7.14)', () => {
  const { call } = docScenario();
  call('notifications.flush', { org: 'acme' }, '2026-03-03T07:00:00Z');
  assert.deepEqual(call('notifications.get_digest', { org: 'acme', digest_id: 'DG-000001' }), {
    ok: true, digest_id: 'DG-000001', recipient: 'u1', category: 'billing', locale: 'de', release_at: '2026-03-03T07:00:00Z',
    created_at: '2026-03-03T07:00:00Z', count: 1, notification_ids: ['n1'], subject: '1 neue Benachrichtigung', body: '- Rechnung A1',
  });
});

test('flush: hourly digest groups three notifications (doc §7.9 / §7.14)', () => {
  const { call } = createHarness();
  call('notifications.upsert_template', { org: 'o1', template_id: 'comment', category: 'activity', default_locale: 'it', translations: [
    { locale: 'it', subject: '', body: "{{who}} ha scritto {{n|plural:one=un commento;other=# commenti}}\nApri l'app." },
    { locale: 'es', subject: 'Comentarios', body: '{{who}} escribió' },
  ] });
  call('notifications.set_preferences', { org: 'o1', recipient: 'r1', utc_offset_minutes: -180, categories: [{ category: 'activity', channels: ['email', 'inapp'], digest: 'hourly' }] });
  const send = (id, locale, at) => call('notifications.send', { org: 'o1', notification_id: id, recipient: 'r1', template_id: 'comment', locale, vars: { who: 'Lia', n: 1 } }, at);
  assert.equal(send('c1', 'it', '2026-06-02T01:20:00Z').deliveries[0].release_at, '2026-06-02T02:00:00Z');
  send('c2', 'es', '2026-06-02T01:50:00Z');
  send('c3', 'es', '2026-06-02T01:55:00Z');
  assert.deepEqual(call('notifications.flush', { org: 'o1' }, '2026-06-02T11:00:00Z').digests, [{ digest_id: 'DG-000001', recipient: 'r1', category: 'activity', count: 3 }]);
  assert.deepEqual(call('notifications.get_digest', { org: 'o1', digest_id: 'DG-000001' }), {
    ok: true, digest_id: 'DG-000001', recipient: 'r1', category: 'activity', locale: 'it', release_at: '2026-06-02T02:00:00Z',
    created_at: '2026-06-02T11:00:00Z', count: 3, notification_ids: ['c1', 'c2', 'c3'], subject: '3 nuove notifiche',
    body: '- Lia ha scritto un commento\n- Comentarios\n- Comentarios',
  });
});

test('flush: ordering of releases and digest groups', () => {
  const { call } = createHarness();
  call('notifications.upsert_template', { org: 'o', template_id: 't', category: 'account', default_locale: 'en', translations: [{ locale: 'en', subject: 'S', body: 'B' }] });
  call('notifications.upsert_template', { org: 'o', template_id: 'b', category: 'billing', default_locale: 'en', translations: [{ locale: 'en', subject: '', body: 'line one\nline two' }] });
  const prefs = { quiet_hours: { start: '00:00', end: '06:00' }, categories: [
    { category: 'account', channels: ['email', 'sms', 'push'], digest: 'daily' },
    { category: 'billing', channels: ['email'], digest: 'daily' },
  ] };
  call('notifications.set_preferences', { org: 'o', recipient: 'zed', ...prefs });
  call('notifications.set_preferences', { org: 'o', recipient: 'Amy', ...prefs, quiet_hours: { start: '00:00', end: '05:00' } });
  const send = (id, recipient, template, at) => call('notifications.send', { org: 'o', notification_id: id, recipient, template_id: template, vars: {} }, at);
  send('m1', 'zed', 't', '2026-01-01T01:00:00Z');
  send('m2', 'Amy', 't', '2026-01-01T01:00:00Z');
  send('m3', 'zed', 'b', '2026-01-01T02:00:00Z');
  send('m4', 'Amy', 'b', '2026-01-01T09:00:00Z');
  const report = call('notifications.flush', { org: 'o' }, '2026-01-03T00:00:00Z');
  assert.deepEqual(report.released.map((r) => `${r.notification_id}/${r.channel}@${r.release_at.slice(11, 13)}`), ['m2/sms@05', 'm2/push@05', 'm1/sms@06', 'm1/push@06']);
  assert.deepEqual(report.digests.map((d) => `${d.digest_id}:${d.recipient}:${d.category}:${d.count}`), [
    'DG-000001:Amy:account:1', 'DG-000002:zed:account:1', 'DG-000003:zed:billing:1', 'DG-000004:Amy:billing:1',
  ]);
  assert.equal(call('notifications.get_digest', { org: 'o', digest_id: 'DG-000003' }).body, '- line one');
  assert.equal(call('notifications.get_digest', { org: 'o', digest_id: 'DG-000003' }).subject, '1 new notification');
  assert.deepEqual(call('notifications.flush', { org: 'o' }, '2026-01-04T00:00:00Z'), { ok: true, released: [], digests: [] });
});

test('flush and get_digest: INVALID_ARGUMENT and NOT_FOUND', () => {
  const { call } = createHarness();
  assert.deepEqual(call('notifications.flush', {}), INVALID);
  assert.deepEqual(call('notifications.flush', { org: 'a', extra: 1 }), INVALID);
  assert.deepEqual(call('notifications.get_digest', { org: 'a', digest_id: 'DG-000001' }), NOT_FOUND);
  assert.deepEqual(call('notifications.get_digest', { org: 'a', digest_id: 'DG 1' }), INVALID);
});
