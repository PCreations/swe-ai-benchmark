import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, seedInvoice, NNBSP, NBSP, INVALID, NOT_FOUND, FAILED } from '../notifications-harness.mjs';

const preview = (call, extra) => call('notifications.preview', { org: 'acme', template_id: 'invoice_due', ...extra });

test('preview: English rendering (doc §7.5)', () => {
  const { call } = createHarness();
  seedInvoice(call);
  assert.deepEqual(preview(call, { locale: 'en', vars: { ref: 'f-12', name: 'Ann', count: 1234, amount: 123456, due: '2026-04-01' } }), {
    ok: true, template_id: 'invoice_due', version: 1, locale: 'en', fallback: false, channel: 'email',
    subject: 'Invoice F-12', body: 'Hello Ann, 1,234 invoices for €1,234.56, due April 1, 2026.',
  });
});

test('preview: French zero, negative cents and 1er', () => {
  const { call } = createHarness();
  seedInvoice(call);
  const response = preview(call, { locale: 'fr', vars: { ref: 'f-12', name: 'Zoé', count: 0, amount: -5, due: '2026-04-01' } });
  assert.equal(response.subject, 'Facture F-12');
  assert.equal(response.body, `Bonjour Zoé, 0 facture pour -0,05${NBSP}€, échéance le 1er avril 2026.`);
});

test('preview: fallback to the default language on sms', () => {
  const { call } = createHarness();
  seedInvoice(call);
  const response = preview(call, { locale: 'es', channel: 'sms', vars: { ref: 'x', name: 'Ana', count: 2000000, amount: 1234500, due: '2024-02-29' } });
  assert.deepEqual(response, {
    ok: true, template_id: 'invoice_due', version: 1, locale: 'fr', fallback: true, channel: 'sms', subject: null,
    body: `Bonjour Ana, 2${NNBSP}000${NNBSP}000 de factures pour 12${NNBSP}345,00${NBSP}€, échéance le 29 février 2024.`,
  });
});

test('preview: no locale uses the default without fallback; archived still previewable', () => {
  const { call } = createHarness();
  seedInvoice(call);
  call('notifications.archive_template', { org: 'acme', template_id: 'invoice_due' });
  const response = preview(call, { vars: { ref: 'x', name: 'A', count: 1, amount: 100, due: '2026-12-01' } });
  assert.equal(response.locale, 'fr');
  assert.equal(response.fallback, false);
});

test('preview: FAILED_PRECONDITION on rendering errors (doc)', () => {
  const { call } = createHarness();
  seedInvoice(call);
  const vars = { ref: 'x', name: 'Ana', count: 2, amount: 1, due: '2024-02-29' };
  assert.deepEqual(preview(call, { vars: { ...vars, count: '2' } }), FAILED);
  assert.deepEqual(preview(call, { vars: { ...vars, ref: 5 } }), FAILED);
  assert.deepEqual(preview(call, { vars: { ...vars, amount: '1' } }), FAILED);
  assert.deepEqual(preview(call, { vars: { ...vars, due: '2023-02-29' } }), FAILED);
  assert.deepEqual(preview(call, { vars: { ...vars, due: 20240229 } }), FAILED);
  const { name: _omitted, ...missing } = vars;
  assert.deepEqual(preview(call, { vars: missing }), FAILED);
});

test('preview: push truncation (doc §7.5)', () => {
  const { call } = createHarness();
  call('notifications.upsert_template', {
    org: 'acme', template_id: 'comment', category: 'activity', default_locale: 'it',
    translations: [{ locale: 'it', subject: '', body: "{{who}} ha scritto {{n|plural:one=un commento;other=# commenti}}\nApri l'app." }],
  });
  const who = 'W'.repeat(112);
  const response = call('notifications.preview', { org: 'acme', template_id: 'comment', channel: 'push', vars: { who, n: 1 } });
  const full = `${who} ha scritto un commento\nApri l'app.`;
  assert.equal(Array.from(full).length, 147);
  assert.equal(response.subject, '');
  assert.equal(response.body, `${Array.from(full).slice(0, 119).join('')}…`);
  assert.equal(Array.from(response.body).length, 120);
});

test('preview: NOT_FOUND for template and version; INVALID_ARGUMENT for vars', () => {
  const { call } = createHarness();
  seedInvoice(call);
  assert.deepEqual(call('notifications.preview', { org: 'acme', template_id: 'nope', vars: {} }), NOT_FOUND);
  assert.deepEqual(preview(call, { version: 2, vars: {} }), NOT_FOUND);
  const tooMany = Object.fromEntries(new Array(51).fill(0).map((_, i) => [`v${i}`, 1]));
  for (const vars of [undefined, [], { Bad: 1 }, { a: 1.5 }, { a: true }, { a: 'x'.repeat(501) }, { a: 10 ** 15 + 1 }, tooMany, { a: null }]) {
    const args = { org: 'acme', template_id: 'invoice_due' };
    if (vars !== undefined) args.vars = vars;
    assert.deepEqual(call('notifications.preview', args), INVALID, JSON.stringify(vars));
  }
  assert.deepEqual(preview(call, { vars: {}, channel: 'fax' }), INVALID);
  assert.deepEqual(preview(call, { vars: {}, locale: null }), INVALID);
});

test('preview: variable limits are inclusive', () => {
  const { call } = createHarness();
  call('notifications.upsert_template', { org: 'acme', template_id: 't', category: 'account', default_locale: 'en', translations: [{ locale: 'en', subject: '{{a}}', body: '{{b|number}}' }] });
  const response = call('notifications.preview', { org: 'acme', template_id: 't', vars: { a: 'x'.repeat(500), b: -(10 ** 15) } });
  assert.equal(response.body, '-1,000,000,000,000,000');
});
