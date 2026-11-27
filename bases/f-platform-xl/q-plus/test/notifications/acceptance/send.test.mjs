import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, seedInvoice, seedU1, sendInvoice, NBSP, INVALID, NOT_FOUND, FAILED, EXISTS } from '../notifications-harness.mjs';

function ready() {
  const harness = createHarness();
  seedInvoice(harness.call);
  seedU1(harness.call);
  return harness;
}

test('send: doc example with digest, quiet hours and inapp (§7.8)', () => {
  const { call } = ready();
  const body = `Hallo Udo, 3 Rechnungen über 99,00${NBSP}€, fällig am 10. März 2026.`;
  assert.deepEqual(sendInvoice(call, 'n1', '2026-03-02T22:30:00Z'), {
    ok: true, notification_id: 'n1', recipient: 'u1', template_id: 'invoice_due', template_version: 1, category: 'billing',
    locale: 'de', fallback: false, created_at: '2026-03-02T22:30:00Z', subject: 'Rechnung A1', body,
    deliveries: [
      { channel: 'email', status: 'digest_pending', subject: 'Rechnung A1', body, release_at: '2026-03-03T07:00:00Z', digest_id: null, read_at: null },
      { channel: 'sms', status: 'deferred', subject: null, body, release_at: '2026-03-03T06:30:00Z', digest_id: null, read_at: null },
      { channel: 'inapp', status: 'sent', subject: 'Rechnung A1', body, release_at: null, digest_id: null, read_at: null },
    ],
  });
});

test('send: locale argument has priority and falls back (doc)', () => {
  const { call } = ready();
  const response = sendInvoice(call, 'n1', '2026-03-02T12:00:00Z', { locale: 'it' });
  assert.equal(response.locale, 'fr');
  assert.equal(response.fallback, true);
  assert.equal(sendInvoice(call, 'n2', '2026-03-02T12:00:00Z', { locale: 'en' }).locale, 'en');
});

test('send: recipient without preferences gets defaults and default language', () => {
  const { call } = ready();
  const response = sendInvoice(call, 'n1', '2026-03-02T12:00:00Z', { recipient: 'nobody' });
  assert.equal(response.locale, 'fr');
  assert.deepEqual(response.deliveries.map((d) => [d.channel, d.status]), [['email', 'sent'], ['inapp', 'sent']]);
});

test('send: outside quiet hours sms is sent', () => {
  const { call } = ready();
  const response = sendInvoice(call, 'n1', '2026-03-02T06:30:00Z');
  assert.deepEqual(response.deliveries.map((d) => d.status), ['digest_pending', 'sent', 'sent']);
});

test('send: security ignores quiet hours (doc login_alert example)', () => {
  const { call } = createHarness();
  call('notifications.upsert_template', { org: 'acme', template_id: 'login_alert', category: 'security', default_locale: 'en',
    translations: [{ locale: 'en', subject: 'New login', body: 'New login from {{city}} on {{day|date}}.' }, { locale: 'pt', subject: 'Novo acesso', body: 'Novo acesso de {{city}} em {{day|date}}.' }] });
  call('notifications.set_preferences', { org: 'acme', recipient: 'r', locale: 'pt', utc_offset_minutes: -180, quiet_hours: { start: '21:00', end: '08:00' } });
  const response = call('notifications.send', { org: 'acme', notification_id: 's1', recipient: 'r', template_id: 'login_alert', vars: { city: 'Porto', day: '2026-06-01' } }, '2026-06-02T01:10:00Z');
  assert.equal(response.body, 'Novo acesso de Porto em 1 de junho de 2026.');
  assert.deepEqual(response.deliveries.map((d) => [d.channel, d.status, d.release_at]), [['email', 'sent', null], ['sms', 'sent', null]]);
});

test('send: no channel still records the notification', () => {
  const { call } = createHarness();
  call('notifications.upsert_template', { org: 'acme', template_id: 'promo', category: 'marketing', default_locale: 'en', translations: [{ locale: 'en', subject: 'Promo', body: 'Sale' }] });
  const response = call('notifications.send', { org: 'acme', notification_id: 'p1', recipient: 'r', template_id: 'promo', vars: {} });
  assert.deepEqual(response.deliveries, []);
  assert.equal(call('notifications.get_notification', { org: 'acme', notification_id: 'p1' }).ok, true);
});

test('send: push content is truncated per channel', () => {
  const { call } = createHarness();
  call('notifications.upsert_template', { org: 'acme', template_id: 'act', category: 'activity', default_locale: 'en', translations: [{ locale: 'en', subject: '{{s}}', body: '{{b}}' }] });
  const response = call('notifications.send', { org: 'acme', notification_id: 'a', recipient: 'r', template_id: 'act', vars: { s: 's'.repeat(70), b: 'b'.repeat(130) } });
  const push = response.deliveries[0];
  assert.equal(push.channel, 'push');
  assert.equal(push.subject, `${'s'.repeat(64)}…`);
  assert.equal(push.body, `${'b'.repeat(119)}…`);
  assert.equal(response.subject, 's'.repeat(70));
  assert.equal(response.deliveries[1].body, 'b'.repeat(130));
});

test('send: ALREADY_EXISTS before any other business check', () => {
  const { call } = ready();
  sendInvoice(call, 'n1', '2026-03-02T22:30:00Z');
  assert.deepEqual(sendInvoice(call, 'n1', '2026-03-02T22:31:00Z'), EXISTS);
  assert.deepEqual(call('notifications.send', { org: 'acme', notification_id: 'n1', recipient: 'u1', template_id: 'nope', vars: {} }), EXISTS);
});

test('send: NOT_FOUND, archived and rendering FAILED_PRECONDITION', () => {
  const { call } = ready();
  assert.deepEqual(sendInvoice(call, 'n1', '2026-03-02T12:00:00Z', { template_id: 'nope' }), NOT_FOUND);
  assert.deepEqual(sendInvoice(call, 'n1', '2026-03-02T12:00:00Z', { vars: { ref: 'a' } }), FAILED);
  call('notifications.archive_template', { org: 'acme', template_id: 'invoice_due' });
  assert.deepEqual(sendInvoice(call, 'n1', '2026-03-02T12:00:00Z'), FAILED);
  assert.deepEqual(call('notifications.list_notifications', { org: 'acme' }).items, []);
});

test('send: INVALID_ARGUMENT', () => {
  const { call } = ready();
  assert.deepEqual(sendInvoice(call, 'n 1', '2026-03-02T12:00:00Z'), INVALID);
  assert.deepEqual(sendInvoice(call, 'n1', '2026-03-02T12:00:00Z', { locale: 'xx' }), INVALID);
  assert.deepEqual(sendInvoice(call, 'n1', '2026-03-02T12:00:00Z', { vars: null }), INVALID);
  assert.deepEqual(sendInvoice(call, 'n1', '2026-03-02T12:00:00Z', { extra: 1 }), INVALID);
});

test('send: preferences changed later do not alter existing deliveries', () => {
  const { call } = ready();
  sendInvoice(call, 'n1', '2026-03-02T22:30:00Z');
  call('notifications.set_preferences', { org: 'acme', recipient: 'u1', quiet_hours: null, utc_offset_minutes: 0 });
  const stored = call('notifications.get_notification', { org: 'acme', notification_id: 'n1' });
  assert.equal(stored.deliveries[1].release_at, '2026-03-03T06:30:00Z');
});
