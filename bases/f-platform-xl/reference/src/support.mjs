// Module de fond `support` (F-PLATFORM-XL) : tickets, machine à états, SLA en temps ouvré.
// Référence compacte, conforme à modules/support.md.
const PRIORITIES = ['low', 'normal', 'high', 'urgent']
const DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']
const STATUSES = ['new', 'open', 'pending', 'resolved', 'closed', 'cancelled']
const ACTIVE = ['new', 'open', 'pending']
const TRANSITIONS = { new: ['open', 'pending', 'resolved', 'cancelled'], open: ['pending', 'resolved', 'cancelled'], pending: ['open', 'resolved', 'cancelled'], resolved: ['open', 'closed'], closed: [], cancelled: [] }
const DEFAULT_POLICY = { low: [1440, 4800], normal: [480, 2400], high: [240, 960], urgent: [60, 240] }
const DEFAULT_HOURS = [[[540, 1020]], [[540, 1020]], [[540, 1020]], [[540, 1020]], [[540, 1020]], [], []]
const MAX_ACTIVE_PER_REQUESTER = 5, MAX_COMMENTS = 200, MAX_HOLIDAYS = 100, MAX_LEVEL = 3

// ---------- validation ----------
class Fail extends Error { constructor(code) { super(code); this.code = code } }
const fail = (code) => { throw new Fail(code) }
const BAD = () => fail('INVALID_ARGUMENT')
const isObj = (v) => v !== null && typeof v === 'object' && !Array.isArray(v)
function parse(args, spec) {
  if (!isObj(args)) BAD()
  for (const k of Object.keys(args)) if (!Object.hasOwn(spec, k)) BAD()
  const out = {}
  for (const [k, [fn, req, def]] of Object.entries(spec)) {
    if (!Object.hasOwn(args, k)) { if (req) BAD(); out[k] = def; continue }
    out[k] = fn(args[k])
  }
  return out
}
const ID_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/
const id = (v) => (typeof v === 'string' && ID_RE.test(v) ? v : BAD())
const nullable = (fn) => (v) => (v === null ? null : fn(v))
const int = (min, max) => (v) => (Number.isInteger(v) && v >= min && v <= max ? v : BAD())
const oneOf = (vals) => (v) => (typeof v === 'string' && vals.includes(v) ? v : BAD())
const bool = (v) => (typeof v === 'boolean' ? v : BAD())
const cpLen = (s) => [...s].length
function line(min, max) { // titre, libellé : NFC, blancs repliés
  return (v) => {
    if (typeof v !== 'string') BAD()
    const s = v.normalize('NFC').replace(/[\t\n\r ]+/g, ' ').replace(/^ | $/g, '')
    if (/[\u0000-\u001f\u007f]/.test(s)) BAD()
    const n = cpLen(s); return n >= min && n <= max ? s : BAD()
  }
}
function body(v) {
  if (typeof v !== 'string') BAD()
  const s = v.normalize('NFC').replace(/\r\n?/g, '\n').replace(/^[\t\n ]+|[\t\n ]+$/g, '')
  if (/[\u0000-\u0008\u000b-\u001f\u007f]/.test(s)) BAD()
  const n = cpLen(s); return n >= 1 && n <= 5000 ? s : BAD()
}
const TAG_RE = /^[a-z0-9-]{1,32}$/
function tags(v) {
  if (!Array.isArray(v) || v.length > 10) BAD()
  for (const t of v) if (typeof t !== 'string' || !TAG_RE.test(t)) BAD()
  return [...new Set(v)].sort(cmp)
}
const cmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0)

// ---------- dates ----------
const DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/
function dayOf(s) { // 'AAAA-MM-JJ' -> jours depuis 1970-01-01, ou null
  const m = typeof s === 'string' && DATE_RE.exec(s); if (!m) return null
  const y = +m[1], mo = +m[2], d = +m[3]
  if (y < 1 || mo < 1 || mo > 12 || d < 1 || d > 31) return null
  const t = Date.UTC(2000, mo - 1, d); const dt = new Date(t); dt.setUTCFullYear(y)
  if (dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d) return null
  return Math.floor(dt.getTime() / 86400000)
}
const date = (v) => (dayOf(v) === null ? BAD() : v)
function dateOfDay(d) { const dt = new Date(d * 86400000); return `${String(dt.getUTCFullYear()).padStart(4, '0')}-${String(dt.getUTCMonth() + 1).padStart(2, '0')}-${String(dt.getUTCDate()).padStart(2, '0')}` }
const INSTANT_RE = /^(\d{4}-\d{2}-\d{2})T(\d{2}):(\d{2}):(\d{2})Z$/
function sec(s) {
  const m = INSTANT_RE.exec(s); const d = m && dayOf(m[1])
  if (d === null || !m || +m[2] > 23 || +m[3] > 59 || +m[4] > 59) return null
  return d * 86400 + +m[2] * 3600 + +m[3] * 60 + +m[4]
}
function iso(t) { if (t === null) return null; const d = Math.floor(t / 86400), r = t - d * 86400; return `${dateOfDay(d)}T${String(Math.floor(r / 3600)).padStart(2, '0')}:${String(Math.floor(r / 60) % 60).padStart(2, '0')}:${String(r % 60).padStart(2, '0')}Z` }
const weekday = (d) => (((d + 3) % 7) + 7) % 7 // 0 = lundi
const HM_RE = /^(\d{2}):(00|15|30|45)$/
function hm(v, allow24) {
  const m = typeof v === 'string' && HM_RE.exec(v); if (!m) BAD()
  const h = +m[1]; if (h > 24 || (h === 24 && (!allow24 || m[2] !== '00'))) BAD()
  return h * 60 + +m[2]
}
const fmtHm = (n) => `${String(Math.floor(n / 60)).padStart(2, '0')}:${String(n % 60).padStart(2, '0')}`

// ---------- temps ouvré ----------
function* segments(cal, t) { // plages ouvrées [s, e) (secondes UTC) à partir de t, dans l'ordre
  const off = cal.offset * 60
  let d = Math.floor((t + off) / 86400)
  for (let guard = 0; guard < 400000; guard++, d++) {
    if (Object.hasOwn(cal.holidays, dateOfDay(d))) continue
    for (const [a, b] of cal.week[weekday(d)]) {
      const s = d * 86400 + a * 60 - off, e = d * 86400 + b * 60 - off
      if (e <= t) continue
      yield [Math.max(s, t), e]
    }
  }
}
function minus(s, e, pauses) { // [s,e) privé des pauses (triées, disjointes)
  let out = [[s, e]]
  for (const [pf, pt] of pauses) {
    out = out.flatMap(([x, y]) => (pt <= x || pf >= y ? [[x, y]] : [...(pf > x ? [[x, pf]] : []), ...(pt < y ? [[pt, y]] : [])]))
  }
  return out
}
function elapsed(cal, start, end, pauses) {
  let tot = 0; if (end <= start) return 0
  for (const [s, e0] of segments(cal, start)) {
    if (s >= end) break
    for (const [x, y] of minus(s, Math.min(e0, end), pauses)) tot += y - x
  }
  return tot
}
function dueAt(cal, start, target, pauses) {
  let acc = 0
  for (const [s, e] of segments(cal, start)) {
    for (const [x, y] of minus(s, e, pauses)) {
      if (acc + (y - x) >= target) return x + (target - acc)
      acc += y - x
    }
  }
  return null
}

export function createModule(ctx) {
  const st = ctx.state ?? { orgs: {} }
  const org = (o, create) => st.orgs[o] ?? (create ? (st.orgs[o] = { calendar: null, holidays: {}, policies: {}, tickets: {} }) : null)
  const calOf = (o) => {
    const g = st.orgs[o]
    const c = g?.calendar
    return { offset: c ? c.offset : 0, week: c ? c.week : DEFAULT_HOURS, holidays: g ? g.holidays : {} }
  }
  const policyOf = (o, p) => { const x = st.orgs[o]?.policies[p]; return x ?? DEFAULT_POLICY[p] }

  function sla(o, t, now) {
    const cal = calOf(o), [frMin, resMin] = policyOf(o, t.priority)
    const frDue = dueAt(cal, t.created_at, frMin * 60, [])
    let fr
    if (t.first_response_at !== null) fr = t.first_response_at <= frDue ? 'met' : 'breached'
    else if (t.status === 'cancelled') fr = t.cancelled_at > frDue ? 'breached' : 'cancelled'
    else fr = now > frDue ? 'breached' : 'running'
    const done = t.status === 'resolved' || t.status === 'closed'
    const pauses = t.pauses.filter(([a]) => !done || a < t.resolved_at).map(([a, b]) => [a, b === null ? now : b])
    const ref = done ? t.resolved_at : t.status === 'cancelled' ? t.cancelled_at : now
    const el = elapsed(cal, t.created_at, ref, pauses)
    const over = el > resMin * 60
    let res
    if (t.status === 'resolved' || t.status === 'closed') res = over ? 'breached' : 'met'
    else if (t.status === 'cancelled') res = over ? 'breached' : 'cancelled'
    else if (t.status === 'pending') res = over ? 'breached' : 'paused'
    else res = over ? 'breached' : 'running'
    const resDue = t.status === 'pending' ? null : dueAt(cal, t.created_at, resMin * 60, pauses)
    return {
      first_response: { target_minutes: frMin, due: iso(frDue), state: fr },
      resolution: { target_minutes: resMin, due: iso(resDue), state: res, elapsed_minutes: Math.floor(el / 60) },
    }
  }
  function view(o, t, now) {
    return {
      ticket_id: t.ticket_id, title: t.title, requester: t.requester, priority: t.priority, status: t.status,
      assignee: t.assignee, tags: t.tags, escalation_level: t.escalation_level, reopen_count: t.reopen_count,
      created_at: iso(t.created_at), updated_at: iso(t.updated_at), first_response_at: iso(t.first_response_at),
      resolved_at: iso(t.resolved_at), closed_at: iso(t.closed_at), cancelled_at: iso(t.cancelled_at),
      comment_count: t.comments.length, sla: sla(o, t, now),
      escalations: t.escalations.map((e) => ({ level: e.level, kind: e.kind, reason: e.reason, at: iso(e.at) })),
    }
  }
  function setStatus(t, to, now) {
    if (t.status === 'pending' || t.status === 'resolved') t.pauses[t.pauses.length - 1][1] = now
    if (to === 'pending' || to === 'resolved') t.pauses.push([now, null])
    if (to === 'resolved') t.resolved_at = now
    if (to === 'open' && t.status === 'resolved') { t.resolved_at = null; t.reopen_count++ }
    if (to === 'closed') t.closed_at = now
    if (to === 'cancelled') t.cancelled_at = now
    t.status = to
  }
  function getTicket(o, tid) { const t = st.orgs[o]?.tickets[tid]; return t ?? fail('NOT_FOUND') }
  function escalate(t, kind, reason, now) {
    t.escalation_level++
    const i = PRIORITIES.indexOf(t.priority); if (i < 3) t.priority = PRIORITIES[i + 1]
    t.escalations.push({ level: t.escalation_level, kind, reason, at: now })
    t.updated_at = now
  }
  const calView = (o) => {
    const c = calOf(o), hours = []
    c.week.forEach((list, i) => list.forEach(([a, b]) => hours.push({ day: DAYS[i], start: fmtHm(a), end: fmtHm(b) })))
    return {
      org: o, utc_offset_minutes: c.offset, hours,
      weekly_minutes: c.week.flat().reduce((n, [a, b]) => n + b - a, 0),
      holidays: Object.keys(c.holidays).sort(cmp).map((d) => ({ date: d, label: c.holidays[d] })),
      policies: PRIORITIES.map((p) => ({ priority: p, first_response_minutes: policyOf(o, p)[0], resolution_minutes: policyOf(o, p)[1] })),
    }
  }
  const halfUp = (n, d) => Math.floor((2 * n + d) / (2 * d))

  const ops = {
    'support.set_calendar'(a) {
      const x = parse(a, { org: [id, true], utc_offset_minutes: [int(-720, 840), true], hours: [(v) => (Array.isArray(v) && v.length <= 28 ? v : BAD()), true] })
      const week = [[], [], [], [], [], [], []]
      for (const h of x.hours) {
        const y = parse(h, { day: [oneOf(DAYS), true], start: [(v) => hm(v, false), true], end: [(v) => hm(v, true), true] })
        if (y.start >= y.end) BAD()
        week[DAYS.indexOf(y.day)].push([y.start, y.end])
      }
      for (const l of week) { l.sort((p, q) => p[0] - q[0]); for (let i = 1; i < l.length; i++) if (l[i][0] < l[i - 1][1]) fail('CONFLICT') }
      if (x.hours.length === 0) fail('FAILED_PRECONDITION')
      org(x.org, true).calendar = { offset: x.utc_offset_minutes, week }
      ctx.touch(); return { ok: true, ...calView(x.org) }
    },
    'support.add_holiday'(a) {
      const x = parse(a, { org: [id, true], date: [date, true], label: [line(0, 100), false, ''] })
      const g = st.orgs[x.org]
      if (g && Object.hasOwn(g.holidays, x.date)) fail('ALREADY_EXISTS')
      if (g && Object.keys(g.holidays).length >= MAX_HOLIDAYS) fail('RESOURCE_EXHAUSTED')
      const h = org(x.org, true).holidays; h[x.date] = x.label
      ctx.touch(); return { ok: true, date: x.date, label: x.label, holiday_count: Object.keys(h).length }
    },
    'support.remove_holiday'(a) {
      const x = parse(a, { org: [id, true], date: [date, true] })
      const g = st.orgs[x.org]
      if (!g || !Object.hasOwn(g.holidays, x.date)) fail('NOT_FOUND')
      delete g.holidays[x.date]
      ctx.touch(); return { ok: true, date: x.date, holiday_count: Object.keys(g.holidays).length }
    },
    'support.set_sla_policy'(a) {
      const x = parse(a, { org: [id, true], priority: [oneOf(PRIORITIES), true], first_response_minutes: [int(15, 60000), true], resolution_minutes: [int(15, 60000), true] })
      if (x.first_response_minutes > x.resolution_minutes) BAD()
      org(x.org, true).policies[x.priority] = [x.first_response_minutes, x.resolution_minutes]
      ctx.touch(); return { ok: true, priority: x.priority, first_response_minutes: x.first_response_minutes, resolution_minutes: x.resolution_minutes }
    },
    'support.get_calendar'(a) {
      const x = parse(a, { org: [id, true] })
      return { ok: true, ...calView(x.org) }
    },
    'support.open_ticket'(a, req) {
      const x = parse(a, { org: [id, true], ticket_id: [id, true], title: [line(1, 200), true], requester: [id, true], priority: [oneOf(PRIORITIES), false, 'normal'], tags: [tags, false, []] })
      const g = st.orgs[x.org], now = sec(req.at)
      if (g && Object.hasOwn(g.tickets, x.ticket_id)) fail('ALREADY_EXISTS')
      if (g && Object.values(g.tickets).filter((t) => t.requester === x.requester && ACTIVE.includes(t.status)).length >= MAX_ACTIVE_PER_REQUESTER) fail('RESOURCE_EXHAUSTED')
      const t = {
        ticket_id: x.ticket_id, title: x.title, requester: x.requester, priority: x.priority, status: 'new', assignee: null, tags: x.tags,
        escalation_level: 0, reopen_count: 0, created_at: now, updated_at: now, first_response_at: null, resolved_at: null, closed_at: null,
        cancelled_at: null, pauses: [], comments: [], escalations: [], breach_escalated: false,
      }
      org(x.org, true).tickets[x.ticket_id] = t
      ctx.touch(); return { ok: true, ...view(x.org, t, now) }
    },
    'support.get_ticket'(a, req) {
      const x = parse(a, { org: [id, true], ticket_id: [id, true] })
      return { ok: true, ...view(x.org, getTicket(x.org, x.ticket_id), sec(req.at)) }
    },
    'support.assign'(a, req) {
      const x = parse(a, { org: [id, true], ticket_id: [id, true], assignee: [nullable(id), true] })
      const t = getTicket(x.org, x.ticket_id), now = sec(req.at)
      if (t.status === 'closed' || t.status === 'cancelled') fail('FAILED_PRECONDITION')
      if (t.assignee === x.assignee) fail('CONFLICT')
      t.assignee = x.assignee
      if (t.status === 'new' && x.assignee !== null) setStatus(t, 'open', now)
      t.updated_at = now
      ctx.touch(); return { ok: true, ticket_id: t.ticket_id, assignee: t.assignee, status: t.status }
    },
    'support.transition'(a, req) {
      const x = parse(a, { org: [id, true], ticket_id: [id, true], to: [oneOf(STATUSES), true] })
      const t = getTicket(x.org, x.ticket_id), now = sec(req.at)
      if (t.status === x.to) fail('CONFLICT')
      if (!TRANSITIONS[t.status].includes(x.to)) fail('FAILED_PRECONDITION')
      if (x.to === 'open' && t.assignee === null) fail('FAILED_PRECONDITION')
      if (x.to === 'resolved' && t.first_response_at === null) fail('FAILED_PRECONDITION')
      const from = t.status
      setStatus(t, x.to, now); t.updated_at = now
      ctx.touch(); return { ok: true, ticket_id: t.ticket_id, from, status: t.status, sla: sla(x.org, t, now) }
    },
    'support.set_priority'(a, req) {
      const x = parse(a, { org: [id, true], ticket_id: [id, true], priority: [oneOf(PRIORITIES), true] })
      const t = getTicket(x.org, x.ticket_id), now = sec(req.at)
      if (!ACTIVE.includes(t.status)) fail('FAILED_PRECONDITION')
      if (t.priority === x.priority) fail('CONFLICT')
      t.priority = x.priority; t.updated_at = now
      ctx.touch(); return { ok: true, ticket_id: t.ticket_id, priority: t.priority, sla: sla(x.org, t, now) }
    },
    'support.comment'(a, req) {
      const x = parse(a, { org: [id, true], ticket_id: [id, true], author: [id, true], author_kind: [oneOf(['agent', 'requester']), true], visibility: [oneOf(['public', 'internal']), false, 'public'], body: [body, true] })
      if (x.author_kind === 'requester' && x.visibility === 'internal') BAD()
      const t = getTicket(x.org, x.ticket_id), now = sec(req.at)
      if (t.status === 'closed' || t.status === 'cancelled') fail('FAILED_PRECONDITION')
      if (t.comments.length >= MAX_COMMENTS) fail('RESOURCE_EXHAUSTED')
      const seq = t.comments.length + 1
      t.comments.push({ seq, author: x.author, author_kind: x.author_kind, visibility: x.visibility, body: x.body, at: now })
      if (x.author_kind === 'agent' && x.visibility === 'public' && t.first_response_at === null) t.first_response_at = now
      if (x.author_kind === 'requester' && (t.status === 'pending' || t.status === 'resolved')) setStatus(t, 'open', now)
      t.updated_at = now
      ctx.touch(); return { ok: true, ticket_id: t.ticket_id, seq, status: t.status, first_response_at: iso(t.first_response_at) }
    },
    'support.list_comments'(a) {
      const x = parse(a, { org: [id, true], ticket_id: [id, true], visibility: [oneOf(['public', 'internal']), false, null] })
      const t = getTicket(x.org, x.ticket_id)
      const comments = t.comments.filter((c) => x.visibility === null || c.visibility === x.visibility).map((c) => ({ ...c, at: iso(c.at) }))
      return { ok: true, ticket_id: t.ticket_id, comments }
    },
    'support.escalate'(a, req) {
      const x = parse(a, { org: [id, true], ticket_id: [id, true], reason: [line(1, 200), true] })
      const t = getTicket(x.org, x.ticket_id), now = sec(req.at)
      if (!ACTIVE.includes(t.status)) fail('FAILED_PRECONDITION')
      if (t.escalation_level >= MAX_LEVEL) fail('RESOURCE_EXHAUSTED')
      escalate(t, 'manual', x.reason, now)
      ctx.touch(); return { ok: true, ticket_id: t.ticket_id, escalation_level: t.escalation_level, priority: t.priority, sla: sla(x.org, t, now) }
    },
    'support.run_escalations'(a, req) {
      const x = parse(a, { org: [id, true] })
      const now = sec(req.at), out = []
      const g = st.orgs[x.org]
      for (const tid of Object.keys(g?.tickets ?? {}).sort(cmp)) {
        const t = g.tickets[tid]
        if (!ACTIVE.includes(t.status) || t.breach_escalated || t.escalation_level >= MAX_LEVEL) continue
        const s = sla(x.org, t, now)
        if (s.first_response.state !== 'breached' && s.resolution.state !== 'breached') continue
        escalate(t, 'auto', 'sla_breach', now); t.breach_escalated = true
        out.push({ ticket_id: tid, escalation_level: t.escalation_level, priority: t.priority })
      }
      if (out.length) ctx.touch()
      return { ok: true, escalated: out }
    },
    'support.list_tickets'(a, req) {
      const x = parse(a, {
        org: [id, true], status: [oneOf(STATUSES), false, null], priority: [oneOf(PRIORITIES), false, null], assignee: [id, false, null],
        breached: [bool, false, null], limit: [int(1, 100), false, 20], cursor: [id, false, null],
      })
      const now = sec(req.at), g = st.orgs[x.org], items = []
      let more = false
      for (const tid of Object.keys(g?.tickets ?? {}).sort(cmp)) {
        if (x.cursor !== null && !(tid > x.cursor)) continue
        const t = g.tickets[tid]
        if ((x.status && t.status !== x.status) || (x.priority && t.priority !== x.priority) || (x.assignee && t.assignee !== x.assignee)) continue
        const s = sla(x.org, t, now)
        const br = s.first_response.state === 'breached' || s.resolution.state === 'breached'
        if (x.breached !== null && br !== x.breached) continue
        if (items.length === x.limit) { more = true; break }
        items.push({ ticket_id: tid, title: t.title, status: t.status, priority: t.priority, assignee: t.assignee, created_at: iso(t.created_at), first_response_state: s.first_response.state, resolution_state: s.resolution.state, resolution_due: s.resolution.due })
      }
      return { ok: true, tickets: items, next_cursor: more ? items[items.length - 1].ticket_id : null }
    },
    'support.metrics'(a, req) {
      const x = parse(a, { org: [id, true], from: [date, true], to: [date, true] })
      const d0 = dayOf(x.from), d1 = dayOf(x.to)
      if (d0 > d1) BAD()
      if (d1 - d0 + 1 > 366) fail('OUT_OF_RANGE')
      const now = sec(req.at), cal = calOf(x.org), off = cal.offset * 60, g = st.orgs[x.org]
      const by_status = Object.fromEntries(STATUSES.map((s) => [s, 0])), by_priority = Object.fromEntries(PRIORITIES.map((p) => [p, 0]))
      const fr = { met: 0, breached: 0, running: 0, cancelled: 0 }, res = { met: 0, breached: 0, running: 0, paused: 0, cancelled: 0 }
      let created = 0, escalated = 0, reopened = 0, frSum = 0, frN = 0
      for (const tid of Object.keys(g?.tickets ?? {}).sort(cmp)) {
        const t = g.tickets[tid], d = Math.floor((t.created_at + off) / 86400)
        if (d < d0 || d > d1) continue
        created++; by_status[t.status]++; by_priority[t.priority]++
        if (t.escalation_level > 0) escalated++
        if (t.reopen_count > 0) reopened++
        const s = sla(x.org, t, now); fr[s.first_response.state]++; res[s.resolution.state]++
        if (t.first_response_at !== null) { frSum += elapsed(cal, t.created_at, t.first_response_at, []); frN++ }
      }
      const rate = (o) => (o.met + o.breached === 0 ? null : halfUp(o.met * 10000, o.met + o.breached))
      return {
        ok: true, from: x.from, to: x.to, created, by_status, by_priority,
        first_response: { ...fr, compliance_bp: rate(fr) }, resolution: { ...res, compliance_bp: rate(res) },
        avg_first_response_minutes: frN === 0 ? null : halfUp(frSum, frN * 60), escalated, reopened,
      }
    },
  }
  return {
    operations: Object.fromEntries(Object.entries(ops).map(([k, f]) => [k, (args, req) => {
      try { return f(args, req) } catch (e) { if (e instanceof Fail) return { ok: false, error: e.code }; throw e }
    }])),
    snapshot: () => st,
    api: {
      orgs: () => Object.keys(st.orgs).sort(cmp),
      tickets(o, at) {
        const now = sec(at), g = st.orgs[o]
        return Object.keys(g?.tickets ?? {}).sort(cmp).map((tid) => {
          const t = g.tickets[tid], s = sla(o, t, now)
          return {
            ticket_id: tid, requester: t.requester, status: t.status, priority: t.priority, assignee: t.assignee,
            escalation_level: t.escalation_level, created_at: iso(t.created_at), first_response_at: iso(t.first_response_at),
            resolved_at: iso(t.resolved_at),
            first_response: { due: s.first_response.due, state: s.first_response.state },
            resolution: { due: s.resolution.due, state: s.resolution.state, elapsed_minutes: s.resolution.elapsed_minutes },
            sla_met: s.first_response.state !== 'breached' && s.resolution.state !== 'breached',
          }
        })
      },
    },
  }
}
