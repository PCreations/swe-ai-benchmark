import { createModule } from '../../src/modules/support/index.mjs';

/** Creates a support module instance with a dirty counter. */
export function newSupport(initialState) {
  const tracker = { dirty: 0 };
  const module = createModule({
    initialState,
    markDirty() {
      tracker.dirty += 1;
    },
    resolveModule() {
      throw new Error('support has no dependency');
    },
  });
  return { module, tracker };
}

/** Sends one operation to a module instance. */
export function send(module, op, args, at = '2026-11-02T08:00:00Z') {
  return module.handlers[op](args, { id: 'r', period: 'p', at, op, args });
}

/** Reloads a module from a JSON round trip of its snapshot. */
export function reload(module) {
  return newSupport(JSON.parse(JSON.stringify(module.snapshot()))).module;
}

/** The acme calendar of the documentation. */
export const ACME_HOURS = [
  { day: 'mon', start: '09:00', end: '12:00' },
  { day: 'mon', start: '13:00', end: '17:00' },
  { day: 'tue', start: '09:00', end: '17:00' },
  { day: 'wed', start: '09:00', end: '17:00' },
  { day: 'thu', start: '09:00', end: '17:00' },
  { day: 'fri', start: '09:00', end: '16:00' },
];

/** Configures acme as in §10 (calendar, holiday, high policy). */
export function setupAcme(module) {
  send(module, 'support.set_calendar', { org: 'acme', utc_offset_minutes: 60, hours: ACME_HOURS });
  send(module, 'support.add_holiday', { org: 'acme', date: '2026-11-11', label: 'Armistice' });
  send(module, 'support.set_sla_policy', {
    org: 'acme',
    priority: 'high',
    first_response_minutes: 120,
    resolution_minutes: 600,
  });
}

/** Opens a ticket with sensible defaults. */
export function openTicket(module, ticketId, extra = {}, at = '2026-11-10T14:30:00Z') {
  return send(
    module,
    'support.open_ticket',
    { org: 'acme', ticket_id: ticketId, title: `Ticket ${ticketId}`, requester: 'u1', ...extra },
    at,
  );
}
