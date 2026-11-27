// Module de fond `settings` (F-PLATFORM-XL) — référence compacte. Voir modules/settings.md.
const ID = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/
const KEY = /^[a-z][a-z0-9_]{0,31}(\.[a-z][a-z0-9_]{0,31}){0,3}$/
const ENUM_VALUE = /^[a-z0-9][a-z0-9_-]{0,31}$/
const TYPES = ['bool', 'int', 'string', 'enum', 'string_list']
const SCOPES = ['org', 'site', 'user']
const KINDS = ['setting', 'flag']
const MAX_DEFS = 200, MAX_FLAGS = 100
const CURSOR = /^[0-9]{1,9}$/

class Fail extends Error { constructor(code) { super(code); this.code = code } }
const fail = (c) => { throw new Fail(c) }
const own = (m, k) => (Object.hasOwn(m, k) ? m[k] : undefined)
const IA = 'INVALID_ARGUMENT', FP = 'FAILED_PRECONDITION', OOR = 'OUT_OF_RANGE'
const cps = (s) => [...s].length
const isObj = (v) => v !== null && typeof v === 'object' && !Array.isArray(v)
const isInt = (v) => Number.isSafeInteger(v)
const int = (min, max) => (v) => isInt(v) && v >= min && v <= max
const id = (v) => typeof v === 'string' && ID.test(v)
const key = (v) => typeof v === 'string' && cps(v) <= 64 && KEY.test(v)
const bool = (v) => typeof v === 'boolean'
const oneOf = (l) => (v) => l.includes(v)
const desc = (v) => typeof v === 'string' && cps(v.normalize('NFC')) <= 200
const idList = (v) => Array.isArray(v) && v.length <= 100 && v.every(id) && new Set(v).size === v.length
const rawValue = (v) => typeof v === 'boolean' || isInt(v) || (typeof v === 'string' && cps(v) <= 4096)
  || (Array.isArray(v) && v.length <= 100 && v.every((x) => typeof x === 'string' && cps(x) <= 4096))
function cmpCP(a, b) {
  const x = [...a], y = [...b]
  for (let i = 0; i < Math.min(x.length, y.length); i++) { const c = x[i].codePointAt(0) - y[i].codePointAt(0); if (c) return c }
  return x.length - y.length
}
function check(args, spec) {
  if (!isObj(args)) fail(IA)
  for (const k of Object.keys(args)) if (!Object.hasOwn(spec, k)) fail(IA)
  for (const [k, [req, ok]] of Object.entries(spec)) {
    if (!Object.hasOwn(args, k)) { if (req) fail(IA); continue }
    if (!ok(args[k])) fail(IA)
  }
}
export function fnv1a32(s) {
  let h = 0x811c9dc5
  for (const b of new TextEncoder().encode(s)) { h ^= b; h = Math.imul(h, 0x01000193) >>> 0 }
  return h >>> 0
}

// Contraintes : forme selon le type -> forme normalisée, ou null si mal formée.
function normConstraints(type, c) {
  if (c !== undefined && !isObj(c)) return null
  c = c ?? {}
  const only = (ks) => Object.keys(c).every((k) => ks.includes(k))
  switch (type) {
    case 'bool': return only([]) ? {} : null
    case 'int': {
      if (!only(['min', 'max'])) return null
      const min = c.min ?? null, max = c.max ?? null
      if ((min !== null && !isInt(min)) || (max !== null && !isInt(max)) || (min !== null && max !== null && min > max)) return null
      return { min, max }
    }
    case 'string': {
      if (!only(['min_len', 'max_len'])) return null
      const min_len = c.min_len ?? 0, max_len = c.max_len ?? 256
      if (!int(0, 4096)(min_len) || !int(0, 4096)(max_len) || min_len > max_len) return null
      return { min_len, max_len }
    }
    case 'enum': {
      if (!only(['values']) || !Array.isArray(c.values) || c.values.length < 1 || c.values.length > 50) return null
      if (!c.values.every((v) => typeof v === 'string' && ENUM_VALUE.test(v)) || new Set(c.values).size !== c.values.length) return null
      return { values: [...c.values] }
    }
    case 'string_list': {
      if (!only(['max_items', 'max_item_len'])) return null
      const max_items = c.max_items ?? 20, max_item_len = c.max_item_len ?? 64
      if (!int(0, 100)(max_items) || !int(1, 4096)(max_item_len)) return null
      return { max_items, max_item_len }
    }
  }
}
// Type : la valeur brute a-t-elle le type ? Retourne la valeur normalisée (NFC, liste triée) ou undefined.
function typed(type, v) {
  switch (type) {
    case 'bool': return typeof v === 'boolean' ? v : undefined
    case 'int': return isInt(v) ? v : undefined
    case 'string': case 'enum': return typeof v === 'string' ? v.normalize('NFC') : undefined
    case 'string_list': return Array.isArray(v) ? v.map((x) => x.normalize('NFC')).sort(cmpCP) : undefined
  }
}
// Contrainte : true si la valeur normalisée respecte les contraintes.
function fits(type, c, v) {
  switch (type) {
    case 'bool': return true
    case 'int': return (c.min === null || v >= c.min) && (c.max === null || v <= c.max)
    case 'string': return cps(v) >= c.min_len && cps(v) <= c.max_len
    case 'enum': return c.values.includes(v)
    case 'string_list': return v.length <= c.max_items && v.every((x) => cps(x) >= 1 && cps(x) <= c.max_item_len) && new Set(v).size === v.length
  }
}
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b)
const scopeKey = (scope, sid) => (scope === 'org' ? 'org' : `${scope}:${sid}`)

export function createModule(ctx) {
  const state = ctx.state ?? { orgs: {} }
  const blank = () => ({ defs: {}, ov: {}, flags: {}, hist: [], hseq: 0 })
  const org = (o) => (own(state.orgs, o) ?? (state.orgs[o] = blank()))
  const peek = (o) => own(state.orgs, o) ?? blank()

  function defView(k, d) {
    return { key: k, type: d.type, description: d.description, default: structuredClone(d.default), constraints: structuredClone(d.constraints),
      scopes: [...d.scopes], locked: d.locked, revision: d.revision, created_at: d.created_at, updated_at: d.updated_at }
  }
  const defSummary = (d) => ({ type: d.type, default: structuredClone(d.default), constraints: structuredClone(d.constraints), scopes: [...d.scopes] })
  function flagView(f) {
    return { flag: f.flag, description: f.description, enabled: f.enabled, rollout_bp: f.rollout_bp, allow: [...f.allow], deny: [...f.deny],
      sites: [...f.sites], salt: f.salt, version: f.version, created_at: f.created_at, updated_at: f.updated_at }
  }
  const flagSummary = (f) => ({ enabled: f.enabled, rollout_bp: f.rollout_bp, allow: [...f.allow], deny: [...f.deny], sites: [...f.sites] })
  function record(o, at, e) {
    o.hist.push({ seq: ++o.hseq, at, kind: e.kind ?? 'setting', key: e.key, action: e.action, scope: e.scope ?? 'org', scope_id: e.scope_id ?? null,
      old_value: e.old_value ?? null, new_value: e.new_value ?? null, actor: e.actor, revision: e.revision })
  }
  function scopeArgsOk(a) { return a.scope === 'org' ? a.scope_id === undefined : a.scope_id !== undefined }
  function resolveOne(o, k, d, site, user) {
    const ov = own(o.ov, k) ?? {}
    if (!d.locked && user !== undefined && Object.hasOwn(ov, `user:${user}`)) return { value: ov[`user:${user}`], source: 'user' }
    if (!d.locked && site !== undefined && Object.hasOwn(ov, `site:${site}`)) return { value: ov[`site:${site}`], source: 'site' }
    if (Object.hasOwn(ov, 'org')) return { value: ov.org, source: 'org' }
    return { value: d.default, source: 'default' }
  }
  const scopesOk = (v) => Array.isArray(v) && v.length >= 1 && v.every((s) => SCOPES.includes(s)) && new Set(v).size === v.length
  const sortIds = (l) => [...l].sort(cmpCP)

  const ops = {
    'settings.define'(a, req) {
      check(a, { org: [1, id], key: [1, key], type: [1, oneOf(TYPES)], default: [1, rawValue], constraints: [0, isObj], scopes: [0, scopesOk], description: [0, desc], actor: [1, id] })
      const c = normConstraints(a.type, a.constraints)
      if (c === null) fail(IA)
      const dv = typed(a.type, a.default)
      if (dv === undefined || !fits(a.type, c, dv)) fail(IA)
      const o = peek(a.org)
      if (own(o.defs, a.key)) fail('ALREADY_EXISTS')
      if (Object.keys(o.defs).length >= MAX_DEFS) fail('RESOURCE_EXHAUSTED')
      const w = org(a.org)
      const d = w.defs[a.key] = { type: a.type, description: (a.description ?? '').normalize('NFC'), default: dv, constraints: c,
        scopes: SCOPES.filter((s) => (a.scopes ?? SCOPES).includes(s)), locked: false, revision: 1, created_at: req.at, updated_at: req.at }
      record(w, req.at, { key: a.key, action: 'define', new_value: defSummary(d), actor: a.actor, revision: 1 })
      ctx.touch()
      return { ok: true, ...defView(a.key, d) }
    },
    'settings.redefine'(a, req) {
      check(a, { org: [1, id], key: [1, key], type: [1, oneOf(TYPES)], default: [0, rawValue], constraints: [0, isObj], scopes: [0, scopesOk], description: [0, desc],
        actor: [1, id], expected_revision: [0, int(0, 1e9)] })
      let c = null
      if (a.constraints !== undefined) { c = normConstraints(a.type, a.constraints); if (c === null) fail(IA) }
      let dv
      if (a.default !== undefined) { dv = typed(a.type, a.default); if (dv === undefined || (c && !fits(a.type, c, dv))) fail(IA) }
      const o = peek(a.org), d = own(o.defs, a.key)
      if (!d) fail('NOT_FOUND')
      if (a.expected_revision !== undefined && a.expected_revision !== d.revision) fail('CONFLICT')
      if (a.type !== d.type) fail(FP)
      const next = { ...d, description: a.description !== undefined ? a.description.normalize('NFC') : d.description, default: dv !== undefined ? dv : d.default,
        constraints: c ?? d.constraints, scopes: a.scopes ? SCOPES.filter((s) => a.scopes.includes(s)) : d.scopes }
      if (!fits(d.type, next.constraints, next.default)) fail(FP)
      for (const [sk, v] of Object.entries(own(o.ov, a.key) ?? {})) {
        if (!next.scopes.includes(sk.split(':')[0]) || !fits(d.type, next.constraints, v)) fail(FP)
      }
      const changed = !same(defSummary(next), defSummary(d)) || next.description !== d.description
      if (changed) {
        const old = defSummary(d)
        next.revision = d.revision + 1; next.updated_at = req.at
        o.defs[a.key] = next
        record(o, req.at, { key: a.key, action: 'redefine', old_value: old, new_value: defSummary(next), actor: a.actor, revision: next.revision })
        ctx.touch()
      }
      return { ok: true, ...defView(a.key, own(o.defs, a.key)), changed }
    },
    'settings.get_definition'(a) {
      check(a, { org: [1, id], key: [1, key] })
      const d = own(peek(a.org).defs, a.key)
      if (!d) fail('NOT_FOUND')
      return { ok: true, ...defView(a.key, d) }
    },
    'settings.list_definitions'(a) {
      check(a, { org: [1, id], prefix: [0, (v) => typeof v === 'string' && cps(v) <= 64], cursor: [0, key], limit: [0, int(1, 100)] })
      const all = Object.keys(peek(a.org).defs).filter((k) => (a.prefix === undefined || k.startsWith(a.prefix)) && (a.cursor === undefined || cmpCP(k, a.cursor) > 0)).sort(cmpCP)
      const lim = a.limit ?? 20, page = all.slice(0, lim), defs = peek(a.org).defs
      return { ok: true, items: page.map((k) => defView(k, own(defs, k))), next_cursor: all.length > lim ? page[page.length - 1] : null }
    },
    'settings.set'(a, req) {
      check(a, { org: [1, id], key: [1, key], scope: [1, oneOf(SCOPES)], scope_id: [0, id], value: [1, rawValue], actor: [1, id], expected_revision: [0, int(0, 1e9)] })
      if (!scopeArgsOk(a)) fail(IA)
      const o = peek(a.org), d = own(o.defs, a.key)
      if (!d) fail('NOT_FOUND')
      if (!d.scopes.includes(a.scope)) fail(FP)
      if (d.locked && a.scope !== 'org') fail(FP)
      if (a.expected_revision !== undefined && a.expected_revision !== d.revision) fail('CONFLICT')
      const v = typed(d.type, a.value)
      if (v === undefined) fail(FP)
      if (!fits(d.type, d.constraints, v)) fail(OOR)
      const sk = scopeKey(a.scope, a.scope_id), ov = (own(o.ov, a.key) ?? (o.ov[a.key] = {}))
      const had = Object.hasOwn(ov, sk), changed = !had || !same(ov[sk], v)
      if (changed) {
        const old = had ? ov[sk] : null
        ov[sk] = v; d.revision++; d.updated_at = req.at
        record(org(a.org), req.at, { key: a.key, action: 'set', scope: a.scope, scope_id: a.scope_id, old_value: old, new_value: v, actor: a.actor, revision: d.revision })
        ctx.touch()
      }
      return { ok: true, key: a.key, scope: a.scope, scope_id: a.scope_id ?? null, value: structuredClone(v), revision: d.revision, changed }
    },
    'settings.unset'(a, req) {
      check(a, { org: [1, id], key: [1, key], scope: [1, oneOf(SCOPES)], scope_id: [0, id], actor: [1, id], expected_revision: [0, int(0, 1e9)] })
      if (!scopeArgsOk(a)) fail(IA)
      const o = peek(a.org), d = own(o.defs, a.key)
      if (!d) fail('NOT_FOUND')
      if (a.expected_revision !== undefined && a.expected_revision !== d.revision) fail('CONFLICT')
      const sk = scopeKey(a.scope, a.scope_id), ov = own(o.ov, a.key)
      if (!ov || !Object.hasOwn(ov, sk)) fail('NOT_FOUND')
      const old = ov[sk]
      delete ov[sk]
      if (!Object.keys(ov).length) delete o.ov[a.key]
      d.revision++; d.updated_at = req.at
      record(o, req.at, { key: a.key, action: 'unset', scope: a.scope, scope_id: a.scope_id, old_value: old, actor: a.actor, revision: d.revision })
      ctx.touch()
      return { ok: true, key: a.key, scope: a.scope, scope_id: a.scope_id ?? null, revision: d.revision }
    },
    'settings.set_lock'(a, req) {
      check(a, { org: [1, id], key: [1, key], locked: [1, bool], actor: [1, id], expected_revision: [0, int(0, 1e9)] })
      const o = peek(a.org), d = own(o.defs, a.key)
      if (!d) fail('NOT_FOUND')
      if (a.expected_revision !== undefined && a.expected_revision !== d.revision) fail('CONFLICT')
      const changed = d.locked !== a.locked
      if (changed) {
        d.locked = a.locked; d.revision++; d.updated_at = req.at
        record(o, req.at, { key: a.key, action: a.locked ? 'lock' : 'unlock', old_value: !a.locked, new_value: a.locked, actor: a.actor, revision: d.revision })
        ctx.touch()
      }
      return { ok: true, key: a.key, locked: d.locked, revision: d.revision, changed }
    },
    'settings.resolve'(a) {
      check(a, { org: [1, id], key: [1, key], site: [0, id], user: [0, id] })
      const o = peek(a.org), d = own(o.defs, a.key)
      if (!d) fail('NOT_FOUND')
      const r = resolveOne(o, a.key, d, a.site, a.user)
      return { ok: true, key: a.key, type: d.type, value: structuredClone(r.value), source: r.source, locked: d.locked, revision: d.revision }
    },
    'settings.resolve_all'(a) {
      check(a, { org: [1, id], site: [0, id], user: [0, id], prefix: [0, (v) => typeof v === 'string' && cps(v) <= 64] })
      const o = peek(a.org)
      const keys = Object.keys(o.defs).filter((k) => a.prefix === undefined || k.startsWith(a.prefix)).sort(cmpCP)
      return { ok: true, site: a.site ?? null, user: a.user ?? null,
        values: keys.map((k) => { const r = resolveOne(o, k, own(o.defs, k), a.site, a.user); return { key: k, value: structuredClone(r.value), source: r.source } }) }
    },
    'settings.history'(a) {
      check(a, { org: [1, id], kind: [0, oneOf(KINDS)], key: [0, key], scope: [0, oneOf(SCOPES)], scope_id: [0, id], actor: [0, id],
        cursor: [0, (v) => typeof v === 'string' && CURSOR.test(v)], limit: [0, int(1, 100)] })
      const before = a.cursor === undefined ? Infinity : Number(a.cursor)
      const all = peek(a.org).hist.filter((e) => e.seq < before && (a.kind === undefined || e.kind === a.kind) && (a.key === undefined || e.key === a.key)
        && (a.scope === undefined || e.scope === a.scope) && (a.scope_id === undefined || e.scope_id === a.scope_id) && (a.actor === undefined || e.actor === a.actor)).reverse()
      const lim = a.limit ?? 20, page = all.slice(0, lim)
      return { ok: true, entries: structuredClone(page), next_cursor: all.length > lim ? String(page[page.length - 1].seq) : null }
    },
    'settings.define_flag'(a, req) {
      check(a, { org: [1, id], flag: [1, key], actor: [1, id], description: [0, desc], enabled: [0, bool], rollout_bp: [0, int(0, 10000)],
        allow: [0, idList], deny: [0, idList], sites: [0, idList], salt: [0, id] })
      if ((a.allow ?? []).some((s) => (a.deny ?? []).includes(s))) fail(IA)
      const o = peek(a.org)
      if (own(o.flags, a.flag)) fail('ALREADY_EXISTS')
      if (Object.keys(o.flags).length >= MAX_FLAGS) fail('RESOURCE_EXHAUSTED')
      const w = org(a.org)
      const f = w.flags[a.flag] = { flag: a.flag, description: (a.description ?? '').normalize('NFC'), enabled: a.enabled ?? false, rollout_bp: a.rollout_bp ?? 0,
        allow: sortIds(a.allow ?? []), deny: sortIds(a.deny ?? []), sites: sortIds(a.sites ?? []), salt: a.salt ?? a.flag, version: 1, created_at: req.at, updated_at: req.at }
      record(w, req.at, { kind: 'flag', key: a.flag, action: 'flag_define', new_value: flagSummary(f), actor: a.actor, revision: 1 })
      ctx.touch()
      return { ok: true, ...flagView(f) }
    },
    'settings.update_flag'(a, req) {
      check(a, { org: [1, id], flag: [1, key], actor: [1, id], description: [0, desc], enabled: [0, bool], rollout_bp: [0, int(0, 10000)],
        allow: [0, idList], deny: [0, idList], sites: [0, idList], expected_version: [0, int(0, 1e9)] })
      if (a.allow && a.deny && a.allow.some((s) => a.deny.includes(s))) fail(IA)
      const o = peek(a.org), f = own(o.flags, a.flag)
      if (!f) fail('NOT_FOUND')
      if (a.expected_version !== undefined && a.expected_version !== f.version) fail('CONFLICT')
      const next = { ...f, description: a.description !== undefined ? a.description.normalize('NFC') : f.description, enabled: a.enabled ?? f.enabled,
        rollout_bp: a.rollout_bp ?? f.rollout_bp, allow: a.allow ? sortIds(a.allow) : f.allow, deny: a.deny ? sortIds(a.deny) : f.deny, sites: a.sites ? sortIds(a.sites) : f.sites }
      if (next.allow.some((s) => next.deny.includes(s))) fail(FP)
      const changed = !same(flagSummary(next), flagSummary(f)) || next.description !== f.description
      if (changed) {
        next.version = f.version + 1; next.updated_at = req.at
        o.flags[a.flag] = next
        record(o, req.at, { kind: 'flag', key: a.flag, action: 'flag_update', old_value: flagSummary(f), new_value: flagSummary(next), actor: a.actor, revision: next.version })
        ctx.touch()
      }
      return { ok: true, ...flagView(own(o.flags, a.flag)), changed }
    },
    'settings.get_flag'(a) {
      check(a, { org: [1, id], flag: [1, key] })
      const f = own(peek(a.org).flags, a.flag)
      if (!f) fail('NOT_FOUND')
      return { ok: true, ...flagView(f) }
    },
    'settings.list_flags'(a) {
      check(a, { org: [1, id], prefix: [0, (v) => typeof v === 'string' && cps(v) <= 64] })
      const fl = peek(a.org).flags
      return { ok: true, items: Object.keys(fl).filter((k) => a.prefix === undefined || k.startsWith(a.prefix)).sort(cmpCP).map((k) => flagView(fl[k])) }
    },
    'settings.evaluate_flag'(a) {
      check(a, { org: [1, id], flag: [1, key], subject: [1, id], site: [0, id] })
      const f = own(peek(a.org).flags, a.flag)
      if (!f) fail('NOT_FOUND')
      const bucket = fnv1a32(`${f.salt}:${a.subject}`) % 10000
      let enabled, reason
      if (!f.enabled) { enabled = false; reason = 'disabled' }
      else if (f.deny.includes(a.subject)) { enabled = false; reason = 'deny_list' }
      else if (f.allow.includes(a.subject)) { enabled = true; reason = 'allow_list' }
      else if (f.sites.length && (a.site === undefined || !f.sites.includes(a.site))) { enabled = false; reason = 'site_excluded' }
      else { enabled = bucket < f.rollout_bp; reason = 'rollout' }
      return { ok: true, flag: a.flag, subject: a.subject, enabled, reason, bucket, version: f.version }
    },
  }
  const operations = {}
  for (const [k, f] of Object.entries(ops)) operations[k] = (args, req) => {
    try { return f(args, req) } catch (e) { if (e instanceof Fail) return { ok: false, error: e.code }; throw e }
  }
  return { operations, snapshot: () => state }
}
