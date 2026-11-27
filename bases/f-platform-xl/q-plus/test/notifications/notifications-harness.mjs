import { createModule } from '../../src/modules/notifications/index.mjs';

/**
 * Test harness of the notifications module.
 */
export function createHarness(initialState) {
  let dirty = 0;
  const module = createModule({ initialState, markDirty() { dirty += 1; }, resolveModule() { return undefined; } });
  const call = (op, args, at = '2026-03-01T00:00:00Z') => module.handlers[op](args, { id: 'r', period: 'p', at, op, args });
  return { module, call, dirtyCount: () => dirty };
}

/** Reloads a module from the snapshot of another. */
export function reload(harness) {
  return createHarness(JSON.parse(JSON.stringify(harness.module.snapshot())));
}

/** Translations of the `invoice_due` template of §7.1. */
export const INVOICE_TRANSLATIONS = Object.freeze([
  { locale: 'fr', subject: 'Facture {{ref|upper}}', body: 'Bonjour {{name}}, {{count|plural:one=# facture;many=# de factures;other=# factures}} pour {{amount|money}}, échéance le {{due|date}}.' },
  { locale: 'en', subject: 'Invoice {{ref|upper}}', body: 'Hello {{name}}, {{count|plural:one=# invoice;other=# invoices}} for {{amount|money}}, due {{due|date}}.' },
  { locale: 'de', subject: 'Rechnung {{ref|upper}}', body: 'Hallo {{name}}, {{count|plural:one=# Rechnung;other=# Rechnungen}} über {{amount|money}}, fällig am {{due|date}}.' },
]);

export const INVOICE_ARGS = Object.freeze({ org: 'acme', template_id: 'invoice_due', category: 'billing', default_locale: 'fr', translations: INVOICE_TRANSLATIONS });

/** Creates `invoice_due`. */
export function seedInvoice(call) {
  return call('notifications.upsert_template', { ...INVOICE_ARGS, translations: [...INVOICE_TRANSLATIONS] }, '2026-03-01T09:00:00Z');
}

/** Preferences of `u1` (§7.6). */
export function seedU1(call) {
  return call('notifications.set_preferences', {
    org: 'acme', recipient: 'u1', locale: 'de', utc_offset_minutes: 60,
    quiet_hours: { start: '22:00', end: '07:30' },
    categories: [{ category: 'billing', channels: ['inapp', 'email', 'sms'], digest: 'daily' }],
  });
}

/** Sends a notification of `invoice_due` to u1. */
export function sendInvoice(call, id, at, extra = {}) {
  return call('notifications.send', {
    org: 'acme', notification_id: id, recipient: 'u1', template_id: 'invoice_due',
    vars: { ref: 'a1', name: 'Udo', count: 3, amount: 9900, due: '2026-03-10' }, ...extra,
  }, at);
}

export const NNBSP = ' ';
export const NBSP = ' ';
export const INVALID = { ok: false, error: 'INVALID_ARGUMENT' };
export const NOT_FOUND = { ok: false, error: 'NOT_FOUND' };
export const CONFLICT = { ok: false, error: 'CONFLICT' };
export const FAILED = { ok: false, error: 'FAILED_PRECONDITION' };
export const EXISTS = { ok: false, error: 'ALREADY_EXISTS' };
