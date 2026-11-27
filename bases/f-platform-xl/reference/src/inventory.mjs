// Module de fond `inventory` — référence compacte (voir modules/inventory.md).
const BAD = 'INVALID_ARGUMENT'
class Fail extends Error { constructor(code) { super(code); this.code = code } }
const fail = (code) => { throw new Fail(code) }

const ID_RE = /^[A-Za-z0-9_-]{1,32}$/
const LOC_RE = /^[A-Za-z0-9_-]{1,16}$/
const SERIAL_RE = /^[A-Za-z0-9._\/-]{1,40}$/
const INSTANT_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/
const MV_RE = /^MV-(\d{6,})$/
const METHODS = ['linear', 'declining', 'none']
const STATUSES = ['active', 'in_maintenance', 'retired']
const KINDS = ['receipt', 'issue', 'transfer', 'adjustment']
const ALL_KINDS = ['initial', 'receipt', 'issue', 'transfer', 'adjustment', 'disposal']
const MAX_MONEY = 10_000_000_000
const MAX_QTY = 1_000_000

// ---- validation des arguments ----
function shape(a, allowed, required) {
  if (a === null || typeof a !== 'object' || Array.isArray(a)) fail(BAD)
  for (const k of Object.keys(a)) if (!allowed.includes(k)) fail(BAD)
  for (const k of required) if (a[k] === undefined) fail(BAD)
}
const vId = (v) => (typeof v === 'string' && ID_RE.test(v) ? v : fail(BAD))
const vLoc = (v) => (typeof v === 'string' && LOC_RE.test(v) ? v.replace(/[a-z]/g, (c) => c.toUpperCase()) : fail(BAD))
const vInt = (v, min, max) => (Number.isInteger(v) && v >= min && v <= max ? v : fail(BAD))
const vEnum = (v, vals) => (typeof v === 'string' && vals.includes(v) ? v : fail(BAD))
const vSerial = (v) => (typeof v === 'string' && SERIAL_RE.test(v) ? v : fail(BAD))
const vInstant = (v) => (typeof v === 'string' && INSTANT_RE.test(v) && isDate(v.slice(0, 10)) ? v : fail(BAD))
function vText(v, max) {
  if (typeof v !== 'string') fail(BAD)
  let s = v.normalize('NFC').replace(/[\t\n\r]/g, ' ')
  if (/[\u0000-\u001f\u007f]/.test(s)) fail(BAD)
  s = s.replace(/ {2,}/g, ' ').replace(/^ | $/g, '')
  const n = [...s].length
  return n >= 1 && n <= max ? s : fail(BAD)
}
const nameKey = (s) => s.replace(/[A-Z]/g, (c) => c.toLowerCase())
const serialKey = (s) => s.replace(/[a-z]/g, (c) => c.toUpperCase())
const declOk = (life) => life % 12 === 0 && life >= 36

// ---- dates (calendrier grégorien, aucune horloge, aucun fuseau) ----
const dim = (y, m) => [31, (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0 ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
function isDate(s) {
  const r = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s)
  if (!r) return false
  const y = +r[1], m = +r[2], d = +r[3]
  return y >= 2000 && y <= 2099 && m >= 1 && m <= 12 && d >= 1 && d <= dim(y, m)
}
const vDate = (v) => (typeof v === 'string' && isDate(v) ? v : fail(BAD))
const pad = (n, w) => String(n).padStart(w, '0')
const fmt = (y, m, d) => `${pad(y, 4)}-${pad(m, 2)}-${pad(d, 2)}`
const parts = (s) => [+s.slice(0, 4), +s.slice(5, 7), +s.slice(8, 10)]
const dayNum = (s) => { const [y, m, d] = parts(s); return Date.UTC(y, m - 1, d) / 86400000 }
function addDays(s, n) { const t = new Date((dayNum(s) + n) * 86400000); return fmt(t.getUTCFullYear(), t.getUTCMonth() + 1, t.getUTCDate()) }
function addMonths(s, n) {
  const [y, m, d] = parts(s)
  const t = y * 12 + (m - 1) + n, ny = Math.floor(t / 12), nm = (t % 12) + 1
  return fmt(ny, nm, Math.min(d, dim(ny, nm)))
}
function monthsBetween(d0, d) {
  if (d <= d0) return 0
  const [y0, m0] = parts(d0), [y1, m1] = parts(d)
  let m = (y1 - y0) * 12 + (m1 - m0)
  if (addMonths(d0, m) > d) m -= 1
  return m
}

// ---- amortissement ----
const coefFor = (n) => (n <= 4 ? 125 : n <= 6 ? 175 : 225)
const rateBp = (n) => Math.floor((coefFor(n) * 100) / n)
function annuities(it) {
  const n = it.useful_life_months / 12, rate = rateBp(n)
  let r = it.cost_cents - it.salvage_cents
  const out = []
  for (let k = 1; k <= n; k++) {
    const a = k === n ? r : Math.min(r, Math.max(Math.floor((r * rate) / 10000), Math.floor(r / (n - k + 1))))
    out.push(a); r -= a
  }
  return out
}
function accumulated(it, m) {
  const base = it.cost_cents - it.salvage_cents, life = it.useful_life_months
  if (it.method === 'none' || base === 0 || m <= 0) return 0
  if (m >= life) return base
  if (it.method === 'linear') return Math.floor((base * m) / life)
  const ann = annuities(it), k = Math.floor(m / 12)
  let s = 0
  for (let i = 0; i < k; i++) s += ann[i]
  return s + Math.floor((ann[k] * (m % 12)) / 12)
}
function valueAt(it, asOf) {
  const gone = it.status === 'retired' && asOf >= it.disposal.date
  const m = monthsBetween(it.in_service_date, gone ? it.disposal.date : asOf)
  const acc = accumulated(it, m)
  return { as_of: asOf, months_elapsed: m, accumulated_cents: acc, book_value_cents: gone ? 0 : it.cost_cents - acc }
}

export function createModule(ctx) {
  const state = ctx.state ?? { orgs: {} }
  const orgOf = (org, create) => {
    if (!state.orgs[org] && create) state.orgs[org] = { categories: {}, items: {}, plans: {}, movements: [], seq: 0 }
    return state.orgs[org] ?? { categories: {}, items: {}, plans: {}, movements: [], seq: 0 }
  }
  const today = (req) => req.at.slice(0, 10)
  const cmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0)

  // ---- vues ----
  const catView = (o, c) => ({
    category_id: c.category_id, name: c.name, parent_id: c.parent_id, depth: c.depth, method: c.method,
    useful_life_months: c.useful_life_months,
    item_count: Object.values(o.items).filter((i) => i.category_id === c.category_id).length,
  })
  const stockOf = (it) => Object.keys(it.stock).filter((l) => it.stock[l] > 0).sort(cmp).map((l) => ({ location: l, quantity: it.stock[l] }))
  const qtyOf = (it) => Object.values(it.stock).reduce((s, q) => s + q, 0)
  const itemView = (it) => ({
    item_id: it.item_id, name: it.name, category_id: it.category_id, serial: it.serial, status: it.status,
    cost_cents: it.cost_cents, salvage_cents: it.salvage_cents, in_service_date: it.in_service_date,
    method: it.method, useful_life_months: it.useful_life_months, quantity: qtyOf(it), stock: stockOf(it),
    maintenance_cost_cents: it.maintenance_cost_cents, created_at: it.created_at,
  })
  const planView = (p) => ({
    plan_id: p.plan_id, item_id: p.item_id, label: p.label, interval_days: p.interval_days, next_due: p.next_due,
    last_done: p.last_done, done_count: p.done_count, total_cost_cents: p.total_cost_cents, active: p.active,
  })
  const descendants = (o, id) => {
    const out = new Set([id])
    for (let grew = true; grew;) {
      grew = false
      for (const c of Object.values(o.categories)) if (c.parent_id !== null && out.has(c.parent_id) && !out.has(c.category_id)) { out.add(c.category_id); grew = true }
    }
    return out
  }
  const addMovement = (o, at, it, kind, location, toLocation, quantity, delta, note) => {
    o.seq += 1
    const mv = { movement_id: `MV-${pad(o.seq, 6)}`, item_id: it.item_id, kind, location, to_location: toLocation, quantity, delta, at, note }
    o.movements.push(mv)
    return mv
  }
  const mvNum = (id) => Number(MV_RE.exec(id)[1])
  function page(list, limit, keyOf, cursorOk) {
    const rest = list.filter(cursorOk)
    const out = rest.slice(0, limit)
    return { out, next: rest.length > limit ? keyOf(out[out.length - 1]) : null }
  }

  // ---- lectures partagées (aussi exposées dans api) ----
  function listCategories(org) {
    const o = orgOf(org, false), out = []
    const walk = (parent) => {
      Object.values(o.categories).filter((c) => c.parent_id === parent)
        .sort((a, b) => cmp(a.name_key, b.name_key) || cmp(a.category_id, b.category_id))
        .forEach((c) => { out.push(catView(o, c)); walk(c.category_id) })
    }
    walk(null)
    return out
  }
  function valuation(org, asOf, categoryId) {
    const o = orgOf(org, false)
    const keep = categoryId === undefined ? null : descendants(o, categoryId)
    return Object.values(o.items)
      .filter((it) => it.in_service_date <= asOf && !(it.status === 'retired' && it.disposal.date <= asOf) && (!keep || keep.has(it.category_id)))
      .sort((a, b) => cmp(a.item_id, b.item_id))
      .map((it) => {
        const v = valueAt(it, asOf)
        return { item_id: it.item_id, name: it.name, category_id: it.category_id, in_service_date: it.in_service_date, method: it.method,
          cost_cents: it.cost_cents, accumulated_cents: v.accumulated_cents, book_value_cents: v.book_value_cents }
      })
  }
  function movements(org, f = {}) {
    const o = orgOf(org, false)
    return o.movements.filter((m) => (f.item_id === undefined || m.item_id === f.item_id) && (f.kind === undefined || m.kind === f.kind)
      && (f.location === undefined || m.location === f.location || m.to_location === f.location)
      && (f.from === undefined || m.at >= f.from) && (f.to === undefined || m.at < f.to)).map((m) => ({ ...m }))
  }

  const ops = {
    'inventory.create_category'(a) {
      shape(a, ['org', 'category_id', 'name', 'parent_id', 'method', 'useful_life_months'], ['org', 'category_id', 'name'])
      const org = vId(a.org), id = vId(a.category_id), name = vText(a.name, 80)
      const parent = a.parent_id === undefined ? null : vId(a.parent_id)
      const method = a.method === undefined ? 'linear' : vEnum(a.method, METHODS)
      const life = a.useful_life_months === undefined ? 60 : vInt(a.useful_life_months, 1, 600)
      if (method === 'declining' && !declOk(life)) fail(BAD)
      const o = orgOf(org, false)
      if (o.categories[id]) fail('ALREADY_EXISTS')
      let depth = 1
      if (parent !== null) {
        const p = o.categories[parent] ?? fail('NOT_FOUND')
        if (p.depth >= 3) fail('FAILED_PRECONDITION')
        depth = p.depth + 1
      }
      const key = nameKey(name)
      if (Object.values(o.categories).some((c) => c.parent_id === parent && c.name_key === key)) fail('CONFLICT')
      const oo = orgOf(org, true)
      const c = { category_id: id, name, name_key: key, parent_id: parent, depth, method, useful_life_months: life }
      oo.categories[id] = c
      ctx.touch()
      return { ok: true, category: catView(oo, c) }
    },

    'inventory.list_categories'(a) {
      shape(a, ['org'], ['org'])
      return { ok: true, categories: listCategories(vId(a.org)) }
    },

    'inventory.create_item'(a, req) {
      shape(a, ['org', 'item_id', 'name', 'category_id', 'cost_cents', 'salvage_cents', 'in_service_date', 'method', 'useful_life_months', 'quantity', 'location', 'serial'],
        ['org', 'item_id', 'name', 'category_id', 'cost_cents', 'in_service_date', 'location'])
      const org = vId(a.org), id = vId(a.item_id), name = vText(a.name, 120), catId = vId(a.category_id)
      const cost = vInt(a.cost_cents, 0, MAX_MONEY)
      const salvage = a.salvage_cents === undefined ? 0 : vInt(a.salvage_cents, 0, MAX_MONEY)
      if (salvage > cost) fail(BAD)
      const isd = vDate(a.in_service_date)
      const m = a.method === undefined ? undefined : vEnum(a.method, METHODS)
      const l = a.useful_life_months === undefined ? undefined : vInt(a.useful_life_months, 1, 600)
      if (m === 'declining' && l !== undefined && !declOk(l)) fail(BAD)
      const qty = a.quantity === undefined ? 1 : vInt(a.quantity, 0, MAX_QTY)
      const loc = vLoc(a.location)
      const serial = a.serial === undefined ? null : vSerial(a.serial)
      const o = orgOf(org, false)
      if (o.items[id]) fail('ALREADY_EXISTS')
      const cat = o.categories[catId] ?? fail('NOT_FOUND')
      if (serial !== null && Object.values(o.items).some((i) => i.serial !== null && serialKey(i.serial) === serialKey(serial))) fail('CONFLICT')
      const method = m ?? cat.method, life = l ?? cat.useful_life_months
      if (method === 'declining' && !declOk(life)) fail('FAILED_PRECONDITION')
      const oo = orgOf(org, true)
      const it = { item_id: id, name, category_id: catId, serial, status: 'active', cost_cents: cost, salvage_cents: salvage,
        in_service_date: isd, method, useful_life_months: life, stock: {}, maintenance_cost_cents: 0, created_at: req.at, session: null, disposal: null }
      oo.items[id] = it
      if (qty > 0) { it.stock[loc] = qty; addMovement(oo, req.at, it, 'initial', loc, null, qty, qty, null) }
      ctx.touch()
      return { ok: true, item: itemView(it) }
    },

    'inventory.get_item'(a, req) {
      shape(a, ['org', 'item_id', 'as_of'], ['org', 'item_id'])
      const org = vId(a.org), id = vId(a.item_id)
      const asOf = a.as_of === undefined ? today(req) : vDate(a.as_of)
      const it = orgOf(org, false).items[id] ?? fail('NOT_FOUND')
      return { ok: true, item: itemView(it), valuation: valueAt(it, asOf), maintenance: it.session ? { ...it.session } : null, disposal: it.disposal ? { ...it.disposal } : null }
    },

    'inventory.update_item'(a) {
      shape(a, ['org', 'item_id', 'name', 'category_id', 'serial'], ['org', 'item_id'])
      const org = vId(a.org), id = vId(a.item_id)
      if (a.name === undefined && a.category_id === undefined && a.serial === undefined) fail(BAD)
      const name = a.name === undefined ? undefined : vText(a.name, 120)
      const catId = a.category_id === undefined ? undefined : vId(a.category_id)
      const serial = a.serial === undefined ? undefined : a.serial === null ? null : vSerial(a.serial)
      const o = orgOf(org, false)
      const it = o.items[id] ?? fail('NOT_FOUND')
      if (catId !== undefined && !o.categories[catId]) fail('NOT_FOUND')
      if (it.status === 'retired') fail('FAILED_PRECONDITION')
      if (serial && Object.values(o.items).some((i) => i !== it && i.serial !== null && serialKey(i.serial) === serialKey(serial))) fail('CONFLICT')
      if (name !== undefined) it.name = name
      if (catId !== undefined) it.category_id = catId
      if (serial !== undefined) it.serial = serial
      ctx.touch()
      return { ok: true, item: itemView(it) }
    },

    'inventory.list_items'(a) {
      shape(a, ['org', 'category_id', 'status', 'location', 'limit', 'cursor'], ['org'])
      const org = vId(a.org)
      const catId = a.category_id === undefined ? undefined : vId(a.category_id)
      const status = a.status === undefined ? undefined : vEnum(a.status, STATUSES)
      const loc = a.location === undefined ? undefined : vLoc(a.location)
      const limit = a.limit === undefined ? 20 : vInt(a.limit, 1, 100)
      const cursor = a.cursor === undefined ? undefined : vId(a.cursor)
      const o = orgOf(org, false)
      if (catId !== undefined && !o.categories[catId]) fail('NOT_FOUND')
      const keep = catId === undefined ? null : descendants(o, catId)
      const list = Object.values(o.items).filter((it) => (!keep || keep.has(it.category_id)) && (!status || it.status === status) && (!loc || (it.stock[loc] ?? 0) > 0))
        .sort((x, y) => cmp(x.item_id, y.item_id))
      const { out, next } = page(list, limit, (it) => it.item_id, (it) => cursor === undefined || it.item_id > cursor)
      return { ok: true, items: out.map((it) => ({ item_id: it.item_id, name: it.name, category_id: it.category_id, status: it.status, quantity: qtyOf(it), cost_cents: it.cost_cents })), next_cursor: next }
    },

    'inventory.record_movement'(a, req) {
      shape(a, ['org', 'item_id', 'kind', 'quantity', 'location', 'to_location', 'note'], ['org', 'item_id', 'kind', 'quantity', 'location'])
      const org = vId(a.org), id = vId(a.item_id), kind = vEnum(a.kind, KINDS)
      const qty = vInt(a.quantity, kind === 'adjustment' ? 0 : 1, MAX_QTY)
      const loc = vLoc(a.location)
      let to = null
      if (kind === 'transfer') { if (a.to_location === undefined) fail(BAD); to = vLoc(a.to_location); if (to === loc) fail(BAD) } else if (a.to_location !== undefined) fail(BAD)
      const note = a.note === undefined ? null : vText(a.note, 200)
      const o = orgOf(org, false)
      const it = o.items[id] ?? fail('NOT_FOUND')
      if (it.status === 'retired') fail('FAILED_PRECONDITION')
      if (it.status === 'in_maintenance' && (kind === 'issue' || kind === 'transfer')) fail('FAILED_PRECONDITION')
      const here = it.stock[loc] ?? 0, total = qtyOf(it)
      if ((kind === 'issue' || kind === 'transfer') && qty > here) fail('OUT_OF_RANGE')
      if (kind === 'receipt' && total + qty > MAX_QTY) fail('OUT_OF_RANGE')
      if (kind === 'adjustment' && total - here + qty > MAX_QTY) fail('OUT_OF_RANGE')
      let delta = 0
      if (kind === 'receipt') { it.stock[loc] = here + qty; delta = qty }
      else if (kind === 'issue') { it.stock[loc] = here - qty; delta = -qty }
      else if (kind === 'transfer') { it.stock[loc] = here - qty; it.stock[to] = (it.stock[to] ?? 0) + qty }
      else { it.stock[loc] = qty; delta = qty - here }
      for (const k of Object.keys(it.stock)) if (it.stock[k] === 0) delete it.stock[k]
      const mv = addMovement(o, req.at, it, kind, loc, to, qty, delta, note)
      ctx.touch()
      return { ok: true, movement: { ...mv }, quantity: qtyOf(it), stock: stockOf(it) }
    },

    'inventory.list_movements'(a) {
      shape(a, ['org', 'item_id', 'kind', 'location', 'from', 'to', 'limit', 'cursor'], ['org'])
      const org = vId(a.org)
      const f = {}
      if (a.item_id !== undefined) f.item_id = vId(a.item_id)
      if (a.kind !== undefined) f.kind = vEnum(a.kind, ALL_KINDS)
      if (a.location !== undefined) f.location = vLoc(a.location)
      if (a.from !== undefined) f.from = vInstant(a.from)
      if (a.to !== undefined) f.to = vInstant(a.to)
      if (f.from !== undefined && f.to !== undefined && f.from > f.to) fail(BAD)
      const limit = a.limit === undefined ? 50 : vInt(a.limit, 1, 200)
      if (a.cursor !== undefined && !(typeof a.cursor === 'string' && MV_RE.test(a.cursor))) fail(BAD)
      const after = a.cursor === undefined ? 0 : mvNum(a.cursor)
      if (f.item_id !== undefined && !orgOf(org, false).items[f.item_id]) fail('NOT_FOUND')
      const { out, next } = page(movements(org, f), limit, (m) => m.movement_id, (m) => mvNum(m.movement_id) > after)
      return { ok: true, movements: out, next_cursor: next }
    },

    'inventory.schedule_maintenance'(a, req) {
      shape(a, ['org', 'plan_id', 'item_id', 'label', 'interval_days', 'first_due'], ['org', 'plan_id', 'item_id', 'label', 'interval_days'])
      const org = vId(a.org), pid = vId(a.plan_id), id = vId(a.item_id), label = vText(a.label, 80)
      const interval = vInt(a.interval_days, 1, 3650)
      const first = a.first_due === undefined ? undefined : vDate(a.first_due)
      const o = orgOf(org, false)
      if (o.plans[pid]) fail('ALREADY_EXISTS')
      const it = o.items[id] ?? fail('NOT_FOUND')
      if (it.status === 'retired') fail('FAILED_PRECONDITION')
      const key = nameKey(label)
      if (Object.values(o.plans).some((p) => p.item_id === id && p.active && nameKey(p.label) === key)) fail('CONFLICT')
      const p = { plan_id: pid, item_id: id, label, interval_days: interval, next_due: first ?? addDays(today(req), interval), last_done: null, done_count: 0, total_cost_cents: 0, active: true }
      o.plans[pid] = p
      ctx.touch()
      return { ok: true, plan: planView(p) }
    },

    'inventory.start_maintenance'(a, req) {
      shape(a, ['org', 'item_id', 'plan_id'], ['org', 'item_id'])
      const org = vId(a.org), id = vId(a.item_id)
      const pid = a.plan_id === undefined ? null : vId(a.plan_id)
      const o = orgOf(org, false)
      const it = o.items[id] ?? fail('NOT_FOUND')
      if (pid !== null && (!o.plans[pid] || o.plans[pid].item_id !== id)) fail('NOT_FOUND')
      if (it.status !== 'active') fail('FAILED_PRECONDITION')
      it.status = 'in_maintenance'
      it.session = { plan_id: pid, started_at: req.at }
      ctx.touch()
      return { ok: true, item_id: id, status: it.status, plan_id: pid, started_at: req.at }
    },

    'inventory.complete_maintenance'(a, req) {
      shape(a, ['org', 'item_id', 'cost_cents', 'done_date'], ['org', 'item_id', 'cost_cents'])
      const org = vId(a.org), id = vId(a.item_id), cost = vInt(a.cost_cents, 0, 1_000_000_000)
      const done = a.done_date === undefined ? today(req) : vDate(a.done_date)
      const o = orgOf(org, false)
      const it = o.items[id] ?? fail('NOT_FOUND')
      if (it.status !== 'in_maintenance') fail('FAILED_PRECONDITION')
      if (done < it.session.started_at.slice(0, 10) || done > today(req)) fail('OUT_OF_RANGE')
      const pid = it.session.plan_id
      let next = null
      if (pid !== null) {
        const p = o.plans[pid]
        p.last_done = done; p.next_due = next = addDays(done, p.interval_days); p.done_count += 1; p.total_cost_cents += cost
      }
      it.maintenance_cost_cents += cost
      it.status = 'active'
      it.session = null
      ctx.touch()
      return { ok: true, item_id: id, status: 'active', plan_id: pid, done_date: done, cost_cents: cost, next_due: next, maintenance_cost_cents: it.maintenance_cost_cents }
    },

    'inventory.list_due_maintenance'(a, req) {
      shape(a, ['org', 'as_of', 'horizon_days', 'item_id'], ['org'])
      const org = vId(a.org)
      const asOf = a.as_of === undefined ? today(req) : vDate(a.as_of)
      const horizon = a.horizon_days === undefined ? 0 : vInt(a.horizon_days, 0, 365)
      const id = a.item_id === undefined ? undefined : vId(a.item_id)
      const o = orgOf(org, false)
      if (id !== undefined && !o.items[id]) fail('NOT_FOUND')
      const limitDate = addDays(asOf, horizon)
      const due = Object.values(o.plans).filter((p) => p.active && (id === undefined || p.item_id === id) && p.next_due <= limitDate)
        .sort((x, y) => cmp(x.next_due, y.next_due) || cmp(x.item_id, y.item_id) || cmp(x.plan_id, y.plan_id))
        .map((p) => {
          const d = dayNum(asOf) - dayNum(p.next_due)
          return { plan_id: p.plan_id, item_id: p.item_id, label: p.label, next_due: p.next_due, days_overdue: d, state: d > 0 ? 'overdue' : d === 0 ? 'due' : 'upcoming', item_status: o.items[p.item_id].status }
        })
      return { ok: true, as_of: asOf, until: limitDate, plans: due }
    },

    'inventory.depreciation_schedule'(a) {
      shape(a, ['org', 'item_id'], ['org', 'item_id'])
      const org = vId(a.org), id = vId(a.item_id)
      const it = orgOf(org, false).items[id] ?? fail('NOT_FOUND')
      const base = it.cost_cents - it.salvage_cents, life = it.useful_life_months
      const rows = []
      if (it.method !== 'none') {
        for (let k = 1; (k - 1) * 12 < life; k++) {
          const a0 = accumulated(it, (k - 1) * 12), a1 = accumulated(it, Math.min(k * 12, life))
          rows.push({ year: k, start_date: addMonths(it.in_service_date, (k - 1) * 12), months: Math.min(k * 12, life) - (k - 1) * 12,
            opening_cents: it.cost_cents - a0, allowance_cents: a1 - a0, closing_cents: it.cost_cents - a1 })
        }
      }
      return { ok: true, item_id: id, method: it.method, useful_life_months: life, rate_bp: it.method === 'declining' ? rateBp(life / 12) : null,
        base_cents: base, end_date: addMonths(it.in_service_date, life), rows }
    },

    'inventory.valuation'(a, req) {
      shape(a, ['org', 'as_of', 'category_id'], ['org'])
      const org = vId(a.org)
      const asOf = a.as_of === undefined ? today(req) : vDate(a.as_of)
      const catId = a.category_id === undefined ? undefined : vId(a.category_id)
      if (catId !== undefined && !orgOf(org, false).categories[catId]) fail('NOT_FOUND')
      const items = valuation(org, asOf, catId)
      const by = new Map()
      const totals = { count: 0, cost_cents: 0, accumulated_cents: 0, book_value_cents: 0 }
      for (const v of items) {
        if (!by.has(v.category_id)) by.set(v.category_id, { category_id: v.category_id, count: 0, cost_cents: 0, accumulated_cents: 0, book_value_cents: 0 })
        for (const t of [by.get(v.category_id), totals]) { t.count += 1; t.cost_cents += v.cost_cents; t.accumulated_cents += v.accumulated_cents; t.book_value_cents += v.book_value_cents }
      }
      return { ok: true, as_of: asOf,
        items: items.map((v) => ({ item_id: v.item_id, category_id: v.category_id, cost_cents: v.cost_cents, accumulated_cents: v.accumulated_cents, book_value_cents: v.book_value_cents })),
        by_category: [...by.values()].sort((x, y) => cmp(x.category_id, y.category_id)), totals }
    },

    'inventory.dispose_item'(a, req) {
      shape(a, ['org', 'item_id', 'disposal_date', 'proceeds_cents'], ['org', 'item_id', 'disposal_date'])
      const org = vId(a.org), id = vId(a.item_id), date = vDate(a.disposal_date)
      const proceeds = a.proceeds_cents === undefined ? 0 : vInt(a.proceeds_cents, 0, MAX_MONEY)
      const o = orgOf(org, false)
      const it = o.items[id] ?? fail('NOT_FOUND')
      if (it.status !== 'active') fail('FAILED_PRECONDITION')
      if (date < it.in_service_date || date > today(req)) fail('OUT_OF_RANGE')
      const book = valueAt(it, date).book_value_cents
      const ids = []
      for (const s of stockOf(it)) ids.push(addMovement(o, req.at, it, 'disposal', s.location, null, s.quantity, -s.quantity, null).movement_id)
      it.stock = {}
      for (const p of Object.values(o.plans)) if (p.item_id === id) p.active = false
      it.status = 'retired'
      it.disposal = { date, proceeds_cents: proceeds, book_value_cents: book, gain_cents: proceeds - book }
      ctx.touch()
      return { ok: true, item_id: id, status: 'retired', disposal: { ...it.disposal }, movements: ids }
    },
  }

  const operations = {}
  for (const [name, fn] of Object.entries(ops)) {
    operations[name] = (args, req) => {
      try { return fn(args, req) } catch (e) { if (e instanceof Fail) return { ok: false, error: e.code }; throw e }
    }
  }

  // ---- interface pour les autres modules (imports, reports) ----
  const api = {
    createCategory: (args, at) => operations['inventory.create_category'](args, { at }),
    createItem: (args, at) => operations['inventory.create_item'](args, { at }),
    recordMovement: (args, at) => operations['inventory.record_movement'](args, { at }),
    // Essai à blanc : exécute fn puis rétablit l'état exact d'avant.
    dryRun(fn) {
      const saved = JSON.stringify(state.orgs)
      try { return fn() } finally { state.orgs = JSON.parse(saved) }
    },
    listCategories: (org) => listCategories(org),
    itemValues: (org, asOf, categoryId) => valuation(org, asOf, categoryId),
    listMovements: (org, filter) => movements(org, filter),
    getItem(org, itemId, asOf) {
      const it = orgOf(org, false).items[itemId]
      return it ? { ...itemView(it), valuation: valueAt(it, asOf) } : null
    },
  }
  return { operations, snapshot: () => state, api }
}
