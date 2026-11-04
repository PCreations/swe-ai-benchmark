// Module de fond `audit` : journal append-only chaîné par empreinte (sha256 sur sérialisation
// canonique), requêtes paginées, purge de rétention, gels, vérification. Conforme à modules/audit.md.
import { createHash } from 'node:crypto'

class Fail { constructor(code) { this.code = code } }
const fail = (code) => { throw new Fail(code) }
const bad = () => fail('INVALID_ARGUMENT')

const ZERO = '0'.repeat(64)
const ORG_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/
const ACTOR_RE = /^[A-Za-z0-9][A-Za-z0-9._@:-]{0,63}$/
const ACTION_RE = /^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){0,3}$/
const TTYPE_RE = /^[a-z][a-z0-9_]{0,31}$/
const TID_RE = /^[A-Za-z0-9._:/-]{1,64}$/
const EID_RE = /^[A-Za-z0-9_-]{1,64}$/
const HOLD_RE = /^[A-Za-z0-9_-]{1,40}$/
const KEY_RE = /^[a-z][a-z0-9_]{0,31}$/
const HASH_RE = /^[0-9a-f]{64}$/
const SEVERITIES = ['info', 'notice', 'warning', 'critical']
const MAX_RETAINED = 10000
const MAX_HOLDS = 20
const MAX_EXPORT = 500

function shape(args, required, optional = []) {
  if (args === null || typeof args !== 'object' || Array.isArray(args)) bad()
  for (const k of Object.keys(args)) if (!required.includes(k) && !optional.includes(k)) bad()
  for (const k of required) if (!Object.hasOwn(args, k)) bad()
}
const has = (a, k) => Object.hasOwn(a, k)
function str(v, re, max = Infinity) { if (typeof v !== 'string' || !re.test(v) || v.length > max) bad(); return v }
function int(v, min, max) { if (typeof v !== 'number' || !Number.isInteger(v) || v < min || v > max) bad(); return v }
function oneOf(v, values) { if (typeof v !== 'string' || !values.includes(v)) bad(); return v }
function text(v, min, max) {
  if (typeof v !== 'string' || !v.isWellFormed()) bad()
  const s = v.replace(/^[ \t\n\r]+|[ \t\n\r]+$/g, '').normalize('NFC')
  if (/[\u0000-\u001f\u007f]/.test(s)) bad()
  const n = [...s].length
  if (n < min || n > max) bad()
  return s
}
function instant(v) {
  if (typeof v !== 'string' || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/.test(v)) bad()
  const y = +v.slice(0, 4), mo = +v.slice(5, 7), d = +v.slice(8, 10), h = +v.slice(11, 13), mi = +v.slice(14, 16), s = +v.slice(17, 19)
  if (y < 2000 || y > 2099 || mo < 1 || mo > 12 || d < 1 || d > daysIn(y, mo) || h > 23 || mi > 59 || s > 59) bad()
  return v
}
const daysIn = (y, m) => [31, (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0 ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
const cmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0)

// Secondes depuis 1970-01-01T00:00:00Z, et l'inverse, sans Date.
function toSeconds(t) {
  let y = +t.slice(0, 4); const m = +t.slice(5, 7), d = +t.slice(8, 10)
  y -= m <= 2 ? 1 : 0
  const era = Math.floor(y / 400), yoe = y - era * 400
  const doy = Math.floor((153 * (m + (m > 2 ? -3 : 9)) + 2) / 5) + d - 1
  const doe = yoe * 365 + Math.floor(yoe / 4) - Math.floor(yoe / 100) + doy
  const days = era * 146097 + doe - 719468
  return days * 86400 + +t.slice(11, 13) * 3600 + +t.slice(14, 16) * 60 + +t.slice(17, 19)
}
function fromSeconds(sec) {
  const days = Math.floor(sec / 86400), rem = sec - days * 86400
  const z = days + 719468, era = Math.floor(z / 146097), doe = z - era * 146097
  const yoe = Math.floor((doe - Math.floor(doe / 1460) + Math.floor(doe / 36524) - Math.floor(doe / 146096)) / 365)
  const doy = doe - (365 * yoe + Math.floor(yoe / 4) - Math.floor(yoe / 100))
  const mp = Math.floor((5 * doy + 2) / 153), d = doy - Math.floor((153 * mp + 2) / 5) + 1, m = mp + (mp < 10 ? 3 : -9)
  const y = yoe + era * 400 + (m <= 2 ? 1 : 0)
  const p = (n, w = 2) => String(n).padStart(w, '0')
  return `${p(y, 4)}-${p(m)}-${p(d)}T${p(Math.floor(rem / 3600))}:${p(Math.floor(rem / 60) % 60)}:${p(rem % 60)}Z`
}

// Sérialisation canonique (voir audit.md §2).
function canonStr(s) {
  let out = '"'
  for (const ch of s) {
    const c = ch.codePointAt(0)
    if (ch === '"') out += '\\"'
    else if (ch === '\\') out += '\\\\'
    else if (c === 8) out += '\\b'
    else if (c === 9) out += '\\t'
    else if (c === 10) out += '\\n'
    else if (c === 12) out += '\\f'
    else if (c === 13) out += '\\r'
    else if (c < 0x20) out += '\\u' + c.toString(16).padStart(4, '0')
    else out += ch
  }
  return out + '"'
}
const cpCmp = (a, b) => { const x = [...a].map((c) => c.codePointAt(0)), y = [...b].map((c) => c.codePointAt(0)); for (let i = 0; i < Math.min(x.length, y.length); i++) if (x[i] !== y[i]) return x[i] - y[i]; return x.length - y.length }
function canon(v) {
  if (v === null) return 'null'
  if (typeof v === 'boolean') return v ? 'true' : 'false'
  if (typeof v === 'number') return String(v === 0 ? 0 : v)
  if (typeof v === 'string') return canonStr(v)
  if (Array.isArray(v)) return '[' + v.map(canon).join(',') + ']'
  return '{' + Object.keys(v).sort(cpCmp).map((k) => canonStr(k) + ':' + canon(v[k])).join(',') + '}'
}
const sha = (s) => createHash('sha256').update(Buffer.from(s, 'utf8')).digest('hex')
function hashOf(org, e) {
  return sha(canon({ action: e.action, actor: e.actor, at: e.at, data: e.data, event_id: e.event_id, org, prev_hash: e.prev_hash, seq: e.seq, severity: e.severity, target_id: e.target_id, target_type: e.target_type }))
}

function data(v, normalize) {
  if (v === null || typeof v !== 'object' || Array.isArray(v)) bad()
  const keys = Object.keys(v)
  if (keys.length > 20) bad()
  const out = {}
  for (const k of keys.sort(cpCmp)) {
    if (!KEY_RE.test(k)) bad()
    const x = v[k]
    if (x === null || typeof x === 'boolean') out[k] = x
    else if (typeof x === 'number') { if (!Number.isSafeInteger(x)) bad(); out[k] = x === 0 ? 0 : x }
    else if (typeof x === 'string') {
      if (!x.isWellFormed()) bad()
      const s = normalize ? x.normalize('NFC') : x
      if ([...s].length > 200) bad()
      out[k] = s
    } else bad()
  }
  return out
}
function eventArgs(a, withOrg) {
  shape(a, withOrg ? ['org', 'actor', 'action', 'target_type', 'target_id'] : ['actor', 'action', 'target_type', 'target_id'], ['severity', 'data', 'event_id'])
  return {
    actor: str(a.actor, ACTOR_RE), action: str(a.action, ACTION_RE, 64),
    target_type: str(a.target_type, TTYPE_RE), target_id: str(a.target_id, TID_RE),
    severity: has(a, 'severity') ? oneOf(a.severity, SEVERITIES) : 'info',
    data: has(a, 'data') ? data(a.data, true) : {},
    event_id: has(a, 'event_id') ? str(a.event_id, EID_RE) : null,
  }
}
const content = (e) => canon({ actor: e.actor, action: e.action, severity: e.severity, target_type: e.target_type, target_id: e.target_id, data: e.data })
const view = (e) => ({ seq: e.seq, at: e.at, actor: e.actor, action: e.action, severity: e.severity, target_type: e.target_type, target_id: e.target_id, event_id: e.event_id, data: e.data, prev_hash: e.prev_hash, hash: e.hash })

function filters(a) {
  const f = {
    actor: has(a, 'actor') ? str(a.actor, ACTOR_RE) : null,
    action_prefix: has(a, 'action_prefix') ? str(a.action_prefix, ACTION_RE, 64) : null,
    target_type: has(a, 'target_type') ? str(a.target_type, TTYPE_RE) : null,
    target_id: has(a, 'target_id') ? str(a.target_id, TID_RE) : null,
    severity_min: has(a, 'severity_min') ? oneOf(a.severity_min, SEVERITIES) : null,
    from: has(a, 'from') ? instant(a.from) : null,
    to: has(a, 'to') ? instant(a.to) : null,
  }
  if (f.target_id !== null && f.target_type === null) bad()
  return f
}
const FILTER_KEYS = ['actor', 'action_prefix', 'target_type', 'target_id', 'severity_min', 'from', 'to']
function matches(f, e) {
  return (f.actor === null || e.actor === f.actor)
    && (f.action_prefix === null || e.action === f.action_prefix || e.action.startsWith(f.action_prefix + '.'))
    && (f.target_type === null || e.target_type === f.target_type)
    && (f.target_id === null || e.target_id === f.target_id)
    && (f.severity_min === null || SEVERITIES.indexOf(e.severity) >= SEVERITIES.indexOf(f.severity_min))
    && (f.from === null || e.at >= f.from)
    && (f.to === null || e.at < f.to)
}
const csvField = (s) => (/[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s)

export function createModule(ctx) {
  const state = ctx.state ?? { orgs: {} }
  const fresh = () => ({ events: [], last_seq: 0, head_hash: ZERO, anchor_hash: ZERO, purged_through: 0, retention_days: null, holds: {}, last_at: null })
  const org = (id) => (state.orgs[id] ??= fresh())
  const peek = (id) => state.orgs[id] ?? fresh()
  const byEventId = (o, id) => o.events.find((e) => e.event_id === id)
  const held = (o, e) => Object.values(o.holds).some((h) => h.target_type === e.target_type && (h.target_id === null || h.target_id === e.target_id))

  // Contrôles communs à append et append_batch ; rend la liste des nouveaux à créer.
  function admit(o, list, at) {
    const out = []
    for (const ev of list) {
      if (ev.event_id !== null) {
        const old = byEventId(o, ev.event_id)
        if (old) { if (content(old) !== content(ev)) fail('CONFLICT'); out.push({ old }); continue }
      }
      out.push({ ev })
    }
    const fresh = out.filter((x) => x.ev).length
    if (fresh > 0 && o.last_at !== null && at < o.last_at) fail('FAILED_PRECONDITION')
    if (o.events.length + fresh > MAX_RETAINED) fail('RESOURCE_EXHAUSTED')
    return out
  }
  function write(orgId, items, at) {
    const o = org(orgId)
    return items.map((x) => {
      if (x.old) return { duplicate: true, event: view(x.old) }
      const e = { seq: o.last_seq + 1, at, ...x.ev, prev_hash: o.head_hash }
      e.hash = hashOf(orgId, e)
      o.events.push(e); o.last_seq = e.seq; o.head_hash = e.hash; o.last_at = at
      return { duplicate: false, event: view(e) }
    })
  }

  const ops = {
    'audit.append'(a, req) {
      const ev = eventArgs(a, true)
      const orgId = str(a.org, ORG_RE)
      const items = admit(peek(orgId), [ev], req.at)
      const [r] = write(orgId, items, req.at)
      if (!r.duplicate) ctx.touch()
      return { ok: true, duplicate: r.duplicate, event: r.event }
    },
    'audit.append_batch'(a, req) {
      shape(a, ['org', 'events'])
      const orgId = str(a.org, ORG_RE)
      if (!Array.isArray(a.events) || a.events.length < 1 || a.events.length > 50) bad()
      const list = a.events.map((x) => eventArgs(x, false))
      const ids = list.map((x) => x.event_id).filter((x) => x !== null)
      if (new Set(ids).size !== ids.length) bad()
      const items = admit(peek(orgId), list, req.at)
      const rs = write(orgId, items, req.at)
      const appended = rs.filter((r) => !r.duplicate).length
      if (appended > 0) ctx.touch()
      return { ok: true, appended, duplicates: rs.length - appended, events: rs.map((r) => r.event) }
    },
    'audit.get'(a) {
      shape(a, ['org', 'seq'])
      const orgId = str(a.org, ORG_RE), seq = int(a.seq, 1, 1000000000)
      const o = peek(orgId)
      if (seq > o.last_seq) fail('NOT_FOUND')
      if (seq <= o.purged_through) fail('FAILED_PRECONDITION')
      return { ok: true, event: view(o.events[seq - o.purged_through - 1]) }
    },
    'audit.query'(a) {
      shape(a, ['org'], [...FILTER_KEYS, 'order', 'limit', 'cursor'])
      const orgId = str(a.org, ORG_RE), f = filters(a)
      const order = has(a, 'order') ? oneOf(a.order, ['asc', 'desc']) : 'desc'
      const limit = has(a, 'limit') ? int(a.limit, 1, 100) : 20
      let after = null
      if (has(a, 'cursor')) {
        const m = typeof a.cursor === 'string' && /^(asc|desc):([1-9][0-9]{0,9})$/.exec(a.cursor)
        if (!m || m[1] !== order) bad()
        after = +m[2]
      }
      if (f.from !== null && f.to !== null && f.from > f.to) fail('OUT_OF_RANGE')
      let list = peek(orgId).events.filter((e) => matches(f, e))
      if (order === 'desc') list = list.slice().reverse()
      if (after !== null) list = list.filter((e) => (order === 'asc' ? e.seq > after : e.seq < after))
      const page = list.slice(0, limit)
      return { ok: true, events: page.map(view), next_cursor: list.length > limit ? `${order}:${page[page.length - 1].seq}` : null }
    },
    'audit.count'(a) {
      shape(a, ['org', 'group_by'], [...FILTER_KEYS, 'top'])
      const orgId = str(a.org, ORG_RE)
      const by = oneOf(a.group_by, ['actor', 'action', 'target_type', 'severity', 'day'])
      const f = filters(a)
      const top = has(a, 'top') ? int(a.top, 1, 100) : 20
      if (f.from !== null && f.to !== null && f.from > f.to) fail('OUT_OF_RANGE')
      const m = new Map()
      let total = 0
      for (const e of peek(orgId).events) {
        if (!matches(f, e)) continue
        total++
        const k = by === 'day' ? e.at.slice(0, 10) : e[by]
        m.set(k, (m.get(k) ?? 0) + 1)
      }
      const groups = [...m].map(([key, count]) => ({ key, count })).sort((x, y) => y.count - x.count || cpCmp(x.key, y.key))
      const shown = groups.slice(0, top)
      return { ok: true, group_by: by, total, groups: shown, other: total - shown.reduce((n, g) => n + g.count, 0) }
    },
    'audit.export'(a) {
      shape(a, ['org', 'format'], ['from_seq', 'to_seq'])
      const orgId = str(a.org, ORG_RE), format = oneOf(a.format, ['jsonl', 'csv'])
      const from = has(a, 'from_seq') ? int(a.from_seq, 1, 1000000000) : 1
      const to = has(a, 'to_seq') ? int(a.to_seq, 1, 1000000000) : 1000000000
      if (from > to) fail('OUT_OF_RANGE')
      const list = peek(orgId).events.filter((e) => e.seq >= from && e.seq <= to)
      if (list.length > MAX_EXPORT) fail('RESOURCE_EXHAUSTED')
      let text
      if (format === 'jsonl') text = list.map((e) => canon(view(e)) + '\n').join('')
      else {
        text = 'seq,at,actor,action,severity,target_type,target_id,event_id,data,prev_hash,hash\r\n'
        for (const e of list) text += [String(e.seq), e.at, e.actor, e.action, e.severity, e.target_type, e.target_id, e.event_id ?? '', canon(e.data), e.prev_hash, e.hash].map(csvField).join(',') + '\r\n'
      }
      return { ok: true, format, count: list.length, first_seq: list.length ? list[0].seq : null, last_seq: list.length ? list[list.length - 1].seq : null, content: text }
    },
    'audit.verify'(a) {
      shape(a, ['org'], ['from_seq', 'to_seq'])
      const orgId = str(a.org, ORG_RE)
      const from = has(a, 'from_seq') ? int(a.from_seq, 1, 1000000000) : 1
      const to = has(a, 'to_seq') ? int(a.to_seq, 1, 1000000000) : 1000000000
      if (from > to) fail('OUT_OF_RANGE')
      const o = peek(orgId)
      let prevHash = o.anchor_hash, prevSeq = o.purged_through, checked = 0, failure = null, first = null, last = null
      for (const e of o.events) {
        if (e.seq > to) break
        if (e.seq >= from) {
          let reason = null
          if (e.seq !== prevSeq + 1) reason = 'seq_gap'
          else if (e.prev_hash !== prevHash) reason = 'prev_hash_mismatch'
          else if (hashOf(orgId, e) !== e.hash) reason = 'hash_mismatch'
          if (reason) { failure = { seq: e.seq, reason }; break }
          checked++; first ??= e.seq; last = e.seq
        }
        prevHash = e.hash; prevSeq = e.seq
      }
      return { ok: true, valid: failure === null, checked, first_seq: first, last_seq: last, head_hash: o.head_hash, failure }
    },
    'audit.verify_chain'(a) {
      shape(a, ['org', 'records'], ['expected_prev_hash'])
      const orgId = str(a.org, ORG_RE)
      if (!Array.isArray(a.records) || a.records.length < 1 || a.records.length > 200) bad()
      const recs = a.records.map((r) => {
        shape(r, ['seq', 'at', 'actor', 'action', 'severity', 'target_type', 'target_id', 'event_id', 'data', 'prev_hash', 'hash'])
        return {
          seq: int(r.seq, 1, 1000000000), at: instant(r.at), actor: str(r.actor, ACTOR_RE), action: str(r.action, ACTION_RE, 64),
          severity: oneOf(r.severity, SEVERITIES), target_type: str(r.target_type, TTYPE_RE), target_id: str(r.target_id, TID_RE),
          event_id: r.event_id === null ? null : str(r.event_id, EID_RE), data: data(r.data, false),
          prev_hash: str(r.prev_hash, HASH_RE), hash: str(r.hash, HASH_RE),
        }
      })
      const expected = has(a, 'expected_prev_hash') ? str(a.expected_prev_hash, HASH_RE) : null
      let failure = null
      for (let i = 0; i < recs.length && !failure; i++) {
        const r = recs[i], p = recs[i - 1]
        let reason = null
        if (p && r.seq !== p.seq + 1) reason = 'seq_gap'
        else if (p && r.at < p.at) reason = 'time_regression'
        else if (p ? r.prev_hash !== p.hash : expected !== null && r.prev_hash !== expected) reason = 'prev_hash_mismatch'
        else if (hashOf(orgId, r) !== r.hash) reason = 'hash_mismatch'
        if (reason) failure = { index: i, seq: r.seq, reason }
      }
      return { ok: true, valid: failure === null, checked: failure ? failure.index : recs.length, head_hash: failure ? null : recs[recs.length - 1].hash, failure }
    },
    'audit.set_retention'(a) {
      shape(a, ['org', 'days'])
      const orgId = str(a.org, ORG_RE)
      const days = a.days === null ? null : int(a.days, 1, 3650)
      const o = org(orgId), previous = o.retention_days
      o.retention_days = days
      ctx.touch()
      return { ok: true, retention_days: days, previous }
    },
    'audit.purge'(a, req) {
      shape(a, ['org'])
      const orgId = str(a.org, ORG_RE)
      const o = peek(orgId)
      if (o.retention_days === null) fail('FAILED_PRECONDITION')
      const cutoff = fromSeconds(toSeconds(req.at) - o.retention_days * 86400)
      let n = 0, stoppedBy = null
      for (const e of o.events) {
        if (e.at >= cutoff) break
        if (held(o, e)) { stoppedBy = e.seq; break }
        n++
      }
      if (n > 0) {
        const gone = o.events.splice(0, n)
        o.purged_through = gone[n - 1].seq
        o.anchor_hash = gone[n - 1].hash
        ctx.touch()
      }
      return { ok: true, cutoff, purged: n, purged_through: o.purged_through, anchor_hash: o.anchor_hash, stopped_by_hold: stoppedBy, remaining: o.events.length }
    },
    'audit.place_hold'(a, req) {
      shape(a, ['org', 'hold_id', 'target_type'], ['target_id', 'reason'])
      const orgId = str(a.org, ORG_RE), id = str(a.hold_id, HOLD_RE), tt = str(a.target_type, TTYPE_RE)
      const tid = has(a, 'target_id') ? str(a.target_id, TID_RE) : null
      const reason = has(a, 'reason') ? text(a.reason, 0, 140) : ''
      const o = peek(orgId)
      if (o.holds[id]) fail('ALREADY_EXISTS')
      if (Object.keys(o.holds).length >= MAX_HOLDS) fail('RESOURCE_EXHAUSTED')
      const h = { hold_id: id, target_type: tt, target_id: tid, reason, placed_at: req.at }
      org(orgId).holds[id] = h
      ctx.touch()
      const matching = o.events.filter((e) => e.target_type === tt && (tid === null || e.target_id === tid)).length
      return { ok: true, hold: h, matching }
    },
    'audit.release_hold'(a) {
      shape(a, ['org', 'hold_id'])
      const orgId = str(a.org, ORG_RE), id = str(a.hold_id, HOLD_RE)
      const o = peek(orgId)
      if (!o.holds[id]) fail('NOT_FOUND')
      delete o.holds[id]
      ctx.touch()
      return { ok: true, hold_id: id, released: true, remaining_holds: Object.keys(o.holds).length }
    },
    'audit.stats'(a) {
      shape(a, ['org'])
      const orgId = str(a.org, ORG_RE), o = peek(orgId)
      return {
        ok: true, org: orgId, count: o.events.length,
        first_seq: o.events.length ? o.events[0].seq : null, last_seq: o.last_seq,
        head_hash: o.head_hash, purged_through: o.purged_through, anchor_hash: o.anchor_hash,
        retention_days: o.retention_days, last_at: o.last_at,
        holds: Object.values(o.holds).sort((x, y) => cmp(x.hold_id, y.hold_id)),
      }
    },
  }

  const operations = {}
  for (const [name, fn] of Object.entries(ops)) {
    operations[name] = (args, req) => {
      try { return fn(args, req) } catch (e) { if (e instanceof Fail) return { ok: false, error: e.code }; throw e }
    }
  }
  return { operations, snapshot: () => state }
}
