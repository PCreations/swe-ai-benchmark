import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ACME_HOURS, newSupport, reload, send } from '../support-harness.mjs';

const POLICIES_DEFAULT_HIGH_120 = [
  { priority: 'low', first_response_minutes: 1440, resolution_minutes: 4800 },
  { priority: 'normal', first_response_minutes: 480, resolution_minutes: 2400 },
  { priority: 'high', first_response_minutes: 240, resolution_minutes: 960 },
  { priority: 'urgent', first_response_minutes: 60, resolution_minutes: 240 },
];

test('the documented §10 scenario replays exactly, across a reload at each step', () => {
  let { module } = newSupport(undefined);
  const step = (op, args, at, expected) => {
    const response = send(module, op, args, at);
    if (expected !== undefined) {
      assert.deepEqual(response, expected, `${op} at ${at}`);
    }
    module = reload(module);
    return response;
  };
  const at0 = '2026-11-02T08:00:00Z';
  step('support.set_calendar', { org: 'acme', utc_offset_minutes: 60, hours: ACME_HOURS }, at0, {
    ok: true,
    org: 'acme',
    utc_offset_minutes: 60,
    hours: ACME_HOURS,
    weekly_minutes: 2280,
    holidays: [],
    policies: POLICIES_DEFAULT_HIGH_120,
  });
  step(
    'support.set_calendar',
    {
      org: 'acme',
      utc_offset_minutes: 60,
      hours: [
        { day: 'mon', start: '09:00', end: '12:00' },
        { day: 'mon', start: '11:00', end: '17:00' },
      ],
    },
    at0,
    { ok: false, error: 'CONFLICT' },
  );
  step('support.set_calendar', { org: 'acme', utc_offset_minutes: 60, hours: [] }, at0, {
    ok: false,
    error: 'FAILED_PRECONDITION',
  });
  step('support.add_holiday', { org: 'acme', date: '2026-11-11', label: '  Armistice   1918 ' }, at0, {
    ok: true,
    date: '2026-11-11',
    label: 'Armistice 1918',
    holiday_count: 1,
  });
  step('support.add_holiday', { org: 'acme', date: '2026-11-11' }, at0, { ok: false, error: 'ALREADY_EXISTS' });
  step(
    'support.set_sla_policy',
    { org: 'acme', priority: 'high', first_response_minutes: 120, resolution_minutes: 600 },
    at0,
    { ok: true, priority: 'high', first_response_minutes: 120, resolution_minutes: 600 },
  );
  step(
    'support.set_sla_policy',
    { org: 'acme', priority: 'high', first_response_minutes: 700, resolution_minutes: 600 },
    at0,
    { ok: false, error: 'INVALID_ARGUMENT' },
  );

  const t1 = { org: 'acme', ticket_id: 'T-1' };
  step(
    'support.open_ticket',
    { ...t1, title: 'Imprimante   bloquée', requester: 'u1', priority: 'high', tags: ['printer', 'hw', 'printer'] },
    '2026-11-10T14:30:00Z',
    {
      ok: true,
      ticket_id: 'T-1',
      title: 'Imprimante bloquée',
      requester: 'u1',
      priority: 'high',
      status: 'new',
      assignee: null,
      tags: ['hw', 'printer'],
      escalation_level: 0,
      reopen_count: 0,
      created_at: '2026-11-10T14:30:00Z',
      updated_at: '2026-11-10T14:30:00Z',
      first_response_at: null,
      resolved_at: null,
      closed_at: null,
      cancelled_at: null,
      comment_count: 0,
      sla: {
        first_response: { target_minutes: 120, due: '2026-11-12T08:30:00Z', state: 'running' },
        resolution: { target_minutes: 600, due: '2026-11-13T08:30:00Z', state: 'running', elapsed_minutes: 0 },
      },
      escalations: [],
    },
  );
  const fp = { ok: false, error: 'FAILED_PRECONDITION' };
  step('support.transition', { ...t1, to: 'open' }, '2026-11-10T14:40:00Z', fp);
  step('support.transition', { ...t1, to: 'resolved' }, '2026-11-10T14:41:00Z', fp);
  step('support.assign', { ...t1, assignee: 'agent7' }, '2026-11-10T14:45:00Z', {
    ok: true,
    ticket_id: 'T-1',
    assignee: 'agent7',
    status: 'open',
  });
  step('support.assign', { ...t1, assignee: 'agent7' }, '2026-11-10T14:46:00Z', { ok: false, error: 'CONFLICT' });
  const agent = { ...t1, author: 'agent7', author_kind: 'agent' };
  step('support.comment', { ...agent, visibility: 'internal', body: 'regarder le tiroir' }, '2026-11-10T15:00:00Z', {
    ok: true,
    ticket_id: 'T-1',
    seq: 1,
    status: 'open',
    first_response_at: null,
  });
  step('support.comment', { ...agent, body: 'Bonjour,\r\nPouvez-vous redémarrer ?  ' }, '2026-11-10T15:10:00Z', {
    ok: true,
    ticket_id: 'T-1',
    seq: 2,
    status: 'open',
    first_response_at: '2026-11-10T15:10:00Z',
  });
  step('support.transition', { ...t1, to: 'pending' }, '2026-11-10T15:11:00Z', {
    ok: true,
    ticket_id: 'T-1',
    from: 'open',
    status: 'pending',
    sla: {
      first_response: { target_minutes: 120, due: '2026-11-12T08:30:00Z', state: 'met' },
      resolution: { target_minutes: 600, due: null, state: 'paused', elapsed_minutes: 41 },
    },
  });
  const requester = { ...t1, author: 'u1', author_kind: 'requester' };
  step('support.comment', { ...requester, body: 'Toujours bloquée.' }, '2026-11-12T10:00:00Z', {
    ok: true,
    ticket_id: 'T-1',
    seq: 3,
    status: 'open',
    first_response_at: '2026-11-10T15:10:00Z',
  });
  const view = step('support.get_ticket', t1, '2026-11-12T10:00:00Z');
  assert.equal(view.status, 'open');
  assert.equal(view.updated_at, '2026-11-12T10:00:00Z');
  assert.equal(view.comment_count, 3);
  assert.deepEqual(view.sla, {
    first_response: { target_minutes: 120, due: '2026-11-12T08:30:00Z', state: 'met' },
    resolution: { target_minutes: 600, due: '2026-11-13T11:19:00Z', state: 'running', elapsed_minutes: 41 },
  });
  const urgentFirst = { target_minutes: 60, due: '2026-11-10T15:30:00Z', state: 'met' };
  step('support.escalate', { ...t1, reason: 'client VIP' }, '2026-11-12T10:05:00Z', {
    ok: true,
    ticket_id: 'T-1',
    escalation_level: 1,
    priority: 'urgent',
    sla: {
      first_response: urgentFirst,
      resolution: { target_minutes: 240, due: '2026-11-12T13:19:00Z', state: 'running', elapsed_minutes: 46 },
    },
  });
  step('support.transition', { ...t1, to: 'resolved' }, '2026-11-12T10:06:00Z', {
    ok: true,
    ticket_id: 'T-1',
    from: 'open',
    status: 'resolved',
    sla: {
      first_response: urgentFirst,
      resolution: { target_minutes: 240, due: '2026-11-12T13:19:00Z', state: 'met', elapsed_minutes: 47 },
    },
  });
  step('support.comment', { ...requester, body: 'merci' }, '2026-11-12T10:07:00Z', {
    ok: true,
    ticket_id: 'T-1',
    seq: 4,
    status: 'open',
    first_response_at: '2026-11-10T15:10:00Z',
  });
  const finalSla = {
    first_response: urgentFirst,
    resolution: { target_minutes: 240, due: '2026-11-12T13:20:00Z', state: 'met', elapsed_minutes: 48 },
  };
  step('support.transition', { ...t1, to: 'resolved' }, '2026-11-12T10:08:00Z', {
    ok: true,
    ticket_id: 'T-1',
    from: 'open',
    status: 'resolved',
    sla: finalSla,
  });
  step('support.transition', { ...t1, to: 'closed' }, '2026-11-12T10:09:00Z', {
    ok: true,
    ticket_id: 'T-1',
    from: 'resolved',
    status: 'closed',
    sla: finalSla,
  });
  step('support.comment', { ...requester, body: 'encore' }, '2026-11-12T10:10:00Z', fp);
  step('support.list_comments', { ...t1, visibility: 'public' }, '2026-11-12T10:10:00Z', {
    ok: true,
    ticket_id: 'T-1',
    comments: [
      {
        seq: 2,
        author: 'agent7',
        author_kind: 'agent',
        visibility: 'public',
        body: 'Bonjour,\nPouvez-vous redémarrer ?',
        at: '2026-11-10T15:10:00Z',
      },
      { seq: 3, author: 'u1', author_kind: 'requester', visibility: 'public', body: 'Toujours bloquée.', at: '2026-11-12T10:00:00Z' },
      { seq: 4, author: 'u1', author_kind: 'requester', visibility: 'public', body: 'merci', at: '2026-11-12T10:07:00Z' },
    ],
  });

  const t2 = step(
    'support.open_ticket',
    { org: 'acme', ticket_id: 'T-2', title: 'Accès VPN', requester: 'u2', priority: 'low' },
    '2026-11-12T11:00:00Z',
  );
  assert.deepEqual(t2.sla, {
    first_response: { target_minutes: 1440, due: '2026-11-17T13:00:00Z', state: 'running' },
    resolution: { target_minutes: 4800, due: '2026-11-26T15:00:00Z', state: 'running', elapsed_minutes: 0 },
  });
  step(
    'support.open_ticket',
    { org: 'acme', ticket_id: 'T-3', title: 'Écran', requester: 'u2', priority: 'urgent' },
    '2026-11-12T11:00:00Z',
  );
  const at9 = '2026-11-13T15:00:00Z';
  step('support.run_escalations', { org: 'acme' }, at9, {
    ok: true,
    escalated: [{ ticket_id: 'T-3', escalation_level: 1, priority: 'urgent' }],
  });
  step('support.run_escalations', { org: 'acme' }, at9, { ok: true, escalated: [] });
  step('support.list_tickets', { org: 'acme', limit: 2 }, at9, {
    ok: true,
    tickets: [
      {
        ticket_id: 'T-1',
        title: 'Imprimante bloquée',
        status: 'closed',
        priority: 'urgent',
        assignee: 'agent7',
        created_at: '2026-11-10T14:30:00Z',
        first_response_state: 'met',
        resolution_state: 'met',
        resolution_due: '2026-11-12T13:20:00Z',
      },
      {
        ticket_id: 'T-2',
        title: 'Accès VPN',
        status: 'new',
        priority: 'low',
        assignee: null,
        created_at: '2026-11-12T11:00:00Z',
        first_response_state: 'running',
        resolution_state: 'running',
        resolution_due: '2026-11-26T15:00:00Z',
      },
    ],
    next_cursor: 'T-2',
  });
  step('support.list_tickets', { org: 'acme', breached: true }, at9, {
    ok: true,
    tickets: [
      {
        ticket_id: 'T-3',
        title: 'Écran',
        status: 'new',
        priority: 'urgent',
        assignee: null,
        created_at: '2026-11-12T11:00:00Z',
        first_response_state: 'breached',
        resolution_state: 'breached',
        resolution_due: '2026-11-12T15:00:00Z',
      },
    ],
    next_cursor: null,
  });
  step('support.metrics', { org: 'acme', from: '2026-11-01', to: '2026-11-30' }, at9, {
    ok: true,
    from: '2026-11-01',
    to: '2026-11-30',
    created: 3,
    by_status: { new: 2, open: 0, pending: 0, resolved: 0, closed: 1, cancelled: 0 },
    by_priority: { low: 1, normal: 0, high: 0, urgent: 2 },
    first_response: { met: 1, breached: 1, running: 1, cancelled: 0, compliance_bp: 5000 },
    resolution: { met: 1, breached: 1, running: 1, paused: 0, cancelled: 0, compliance_bp: 5000 },
    avg_first_response_minutes: 40,
    escalated: 2,
    reopened: 1,
  });
  step('support.metrics', { org: 'acme', from: '2026-01-01', to: '2027-01-02' }, at9, {
    ok: false,
    error: 'OUT_OF_RANGE',
  });
  step('support.get_ticket', { org: 'acme', ticket_id: 'T-3', extra: 1 }, at9, {
    ok: false,
    error: 'INVALID_ARGUMENT',
  });
  step('support.remove_holiday', { org: 'acme', date: '2026-11-12' }, at9, { ok: false, error: 'NOT_FOUND' });
});
