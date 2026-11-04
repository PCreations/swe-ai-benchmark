// Module de fond `crm` — mise en œuvre de référence compacte (voir modules/crm.md).
// Contacts, sociétés, normalisation (courriel, téléphone E.164 simplifié), doublons, fusion,
// opportunités par étapes, activités, recherche paginée. node: seulement, déterministe.

const ID_RE = /^[A-Za-z0-9_-]{1,64}$/
const INSTANT_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})Z$/
const DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/
const STAGES = ['lead', 'qualified', 'proposal', 'negotiation', 'won', 'lost']
const OPEN_STAGES = STAGES.slice(0, 4)
const PROB = { lead: 10, qualified: 25, proposal: 50, negotiation: 75, won: 100, lost: 0 }
const KINDS = ['call', 'email', 'meeting', 'note']
const ALL_KINDS = [...KINDS, 'merge']
const LOST_REASONS = ['price', 'competitor', 'no_budget', 'no_decision', 'other']
const COUNTRIES = {
  BE: { code: '32', trunk: '0', min: 8, max: 9 },
  CH: { code: '41', trunk: '0', min: 9, max: 9 },
  DE: { code: '49', trunk: '0', min: 6, max: 13 },
  ES: { code: '34', trunk: '', min: 9, max: 9 },
  FR: { code: '33', trunk: '0', min: 9, max: 9 },
  GB: { code: '44', trunk: '0', min: 9, max: 10 },
  LU: { code: '352', trunk: '', min: 6, max: 11 },
  US: { code: '1', trunk: '1', min: 10, max: 10 },
}
const MERGE_FIELDS = ['first_name', 'last_name', 'email', 'phone', 'company_id']
const MAX_AMOUNT = 10_000_000_000
const STALE_SECONDS = 30 * 86400

// ---------- utilitaires ----------
const dict = (o) => Object.assign(Object.create(null), o || {})
const has = (o, k) => Object.prototype.hasOwnProperty.call(o, k)
const trimWs = (s) => s.replace(/^[ \t\n\r]+|[ \t\n\r]+$/g, '')
const normText = (s) => trimWs(s.normalize('NFC').replace(/[ \t\n\r]+/g, ' '))
const cpLen = (s) => [...s].length
const asciiLower = (s) => s.replace(/[A-Z]/g, (c) => c.toLowerCase())
const fold = (s) => asciiLower(s.normalize('NFD').replace(/[̀-ͯ]/g, '')).replace(/[^a-z0-9]+/g, ' ').trim()
const cmpStr = (a, b) => (a < b ? -1 : a > b ? 1 : 0)
const roundPct = (x, p) => Math.floor((x * p + 50) / 100)
function validCal(y, m, d) {
  if (m < 1 || m > 12 || d < 1) return false
  const leap = (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0
  const dim = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
  return d <= dim
}
const isInstant = (s) => {
  if (typeof s !== 'string') return false
  const m = INSTANT_RE.exec(s)
  return !!m && validCal(+m[1], +m[2], +m[3]) && +m[4] < 24 && +m[5] < 60 && +m[6] < 60
}
const isDate = (s) => {
  if (typeof s !== 'string') return false
  const m = DATE_RE.exec(s)
  return !!m && validCal(+m[1], +m[2], +m[3])
}
const epoch = (s) => Date.UTC(+s.slice(0, 4), +s.slice(5, 7) - 1, +s.slice(8, 10), +s.slice(11, 13), +s.slice(14, 16), +s.slice(17, 19)) / 1000

// ---------- validateurs de forme ----------
const V = {
  id: (v) => typeof v === 'string' && ID_RE.test(v),
  str: (v) => typeof v === 'string',
  text: (min, max) => (v) => typeof v === 'string' && cpLen(normText(v)) >= min && cpLen(normText(v)) <= max,
  int: (min, max) => (v) => Number.isInteger(v) && v >= min && v <= max,
  bool: (v) => typeof v === 'boolean',
  enumOf: (vals) => (v) => vals.includes(v),
  nullable: (f) => (v) => v === null || f(v),
  date: isDate,
  instant: isInstant,
  list: (f, min, max) => (v) => Array.isArray(v) && v.length >= min && v.length <= max && v.every(f),
}
// spec : { champ: [validateur, obligatoire] }
function shapeOk(args, spec) {
  if (args === null || typeof args !== 'object' || Array.isArray(args)) return false
  for (const k of Object.keys(args)) if (!has(spec, k)) return false
  for (const [k, [f, req]] of Object.entries(spec)) {
    if (!has(args, k)) { if (req) return false; continue }
    if (!f(args[k])) return false
  }
  return true
}
const err = (code) => ({ ok: false, error: code })
const IA = err('INVALID_ARGUMENT')

// ---------- normalisations ----------
function validDomain(d) {
  if (d.length < 1 || d.length > 253) return false
  const labels = d.split('.')
  if (labels.length < 2) return false
  if (!labels.every((l) => /^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/.test(l))) return false
  return /^[a-z]{2,63}$/.test(labels[labels.length - 1])
}
export function normEmail(input) {
  const s = trimWs(input.normalize('NFC'))
  const bad = (reason) => ({ valid: false, value: null, key: null, reason })
  if (s === '') return bad('empty')
  if (cpLen(s) > 254) return bad('length')
  const parts = s.split('@')
  if (parts.length !== 2) return bad('at_sign')
  let [local, domain] = parts
  if (!/^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}$/.test(local) || local.startsWith('.') || local.endsWith('.') || local.includes('..')) return bad('local_part')
  domain = asciiLower(domain)
  if (!validDomain(domain)) return bad('domain')
  local = asciiLower(local)
  let kl = local, kd = domain
  if (kd === 'gmail.com' || kd === 'googlemail.com') { kl = kl.replace(/\./g, ''); kd = 'gmail.com' }
  const plus = kl.indexOf('+')
  if (plus > 0) kl = kl.slice(0, plus)
  return { valid: true, value: `${local}@${domain}`, key: `${kl}@${kd}`, reason: null }
}
export function normDomain(input) {
  let d = asciiLower(trimWs(input.normalize('NFC')))
  if (d.startsWith('www.') && d.split('.').length >= 3) d = d.slice(4)
  return validDomain(d) ? d : null
}
const CODES = Object.entries(COUNTRIES).map(([cc, e]) => ({ cc, ...e }))
export function normPhone(input, country) {
  const s = trimWs(input.normalize('NFC'))
  const bad = (reason) => ({ valid: false, value: null, reason })
  if (s === '') return bad('empty')
  for (let i = 0; i < s.length; i++) {
    const c = s[i]
    if (/[0-9 .()-]/.test(c)) continue
    if (c === '+' && i === 0) continue
    return bad('characters')
  }
  const digits = s.replace(/[^0-9]/g, '')
  let intl = null
  if (s[0] === '+') intl = digits
  else if (digits.startsWith('00')) intl = digits.slice(2)
  if (intl !== null) {
    if (intl.length < 8 || intl.length > 15) return bad('length')
    if (intl[0] === '0') return bad('leading_zero')
    const known = CODES.find((e) => intl.startsWith(e.code))
    if (known) {
      const nsn = intl.slice(known.code.length)
      if (nsn.length < known.min || nsn.length > known.max) return bad('length')
      if (nsn[0] === '0') return bad('leading_zero')
    }
    return { valid: true, value: '+' + intl, reason: null }
  }
  const e = COUNTRIES[country]
  let nsn = digits
  if (e.trunk && nsn.startsWith(e.trunk)) nsn = nsn.slice(e.trunk.length)
  if (nsn.length < e.min || nsn.length > e.max) return bad('length')
  if (nsn[0] === '0') return bad('leading_zero')
  return { valid: true, value: '+' + e.code + nsn, reason: null }
}
function normTags(list) {
  const out = new Set()
  for (const t of list) {
    const n = asciiLower(trimWs(t))
    if (!/^[a-z0-9-]{1,32}$/.test(n)) return null
    out.add(n)
  }
  return [...out].sort(cmpStr)
}

// ---------- doublons ----------
function emailKey(c) { return c.email === null ? null : normEmail(c.email).key }
function dupScore(a, b) {
  const reasons = []
  let score = 0
  const ka = emailKey(a), kb = emailKey(b)
  if (ka !== null && ka === kb) { score += 50; reasons.push('email') }
  if (a.phone !== null && a.phone === b.phone) { score += 40; reasons.push('phone') }
  const af = fold(a.first_name), al = fold(a.last_name), bf = fold(b.first_name), bl = fold(b.last_name)
  if (af && al && bf && bl) {
    if (af === bf && al === bl) { score += 30; reasons.push('name') }
    else if (af === bl && al === bf) { score += 20; reasons.push('name_swapped') }
    else if (al === bl && af[0] === bf[0]) { score += 15; reasons.push('last_name_initial') }
    else if (al === bl) { score += 10; reasons.push('last_name') }
  }
  if (a.company_id !== null && a.company_id === b.company_id) { score += 10; reasons.push('company') }
  score = Math.min(100, score)
  return { score, level: score >= 80 ? 'high' : score >= 50 ? 'medium' : 'low', reasons }
}

// ---------- vues ----------
const companyView = (c) => ({ company_id: c.company_id, name: c.name, domain: c.domain, created_at: c.created_at, updated_at: c.updated_at })
const contactView = (c) => ({
  contact_id: c.contact_id, first_name: c.first_name, last_name: c.last_name, email: c.email, phone: c.phone,
  country: c.country, company_id: c.company_id, tags: [...c.tags], status: c.status, merged_into: c.merged_into,
  created_at: c.created_at, updated_at: c.updated_at, last_activity_at: c.last_activity_at,
})
const dealView = (d) => ({
  deal_id: d.deal_id, contact_id: d.contact_id, company_id: d.company_id, title: d.title, amount_cents: d.amount_cents,
  stage: d.stage, probability_pct: PROB[d.stage], weighted_cents: roundPct(d.amount_cents, PROB[d.stage]),
  expected_close: d.expected_close, lost_reason: d.lost_reason, created_at: d.created_at, updated_at: d.updated_at,
  closed_at: d.closed_at, history: d.history.map((h) => ({ ...h })),
})
const actView = (a) => ({ activity_id: a.activity_id, contact_id: a.contact_id, deal_id: a.deal_id, kind: a.kind, subject: a.subject, occurred_at: a.occurred_at, logged_at: a.logged_at })

// ---------- pagination par curseur « dernier élément » ----------
function page(sorted, cmp, cursorItem, limit, idOf) {
  let start = 0
  if (cursorItem) { start = sorted.findIndex((x) => cmp(x, cursorItem) > 0); if (start < 0) start = sorted.length }
  const items = sorted.slice(start, start + limit)
  const next = start + limit < sorted.length ? idOf(items[items.length - 1]) : null
  return { items, next_cursor: next, total: sorted.length }
}

export function createModule(ctx) {
  const st = ctx.state ? ctx.state : { orgs: {} }
  st.orgs = dict(st.orgs)
  for (const o of Object.values(st.orgs)) for (const k of ['companies', 'contacts', 'deals', 'activities']) o[k] = dict(o[k])
  const orgOf = (org) => {
    if (!st.orgs[org]) st.orgs[org] = { companies: dict(), contacts: dict(), deals: dict(), activities: dict(), next_activity: 1 }
    return st.orgs[org]
  }
  const peek = (org) => st.orgs[org] || { companies: dict(), contacts: dict(), deals: dict(), activities: dict(), next_activity: 1 }
  const domainOwner = (o, domain, except) => Object.values(o.companies).find((c) => c.domain === domain && c.company_id !== except)
  const newActivity = (o, fields) => {
    const seq = o.next_activity++
    const a = { activity_id: 'ACT-' + String(seq).padStart(6, '0'), seq, ...fields }
    o.activities[a.activity_id] = a
    return a
  }

  const ops = {
    'crm.create_company'(args, req) {
      if (!shapeOk(args, { org: [V.id, true], company_id: [V.id, true], name: [V.text(1, 120), true], domain: [V.nullable(V.str), false] })) return IA
      let domain = null
      if (typeof args.domain === 'string') { domain = normDomain(args.domain); if (domain === null) return IA }
      const o = peek(args.org)
      if (o.companies[args.company_id]) return err('ALREADY_EXISTS')
      if (domain !== null && domainOwner(o, domain, null)) return err('CONFLICT')
      const c = { company_id: args.company_id, name: normText(args.name), domain, created_at: req.at, updated_at: req.at }
      orgOf(args.org).companies[c.company_id] = c
      ctx.touch()
      return { ok: true, company: companyView(c) }
    },

    'crm.update_company'(args, req) {
      if (!shapeOk(args, { org: [V.id, true], company_id: [V.id, true], name: [V.text(1, 120), false], domain: [V.nullable(V.str), false] })) return IA
      if (!has(args, 'name') && !has(args, 'domain')) return IA
      let domain
      if (has(args, 'domain')) {
        domain = args.domain === null ? null : normDomain(args.domain)
        if (args.domain !== null && domain === null) return IA
      }
      const o = peek(args.org)
      const c = o.companies[args.company_id]
      if (!c) return err('NOT_FOUND')
      if (domain !== undefined && domain !== null && domainOwner(o, domain, c.company_id)) return err('CONFLICT')
      if (has(args, 'name')) c.name = normText(args.name)
      if (domain !== undefined) c.domain = domain
      c.updated_at = req.at
      ctx.touch()
      return { ok: true, company: companyView(c) }
    },

    'crm.create_contact'(args, req) {
      if (!shapeOk(args, {
        org: [V.id, true], contact_id: [V.id, true], first_name: [V.text(1, 80), true], last_name: [V.text(1, 80), true],
        email: [V.nullable(V.str), false], phone: [V.nullable(V.str), false], country: [V.enumOf(Object.keys(COUNTRIES)), false],
        company_id: [V.nullable(V.id), false], tags: [V.list(V.str, 0, 10), false],
      })) return IA
      const country = args.country ?? 'FR'
      let email = null, phone = null
      if (typeof args.email === 'string') { const r = normEmail(args.email); if (!r.valid) return IA; email = r.value }
      if (typeof args.phone === 'string') { const r = normPhone(args.phone, country); if (!r.valid) return IA; phone = r.value }
      const tags = normTags(args.tags ?? [])
      if (tags === null) return IA
      if (email === null && phone === null) return IA
      const o = peek(args.org)
      if (o.contacts[args.contact_id]) return err('ALREADY_EXISTS')
      let companyId = args.company_id ?? null
      if (companyId !== null && !o.companies[companyId]) return err('NOT_FOUND')
      if (companyId === null && email !== null) {
        const owner = domainOwner(o, email.slice(email.indexOf('@') + 1), null)
        if (owner) companyId = owner.company_id
      }
      const c = {
        contact_id: args.contact_id, first_name: normText(args.first_name), last_name: normText(args.last_name), email, phone, country,
        company_id: companyId, tags, status: 'active', merged_into: null, created_at: req.at, updated_at: req.at, last_activity_at: null,
      }
      orgOf(args.org).contacts[c.contact_id] = c
      ctx.touch()
      return { ok: true, contact: contactView(c) }
    },

    'crm.update_contact'(args, req) {
      if (!shapeOk(args, {
        org: [V.id, true], contact_id: [V.id, true], first_name: [V.text(1, 80), false], last_name: [V.text(1, 80), false],
        email: [V.nullable(V.str), false], phone: [V.nullable(V.str), false], country: [V.enumOf(Object.keys(COUNTRIES)), false],
        company_id: [V.nullable(V.id), false], tags: [V.list(V.str, 0, 10), false],
      })) return IA
      if (Object.keys(args).length < 3) return IA
      let email
      if (has(args, 'email')) {
        if (args.email === null) email = null
        else { const r = normEmail(args.email); if (!r.valid) return IA; email = r.value }
      }
      let tags
      if (has(args, 'tags')) { tags = normTags(args.tags); if (tags === null) return IA }
      const o = peek(args.org)
      const c = o.contacts[args.contact_id]
      if (!c) return err('NOT_FOUND')
      if (c.status === 'merged') return err('FAILED_PRECONDITION')
      const country = args.country ?? c.country
      let phone
      if (has(args, 'phone')) {
        if (args.phone === null) phone = null
        else { const r = normPhone(args.phone, country); if (!r.valid) return IA; phone = r.value }
      }
      if (has(args, 'company_id') && args.company_id !== null && !o.companies[args.company_id]) return err('NOT_FOUND')
      const newEmail = email !== undefined ? email : c.email
      const newPhone = phone !== undefined ? phone : c.phone
      if (newEmail === null && newPhone === null) return err('FAILED_PRECONDITION')
      if (has(args, 'first_name')) c.first_name = normText(args.first_name)
      if (has(args, 'last_name')) c.last_name = normText(args.last_name)
      c.email = newEmail
      c.phone = newPhone
      c.country = country
      if (has(args, 'company_id')) c.company_id = args.company_id
      if (tags !== undefined) c.tags = tags
      c.updated_at = req.at
      ctx.touch()
      return { ok: true, contact: contactView(c) }
    },

    'crm.get_contact'(args) {
      if (!shapeOk(args, { org: [V.id, true], contact_id: [V.id, true] })) return IA
      const o = peek(args.org)
      const c = o.contacts[args.contact_id]
      if (!c) return err('NOT_FOUND')
      const dealIds = Object.values(o.deals).filter((d) => d.contact_id === c.contact_id).map((d) => d.deal_id).sort(cmpStr)
      const activityCount = Object.values(o.activities).filter((a) => a.contact_id === c.contact_id).length
      return { ok: true, contact: contactView(c), deal_ids: dealIds, activity_count: activityCount }
    },

    'crm.normalize'(args) {
      if (!shapeOk(args, { org: [V.id, true], email: [V.str, false], phone: [V.str, false], country: [V.enumOf(Object.keys(COUNTRIES)), false] })) return IA
      if (!has(args, 'email') && !has(args, 'phone')) return IA
      const res = { ok: true }
      if (has(args, 'email')) res.email = normEmail(args.email)
      if (has(args, 'phone')) res.phone = normPhone(args.phone, args.country ?? 'FR')
      return res
    },

    'crm.find_duplicates'(args) {
      if (!shapeOk(args, { org: [V.id, true], contact_id: [V.id, true], min_score: [V.int(1, 100), false], limit: [V.int(1, 50), false] })) return IA
      const o = peek(args.org)
      const c = o.contacts[args.contact_id]
      if (!c) return err('NOT_FOUND')
      if (c.status === 'merged') return err('FAILED_PRECONDITION')
      const min = args.min_score ?? 50
      const cands = []
      for (const x of Object.values(o.contacts)) {
        if (x.contact_id === c.contact_id || x.status !== 'active') continue
        const s = dupScore(c, x)
        if (s.score >= min) cands.push({ contact_id: x.contact_id, ...s })
      }
      cands.sort((a, b) => b.score - a.score || cmpStr(a.contact_id, b.contact_id))
      return { ok: true, contact_id: c.contact_id, candidates: cands.slice(0, args.limit ?? 10) }
    },

    'crm.scan_duplicates'(args) {
      if (!shapeOk(args, { org: [V.id, true], min_score: [V.int(1, 100), false], limit: [V.int(1, 100), false], cursor: [V.str, false] })) return IA
      const o = peek(args.org)
      let cur = null
      if (has(args, 'cursor')) {
        const m = /^([A-Za-z0-9_-]{1,64}):([A-Za-z0-9_-]{1,64})$/.exec(args.cursor)
        if (!m || !(m[1] < m[2]) || !o.contacts[m[1]] || !o.contacts[m[2]]) return IA
        cur = { a: m[1], b: m[2], score: dupScore(o.contacts[m[1]], o.contacts[m[2]]).score }
      }
      const min = args.min_score ?? 50
      const active = Object.values(o.contacts).filter((x) => x.status === 'active').sort((p, q) => cmpStr(p.contact_id, q.contact_id))
      const pairs = []
      for (let i = 0; i < active.length; i++) for (let j = i + 1; j < active.length; j++) {
        const s = dupScore(active[i], active[j])
        if (s.score >= min) pairs.push({ a: active[i].contact_id, b: active[j].contact_id, ...s })
      }
      const cmp = (p, q) => q.score - p.score || cmpStr(p.a, q.a) || cmpStr(p.b, q.b)
      pairs.sort(cmp)
      const pg = page(pairs, cmp, cur, args.limit ?? 20, (p) => `${p.a}:${p.b}`)
      return { ok: true, pairs: pg.items.map((p) => ({ contact_ids: [p.a, p.b], score: p.score, level: p.level, reasons: p.reasons })), next_cursor: pg.next_cursor, total: pg.total }
    },

    'crm.merge_contacts'(args, req) {
      if (!shapeOk(args, { org: [V.id, true], primary_id: [V.id, true], secondary_id: [V.id, true], prefer: [V.list(V.enumOf(MERGE_FIELDS), 0, 5), false] })) return IA
      if (args.primary_id === args.secondary_id) return IA
      const o = peek(args.org)
      const p = o.contacts[args.primary_id]
      if (!p) return err('NOT_FOUND')
      const s = o.contacts[args.secondary_id]
      if (!s) return err('NOT_FOUND')
      if (p.status === 'merged' || s.status === 'merged') return err('FAILED_PRECONDITION')
      const prefer = new Set(args.prefer ?? [])
      const pick = (f) => (prefer.has(f) ? (s[f] ?? p[f]) : (p[f] ?? s[f]))
      const phoneFrom = prefer.has('phone') ? (s.phone !== null ? s : p) : (p.phone !== null ? p : s)
      const newPhone = pick('phone')
      p.first_name = pick('first_name')
      p.last_name = pick('last_name')
      p.email = pick('email')
      p.phone = newPhone
      p.country = newPhone !== null ? phoneFrom.country : p.country
      p.company_id = pick('company_id')
      p.tags = [...new Set([...p.tags, ...s.tags])].sort(cmpStr)
      if (s.created_at < p.created_at) p.created_at = s.created_at
      let movedDeals = 0, movedActs = 0
      for (const d of Object.values(o.deals)) if (d.contact_id === s.contact_id) { d.contact_id = p.contact_id; movedDeals++ }
      for (const a of Object.values(o.activities)) if (a.contact_id === s.contact_id) { a.contact_id = p.contact_id; movedActs++ }
      s.status = 'merged'
      s.merged_into = p.contact_id
      s.updated_at = req.at
      newActivity(o, { contact_id: p.contact_id, deal_id: null, kind: 'merge', subject: `merged ${s.contact_id}`, occurred_at: req.at, logged_at: req.at })
      p.last_activity_at = req.at
      p.updated_at = req.at
      ctx.touch()
      return { ok: true, contact: contactView(p), moved_deals: movedDeals, moved_activities: movedActs }
    },

    'crm.create_deal'(args, req) {
      if (!shapeOk(args, {
        org: [V.id, true], deal_id: [V.id, true], contact_id: [V.id, true], title: [V.text(1, 120), true],
        amount_cents: [V.int(0, MAX_AMOUNT), true], stage: [V.enumOf(OPEN_STAGES), false], expected_close: [V.nullable(V.date), false],
      })) return IA
      const o = peek(args.org)
      if (o.deals[args.deal_id]) return err('ALREADY_EXISTS')
      const c = o.contacts[args.contact_id]
      if (!c) return err('NOT_FOUND')
      if (c.status === 'merged') return err('FAILED_PRECONDITION')
      const ec = args.expected_close ?? null
      if (ec !== null && ec < req.at.slice(0, 10)) return err('OUT_OF_RANGE')
      const stage = args.stage ?? 'lead'
      const d = {
        deal_id: args.deal_id, contact_id: c.contact_id, company_id: c.company_id, title: normText(args.title), amount_cents: args.amount_cents,
        stage, expected_close: ec, lost_reason: null, created_at: req.at, updated_at: req.at, closed_at: null,
        history: [{ stage, at: req.at, amount_cents: args.amount_cents }],
      }
      orgOf(args.org).deals[d.deal_id] = d
      ctx.touch()
      return { ok: true, deal: dealView(d) }
    },

    'crm.move_deal'(args, req) {
      if (!shapeOk(args, { org: [V.id, true], deal_id: [V.id, true], stage: [V.enumOf(STAGES), true], amount_cents: [V.int(0, MAX_AMOUNT), false], reason: [V.enumOf(LOST_REASONS), false] })) return IA
      if ((args.stage === 'lost') !== has(args, 'reason')) return IA
      const o = peek(args.org)
      const d = o.deals[args.deal_id]
      if (!d) return err('NOT_FOUND')
      if (d.stage === 'won') return err('FAILED_PRECONDITION')
      if (d.stage === args.stage) return err('CONFLICT')
      const from = STAGES.indexOf(d.stage), to = STAGES.indexOf(args.stage)
      if (d.stage === 'lost' && args.stage === 'won') return err('FAILED_PRECONDITION')
      if (from < 4 && to < 4 && to < from - 1) return err('FAILED_PRECONDITION')
      const amount = args.amount_cents ?? d.amount_cents
      if (args.stage === 'won' && amount === 0) return err('FAILED_PRECONDITION')
      const transition = args.stage === 'won' ? 'won' : args.stage === 'lost' ? 'lost' : d.stage === 'lost' ? 'reopened' : to > from ? 'forward' : 'backward'
      d.amount_cents = amount
      d.stage = args.stage
      d.lost_reason = args.stage === 'lost' ? args.reason : null
      d.closed_at = args.stage === 'won' || args.stage === 'lost' ? req.at : null
      d.updated_at = req.at
      d.history.push({ stage: d.stage, at: req.at, amount_cents: amount })
      ctx.touch()
      return { ok: true, deal: dealView(d), transition }
    },

    'crm.get_deal'(args) {
      if (!shapeOk(args, { org: [V.id, true], deal_id: [V.id, true] })) return IA
      const d = peek(args.org).deals[args.deal_id]
      if (!d) return err('NOT_FOUND')
      return { ok: true, deal: dealView(d) }
    },

    'crm.pipeline_summary'(args, req) {
      if (!shapeOk(args, { org: [V.id, true], company_id: [V.id, false], contact_id: [V.id, false] })) return IA
      const o = peek(args.org)
      if (has(args, 'company_id') && !o.companies[args.company_id]) return err('NOT_FOUND')
      if (has(args, 'contact_id') && !o.contacts[args.contact_id]) return err('NOT_FOUND')
      const deals = Object.values(o.deals).filter((d) => (!has(args, 'company_id') || d.company_id === args.company_id) && (!has(args, 'contact_id') || d.contact_id === args.contact_id))
      const today = req.at.slice(0, 10), now = epoch(req.at)
      const stages = STAGES.map((stage) => {
        const ds = deals.filter((d) => d.stage === stage)
        const amount = ds.reduce((t, d) => t + d.amount_cents, 0)
        return { stage, count: ds.length, amount_cents: amount, probability_pct: PROB[stage], weighted_cents: roundPct(amount, PROB[stage]) }
      })
      const open = stages.slice(0, 4), won = stages[4], lost = stages[5]
      const openDeals = deals.filter((d) => OPEN_STAGES.includes(d.stage))
      return {
        ok: true, stages,
        open_count: open.reduce((t, s) => t + s.count, 0),
        open_amount_cents: open.reduce((t, s) => t + s.amount_cents, 0),
        forecast_cents: open.reduce((t, s) => t + s.weighted_cents, 0),
        won_count: won.count, won_amount_cents: won.amount_cents,
        lost_count: lost.count, lost_amount_cents: lost.amount_cents,
        win_rate_bp: won.count + lost.count === 0 ? null : Math.floor((won.count * 10000) / (won.count + lost.count)),
        stale_count: openDeals.filter((d) => now - epoch(d.updated_at) >= STALE_SECONDS).length,
        overdue_count: openDeals.filter((d) => d.expected_close !== null && d.expected_close < today).length,
      }
    },

    'crm.log_activity'(args, req) {
      if (!shapeOk(args, { org: [V.id, true], contact_id: [V.id, true], kind: [V.enumOf(KINDS), true], subject: [V.text(1, 200), true], deal_id: [V.id, false], occurred_at: [V.instant, false] })) return IA
      const o = peek(args.org)
      const c = o.contacts[args.contact_id]
      if (!c) return err('NOT_FOUND')
      if (c.status === 'merged') return err('FAILED_PRECONDITION')
      if (has(args, 'deal_id')) {
        const d = o.deals[args.deal_id]
        if (!d) return err('NOT_FOUND')
        if (d.contact_id !== c.contact_id) return err('CONFLICT')
      }
      const occurred = args.occurred_at ?? req.at
      if (occurred > req.at) return err('OUT_OF_RANGE')
      const a = newActivity(orgOf(args.org), { contact_id: c.contact_id, deal_id: args.deal_id ?? null, kind: args.kind, subject: normText(args.subject), occurred_at: occurred, logged_at: req.at })
      if (c.last_activity_at === null || occurred > c.last_activity_at) c.last_activity_at = occurred
      ctx.touch()
      return { ok: true, activity: actView(a) }
    },

    'crm.list_activities'(args) {
      if (!shapeOk(args, { org: [V.id, true], contact_id: [V.id, true], kind: [V.enumOf(ALL_KINDS), false], deal_id: [V.id, false], limit: [V.int(1, 100), false], cursor: [V.id, false] })) return IA
      const o = peek(args.org)
      if (!o.contacts[args.contact_id]) return err('NOT_FOUND')
      let cur = null
      if (has(args, 'cursor')) { cur = o.activities[args.cursor]; if (!cur) return IA }
      const cmp = (p, q) => cmpStr(q.occurred_at, p.occurred_at) || q.seq - p.seq
      const list = Object.values(o.activities)
        .filter((a) => a.contact_id === args.contact_id && (!has(args, 'kind') || a.kind === args.kind) && (!has(args, 'deal_id') || a.deal_id === args.deal_id))
        .sort(cmp)
      const pg = page(list, cmp, cur, args.limit ?? 20, (a) => a.activity_id)
      return { ok: true, items: pg.items.map(actView), next_cursor: pg.next_cursor, total: pg.total }
    },

    'crm.search_contacts'(args) {
      if (!shapeOk(args, {
        org: [V.id, true], query: [V.text(1, 100), false], company_id: [V.id, false], tag: [V.str, false], status: [V.enumOf(['active', 'merged', 'any']), false],
        has_email: [V.bool, false], has_phone: [V.bool, false], sort: [V.enumOf(['name', 'created', 'last_activity']), false], limit: [V.int(1, 100), false], cursor: [V.id, false],
      })) return IA
      let tag
      if (has(args, 'tag')) { const t = normTags([args.tag]); if (t === null) return IA; tag = t[0] }
      let match = () => true
      if (has(args, 'query')) {
        const q = normText(args.query)
        if (q.includes('@')) { const needle = asciiLower(q); match = (c) => c.email !== null && c.email.includes(needle) }
        else if (/^[0-9 +.()-]+$/.test(q) && q.replace(/[^0-9]/g, '').length >= 4) { const needle = q.replace(/[^0-9]/g, ''); match = (c) => c.phone !== null && c.phone.slice(1).includes(needle) }
        else {
          const toks = fold(q).split(' ').filter(Boolean)
          if (toks.length === 0) return IA
          match = (c) => { const ct = [...fold(c.first_name).split(' '), ...fold(c.last_name).split(' ')].filter(Boolean); return toks.every((t) => ct.some((x) => x.startsWith(t))) }
        }
      }
      const o = peek(args.org)
      let cur = null
      if (has(args, 'cursor')) { cur = o.contacts[args.cursor]; if (!cur) return IA }
      const status = args.status ?? 'active'
      const sort = args.sort ?? 'name'
      const cmp = sort === 'name'
        ? (p, q) => cmpStr(fold(p.last_name), fold(q.last_name)) || cmpStr(fold(p.first_name), fold(q.first_name)) || cmpStr(p.contact_id, q.contact_id)
        : sort === 'created'
          ? (p, q) => cmpStr(q.created_at, p.created_at) || cmpStr(p.contact_id, q.contact_id)
          : (p, q) => (p.last_activity_at === null) - (q.last_activity_at === null) || cmpStr(q.last_activity_at ?? '', p.last_activity_at ?? '') || cmpStr(p.contact_id, q.contact_id)
      const list = Object.values(o.contacts).filter((c) =>
        (status === 'any' || c.status === status) &&
        (!has(args, 'company_id') || c.company_id === args.company_id) &&
        (tag === undefined || c.tags.includes(tag)) &&
        (!has(args, 'has_email') || (c.email !== null) === args.has_email) &&
        (!has(args, 'has_phone') || (c.phone !== null) === args.has_phone) &&
        match(c)).sort(cmp)
      const pg = page(list, cmp, cur, args.limit ?? 20, (c) => c.contact_id)
      return { ok: true, items: pg.items.map(contactView), next_cursor: pg.next_cursor, total: pg.total }
    },
  }

  return { operations: ops, snapshot: () => st }
}
