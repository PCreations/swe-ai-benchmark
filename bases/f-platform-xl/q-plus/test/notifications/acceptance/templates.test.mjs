import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, seedInvoice, INVOICE_ARGS, INVALID, NOT_FOUND, CONFLICT, FAILED } from '../notifications-harness.mjs';

test('upsert_template: creation (doc §7.1)', () => {
  const { call } = createHarness();
  assert.deepEqual(seedInvoice(call), {
    ok: true, template_id: 'invoice_due', version: 1, category: 'billing', default_locale: 'fr', locales: ['fr', 'en', 'de'], created: true,
  });
});

test('upsert_template: new version replaces the translations', () => {
  const { call } = createHarness();
  seedInvoice(call);
  const response = call('notifications.upsert_template', {
    ...INVOICE_ARGS, default_locale: 'it', expected_version: 1,
    translations: [{ locale: 'it', subject: 'Fattura', body: 'Ciao {{name}}' }, { locale: 'en', subject: 'Invoice', body: 'Hi' }],
  }, '2026-03-02T00:00:00Z');
  assert.deepEqual(response, { ok: true, template_id: 'invoice_due', version: 2, category: 'billing', default_locale: 'it', locales: ['en', 'it'], created: false });
});

test('upsert_template: FAILED_PRECONDITION on category change and on archived template', () => {
  const { call } = createHarness();
  seedInvoice(call);
  assert.deepEqual(call('notifications.upsert_template', { ...INVOICE_ARGS, category: 'account' }), FAILED);
  call('notifications.archive_template', { org: 'acme', template_id: 'invoice_due' });
  assert.deepEqual(call('notifications.upsert_template', { ...INVOICE_ARGS }), FAILED);
});

test('upsert_template: CONFLICT on expected_version (0 = must not exist)', () => {
  const { call } = createHarness();
  assert.equal(call('notifications.upsert_template', { ...INVOICE_ARGS, expected_version: 0 }).ok, true);
  assert.deepEqual(call('notifications.upsert_template', { ...INVOICE_ARGS, expected_version: 0 }), CONFLICT);
  assert.deepEqual(call('notifications.upsert_template', { ...INVOICE_ARGS, template_id: 'other', expected_version: 1 }), CONFLICT);
});

test('upsert_template: CONFLICT precedes the archive check', () => {
  const { call } = createHarness();
  seedInvoice(call);
  call('notifications.archive_template', { org: 'acme', template_id: 'invoice_due' });
  assert.deepEqual(call('notifications.upsert_template', { ...INVOICE_ARGS, expected_version: 7 }), CONFLICT);
});

test('upsert_template: INVALID_ARGUMENT for template syntax (doc and §4)', () => {
  const { call } = createHarness();
  const bodies = [
    'x {{n|plural:one=a}}', 'x {{n', 'x {{a{{b}}', 'x {{Name}}', 'x {{n|Upper}}', 'x {{n|plural:one=a;one=b;other=c}}',
    'x {{n|plural:few=a;other=b}}', 'x {{n|plural:other}}', 'x {{n|plural:other=a;}}', 'x {{}}', 'x {{ n | }}',
  ];
  for (const body of bodies) {
    const args = { ...INVOICE_ARGS, template_id: 't', translations: [{ locale: 'fr', subject: '', body }] };
    assert.deepEqual(call('notifications.upsert_template', args), INVALID, body);
  }
});

test('upsert_template: valid edge syntax is accepted', () => {
  const { call } = createHarness();
  const bodies = ['}} { lone', '{{ n }}', '{{n|plural: other =a=b|c}}', '{{ n | number }}{{x|plural:many=#;other=}}'];
  for (const body of bodies) {
    const args = { ...INVOICE_ARGS, template_id: 't', translations: [{ locale: 'fr', subject: '', body }] };
    assert.equal(call('notifications.upsert_template', args).ok, true, body);
  }
});

test('upsert_template: INVALID_ARGUMENT for shapes, lengths, duplicates and default locale', () => {
  const { call } = createHarness();
  const fr = { locale: 'fr', subject: 's', body: 'b' };
  const variants = [
    { translations: [] }, { translations: [fr, fr] }, { default_locale: 'en', translations: [fr] },
    { translations: [{ ...fr, body: '' }] }, { translations: [{ ...fr, subject: 'x'.repeat(201) }] },
    { translations: [{ ...fr, body: 'x'.repeat(2001) }] }, { translations: [{ ...fr, extra: 1 }] },
    { translations: [{ locale: 'fr', body: 'b' }] }, { category: 'news' }, { default_locale: 'nl' },
    { expected_version: -1 }, { expected_version: null }, { template_id: 'a b' }, { unknown: true },
    { translations: new Array(7).fill(fr) },
  ];
  for (const variant of variants) {
    assert.deepEqual(call('notifications.upsert_template', { ...INVOICE_ARGS, translations: [fr], ...variant }), INVALID, JSON.stringify(variant));
  }
  assert.deepEqual(call('notifications.upsert_template', null), INVALID);
});

test('upsert_template: lengths are counted after NFC', () => {
  const { call } = createHarness();
  const decomposed = 'é'.repeat(200);
  const response = call('notifications.upsert_template', { ...INVOICE_ARGS, translations: [{ locale: 'fr', subject: decomposed, body: 'b' }] });
  assert.equal(response.ok, true);
  const detail = call('notifications.get_template', { org: 'acme', template_id: 'invoice_due' });
  assert.equal(detail.translations[0].subject, 'é'.repeat(200));
});

test('get_template: current and past versions, canonical order, not rendered', () => {
  const { call } = createHarness();
  seedInvoice(call);
  call('notifications.upsert_template', { ...INVOICE_ARGS, translations: [{ locale: 'pt', subject: 'S', body: 'B' }, { locale: 'fr', subject: 'S', body: 'B' }] }, '2026-03-05T00:00:00Z');
  const latest = call('notifications.get_template', { org: 'acme', template_id: 'invoice_due' });
  assert.deepEqual({ ...latest, translations: latest.translations.map((t) => t.locale) }, {
    ok: true, template_id: 'invoice_due', category: 'billing', archived: false, version: 2, latest_version: 2,
    default_locale: 'fr', translations: ['fr', 'pt'], created_at: '2026-03-05T00:00:00Z',
  });
  const first = call('notifications.get_template', { org: 'acme', template_id: 'invoice_due', version: 1 });
  assert.equal(first.version, 1);
  assert.equal(first.latest_version, 2);
  assert.equal(first.translations[0].subject, 'Facture {{ref|upper}}');
  assert.deepEqual(first.translations.map((t) => t.locale), ['fr', 'en', 'de']);
});

test('get_template: NOT_FOUND for template and version; INVALID_ARGUMENT', () => {
  const { call } = createHarness();
  seedInvoice(call);
  assert.deepEqual(call('notifications.get_template', { org: 'acme', template_id: 'nope' }), NOT_FOUND);
  assert.deepEqual(call('notifications.get_template', { org: 'acme', template_id: 'invoice_due', version: 2 }), NOT_FOUND);
  assert.deepEqual(call('notifications.get_template', { org: 'other', template_id: 'invoice_due' }), NOT_FOUND);
  assert.deepEqual(call('notifications.get_template', { org: 'acme', template_id: 'invoice_due', version: 0 }), INVALID);
  assert.deepEqual(call('notifications.get_template', { org: 'acme', template_id: 'invoice_due', version: 1.5 }), INVALID);
});

test('list_templates: archived filter (doc §7.3), category, pagination', () => {
  const { call } = createHarness();
  seedInvoice(call);
  call('notifications.archive_template', { org: 'acme', template_id: 'invoice_due' });
  assert.deepEqual(call('notifications.list_templates', { org: 'acme', include_archived: true }), {
    ok: true, items: [{ template_id: 'invoice_due', category: 'billing', version: 1, default_locale: 'fr', locales: ['fr', 'en', 'de'], archived: true }], next_cursor: null,
  });
  assert.deepEqual(call('notifications.list_templates', { org: 'acme' }), { ok: true, items: [], next_cursor: null });
  for (const id of ['b', 'a', 'c']) call('notifications.upsert_template', { ...INVOICE_ARGS, template_id: id, category: id === 'c' ? 'account' : 'billing' });
  const page = call('notifications.list_templates', { org: 'acme', limit: 2 });
  assert.deepEqual(page.items.map((i) => i.template_id), ['a', 'b']);
  assert.equal(page.next_cursor, 'b');
  assert.deepEqual(call('notifications.list_templates', { org: 'acme', cursor: 'b' }).items.map((i) => i.template_id), ['c']);
  assert.deepEqual(call('notifications.list_templates', { org: 'acme', category: 'account' }).items.map((i) => i.template_id), ['c']);
  assert.deepEqual(call('notifications.list_templates', { org: 'acme', limit: 0 }), INVALID);
  assert.deepEqual(call('notifications.list_templates', { org: 'acme', include_archived: 'yes' }), INVALID);
});

test('archive_template: response, NOT_FOUND, FAILED_PRECONDITION, INVALID_ARGUMENT', () => {
  const { call } = createHarness();
  seedInvoice(call);
  assert.deepEqual(call('notifications.archive_template', { org: 'acme', template_id: 'invoice_due' }), { ok: true, template_id: 'invoice_due', archived: true, version: 1 });
  assert.deepEqual(call('notifications.archive_template', { org: 'acme', template_id: 'invoice_due' }), FAILED);
  assert.deepEqual(call('notifications.archive_template', { org: 'acme', template_id: 'nope' }), NOT_FOUND);
  assert.deepEqual(call('notifications.archive_template', { org: 'acme' }), INVALID);
});
