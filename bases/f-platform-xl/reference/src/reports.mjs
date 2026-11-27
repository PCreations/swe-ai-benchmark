// Module de fond `reports` (F-PLATFORM-XL) : rapports internes agrégés sur inventory, support, staff
// et ledger ; définitions enregistrées, planification et historique d'exécutions.
// Référence compacte, conforme à modules/reports.md.
class Fail extends Error { constructor(code) { super(code); this.code = code } }
const fail = (code) => { throw new Fail(code) }
const BAD = () => fail('INVALID_ARGUMENT')
const isObj = (v) => v !== null && typeof v === 'object' && !Array.isArray(v)
const cmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0)
const rnd = (n, d) => Math.floor((2 * n + d) / (2 * d)) // arrondi demi vers le haut, n >= 0
const pad = (n, w = 2) => String(n).padStart(w, '0')

// ---------- calendrier ----------
function dayOf(s) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s); if (!m) return null
  const y = +m[1], mo = +m[2], d = +m[3]
  if (mo < 1 || mo > 12 || d < 1) return null
  const t = Date.UTC(y, mo - 1, d), dt = new Date(t)
  if (dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d) return null
  return Math.round(t / 864e5)
}
const dateOf = (n) => new Date(n * 864e5).toISOString().slice(0, 10)
const weekday = (n) => (((n + 3) % 7) + 7) % 7 // 0 = lundi
function weekOf(n) {
  const th = n - weekday(n) + 3, y = +dateOf(th).slice(0, 4)
  return `${y}-W${pad(Math.floor((th - dayOf(`${y}-01-01`)) / 7) + 1)}`
}
function mondayOf(w) { // 'AAAA-Www' -> numéro de jour du lundi (ou null si la semaine n'existe pas)
  const m = /^(\d{4})-W(\d{2})$/.exec(w); if (!m) return null
  const j4 = dayOf(`${m[1]}-01-04`), mon = j4 - weekday(j4) + 7 * (+m[2] - 1)
  return +m[2] >= 1 && weekOf(mon) === w ? mon : null
}
const mIdx = (p) => +p.slice(0, 4) * 12 + (+p.slice(5, 7) - 1)
const mStr = (i) => `${Math.floor(i / 12)}-${pad((i % 12) + 1)}`
const lastDay = (p) => dateOf(dayOf(mStr(mIdx(p) + 1) + '-01') - 1)
function addMonths(d, k) { // ajout_mois : même jour, borné au dernier jour du mois d'arrivée
  const p = mStr(mIdx(d.slice(0, 7)) + k), last = +lastDay(p).slice(8)
  return `${p}-${pad(Math.min(+d.slice(8), last))}`
}
const inYears = (s) => +s.slice(0, 4) >= 2000 && +s.slice(0, 4) <= 2099

// ---------- valeurs et jetons relatifs ----------
const RE_ORG = /^[a-z0-9][a-z0-9_-]{0,31}$/
const RE_INV = /^[A-Za-z0-9_-]{1,32}$/
const RE_STAFF = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/
const RE_DEF = /^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$/
const RE_RUN = /^RUN-(\d{6,})$/
const re = (r) => (v) => (typeof v === 'string' && r.test(v) ? v : BAD())
const int = (a, b) => (v) => (Number.isInteger(v) && v >= a && v <= b ? v : BAD())
const oneOf = (vals) => (v) => (typeof v === 'string' && vals.includes(v) ? v : BAD())
const bool = (v) => (typeof v === 'boolean' ? v : BAD())
const loc = (v) => (typeof v === 'string' && /^[A-Za-z0-9_-]{1,16}$/.test(v) ? v.replace(/[a-z]/g, (c) => c.toUpperCase()) : BAD())
function tok(v, name, max) { // '@name' ou '@name-N' -> N (0 sans suffixe), sinon undefined
  const m = new RegExp(`^@${name}(?:-([1-9][0-9]{0,3}))?$`).exec(v)
  if (!m) return undefined
  const n = m[1] ? +m[1] : 0
  return n <= max ? n : BAD()
}
// Un « champ temporel » est validé (forme) puis résolu à l'exécution (resolve) avec `at`.
const T = {
  date(v) {
    if (typeof v !== 'string') BAD()
    if (v[0] === '@') { if (tok(v, 'today', 3660) === undefined && tok(v, 'eom', 120) === undefined) BAD(); return v }
    return dayOf(v) !== null && inYears(v) ? v : BAD()
  },
  month(v) {
    if (typeof v !== 'string') BAD()
    if (v[0] === '@') { if (tok(v, 'month', 120) === undefined) BAD(); return v }
    return /^\d{4}-(0[1-9]|1[0-2])$/.test(v) && inYears(v) ? v : BAD()
  },
  week(v) {
    if (typeof v !== 'string') BAD()
    if (v[0] === '@') { if (tok(v, 'week', 520) === undefined) BAD(); return v }
    return mondayOf(v) !== null && inYears(v) ? v : BAD()
  },
}
function resolve(kind, v, at) {
  if (v === null || v[0] !== '@') return v
  const today = dayOf(at.slice(0, 10)); let r
  if (kind === 'date') {
    const n = tok(v, 'today', 3660)
    r = n !== undefined ? dateOf(today - n) : lastDay(mStr(mIdx(at.slice(0, 7)) - tok(v, 'eom', 120)))
  } else if (kind === 'month') r = mStr(mIdx(at.slice(0, 7)) - tok(v, 'month', 120))
  else r = weekOf(mondayOf(weekOf(today)) - 7 * tok(v, 'week', 520))
  return inYears(r) ? r : fail('OUT_OF_RANGE')
}
const temporal = (kind) => Object.assign((v) => T[kind](v), { kind })

// ---------- format des nombres et CSV ----------
const money = (c) => (c < 0 ? '-' : '') + `${Math.floor(Math.abs(c) / 100)}.${pad(Math.abs(c) % 100)}`
const pct = (bp) => (bp === null ? '' : money(bp))
const hours = (m) => money(rnd(m * 100, 60))
const csvField = (v) => { const s = v === null ? '' : String(v); return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s }
const csvText = (lines) => lines.map((l) => l.map(csvField).join(',') + '\r\n').join('')

// ---------- définitions des rapports ----------
const PAGING = { format: [oneOf(['json', 'csv']), false, 'json'], limit: [int(1, 100), false, 50], cursor: [re(/^r:[1-9][0-9]{0,6}$/), false, null] }
const PRIOS = ['low', 'normal', 'high', 'urgent']
const CLASS_LABEL = { 1: 'Capitaux', 2: 'Immobilisations', 3: 'Stocks', 4: 'Tiers', 5: 'Financier', 6: 'Charges', 7: 'Produits', 8: 'Comptes spéciaux', 9: 'Analytique' }
const SPECS = {
  asset_valuation: { as_of: [temporal('date'), false, '@today'], category_id: [re(RE_INV), false, null], group_by: [oneOf(['category', 'root']), false, 'category'], sort: [oneOf(['category', 'book_value']), false, 'category'] },
  stock_movements: { from_month: [temporal('month'), true], to_month: [temporal('month'), true], location: [loc, false, null], item_id: [re(RE_INV), false, null] },
  sla_compliance: { from_month: [temporal('month'), true], to_month: [temporal('month'), true], priority: [oneOf(PRIOS), false, null] },
  support_workload: { created_from: [temporal('date'), false, null], created_to: [temporal('date'), false, null], sort: [oneOf(['assignee', 'active', 'breached']), false, 'assignee'] },
  staff_hours: { from_week: [temporal('week'), true], to_week: [temporal('week'), true], employee_id: [re(RE_STAFF), false, null], status: [oneOf(['active', 'inactive']), false, null] },
  payroll_cost: { from_week: [temporal('week'), true], to_week: [temporal('week'), true], overtime_premium_pct: [int(100, 300), false, 125], employer_charge_bp: [int(0, 10000), false, 0], group_by: [oneOf(['week', 'employee']), false, 'week'] },
  ledger_by_class: { from_period: [temporal('month'), true], to_period: [temporal('month'), true], class: [int(1, 9), false, null], include_zero: [bool, false, false] },
  dashboard: { from_month: [temporal('month'), true], to_month: [temporal('month'), true] },
}
const REPORTS = Object.keys(SPECS)
const NO_PAGING = new Set(['dashboard'])
function parseFields(args, spec) {
  if (!isObj(args)) BAD()
  for (const k of Object.keys(args)) if (!Object.hasOwn(spec, k)) BAD()
  const out = {}
  for (const [k, [fn, req, def]] of Object.entries(spec)) {
    if (!Object.hasOwn(args, k)) { if (req) BAD(); out[k] = def === undefined ? null : def; continue }
    out[k] = fn(args[k])
  }
  return out
}
// Forme complète d'un appel de rapport (org + paramètres + pagination).
function parseReportArgs(report, args) {
  const spec = { org: [re(RE_ORG), true], ...SPECS[report], format: PAGING.format }
  if (!NO_PAGING.has(report)) Object.assign(spec, { limit: PAGING.limit, cursor: PAGING.cursor })
  const a = parseFields(args, spec)
  if (a.format === 'csv' && isObj(args) && (Object.hasOwn(args, 'limit') || Object.hasOwn(args, 'cursor'))) BAD()
  return a
}
function resolveParams(report, a, at) {
  const p = {}
  for (const [k, [fn]] of Object.entries(SPECS[report])) p[k] = fn.kind ? resolve(fn.kind, a[k], at) : a[k]
  return p
}
const rangeCheck = (from, to, max, count) => { if (from > to || count(from, to) > max) fail('OUT_OF_RANGE') }
const monthsSpan = (f, t) => mIdx(t) - mIdx(f) + 1
const weeksSpan = (f, t) => (mondayOf(t) - mondayOf(f)) / 7 + 1

export function createModule(ctx) {
  const st = ctx.state ?? { orgs: {} }
  const EMPTY = {
    inventory: { listCategories: () => [], itemValues: () => [], listMovements: () => [], getItem: () => null },
    support: { tickets: () => [] },
    staff: { employees: () => [], weeklyHours: () => [] },
    ledger: { accounts: () => [], balanceAt: () => 0, periodBalances: () => [] },
  }
  const dep = (id) => ctx.module(id)?.api ?? EMPTY[id]
  const orgOf = (o, create) => st.orgs[o] ?? (create ? (st.orgs[o] = { defs: {}, runs: [], run_seq: 0 }) : { defs: {}, runs: [], run_seq: 0 })

  // ----- calculs : chacun rend { rows, extra (sous-totaux et totaux), csv: [lignes] } -----
  const builders = {
    asset_valuation(org, p) {
      const inv = dep('inventory'), cats = inv.listCategories(org), byId = new Map(cats.map((c) => [c.category_id, c]))
      if (p.category_id !== null && !byId.has(p.category_id)) fail('NOT_FOUND')
      const items = inv.itemValues(org, p.as_of, p.category_id ?? undefined)
      const root = (id) => { let c = byId.get(id); while (c.parent_id !== null) c = byId.get(c.parent_id); return c }
      const z = () => ({ count: 0, cost_cents: 0, accumulated_cents: 0, book_value_cents: 0 })
      const add = (g, it) => { g.count++; g.cost_cents += it.cost_cents; g.accumulated_cents += it.accumulated_cents; g.book_value_cents += it.book_value_cents }
      const groups = new Map(), methods = { linear: z(), declining: z(), none: z() }, tot = z()
      for (const it of items) {
        const c = p.group_by === 'root' ? root(it.category_id) : byId.get(it.category_id)
        if (!groups.has(c.category_id)) groups.set(c.category_id, { category_id: c.category_id, name: c.name, depth: c.depth, ...z() })
        add(groups.get(c.category_id), it); add(methods[it.method], it); add(tot, it)
      }
      const bp = (g) => ({ ...g, depreciation_bp: g.cost_cents > 0 ? rnd(g.accumulated_cents * 10000, g.cost_cents) : null })
      const rows = [...groups.values()].map(bp).sort((a, b) => (p.sort === 'book_value' ? b.book_value_cents - a.book_value_cents : 0) || cmp(a.category_id, b.category_id))
      const totals = bp(tot)
      const line = (t, r) => [t, r.category_id ?? '', r.name ?? '', r.count, money(r.cost_cents), money(r.accumulated_cents), money(r.book_value_cents), pct(r.depreciation_bp)]
      return { rows, extra: { by_method: ['linear', 'declining', 'none'].map((m) => bp({ method: m, ...methods[m] })), totals },
        csv: [['row_type', 'category_id', 'name', 'count', 'cost', 'accumulated', 'book_value', 'depreciation_pct'], ...rows.map((r) => line('detail', r)), line('total', totals)] }
    },
    stock_movements(org, p) {
      rangeCheck(p.from_month, p.to_month, 24, monthsSpan)
      const inv = dep('inventory')
      if (p.item_id !== null && inv.getItem(org, p.item_id, lastDay(p.to_month)) === null) fail('NOT_FOUND')
      const f = { from: p.from_month + '-01T00:00:00Z', to: mStr(mIdx(p.to_month) + 1) + '-01T00:00:00Z' }
      if (p.item_id !== null) f.item_id = p.item_id
      const z = () => ({ movements: 0, in_qty: 0, out_qty: 0, transfer_in: 0, transfer_out: 0, adjustment: 0, disposed: 0, net: 0 })
      const cells = new Map()
      const cell = (l, m) => { const k = l + '|' + m; if (!cells.has(k)) cells.set(k, { location: l, month: m, ...z() }); return cells.get(k) }
      for (const mv of inv.listMovements(org, f)) {
        const m = mv.at.slice(0, 7), c = cell(mv.location, m); c.movements++
        if (mv.kind === 'initial' || mv.kind === 'receipt') c.in_qty += mv.quantity
        else if (mv.kind === 'issue') c.out_qty += mv.quantity
        else if (mv.kind === 'adjustment') c.adjustment += mv.delta
        else if (mv.kind === 'disposal') c.disposed += mv.quantity
        else { c.transfer_out += mv.quantity; const d = cell(mv.to_location, m); d.movements++; d.transfer_in += mv.quantity }
      }
      const KEYS = Object.keys(z())
      const rows = [...cells.values()].filter((c) => p.location === null || c.location === p.location)
        .map((c) => ({ ...c, net: c.in_qty + c.transfer_in + c.adjustment - c.out_qty - c.transfer_out - c.disposed }))
        .sort((a, b) => cmp(a.location, b.location) || cmp(a.month, b.month))
      const subs = [], tot = z()
      for (const r of rows) {
        let s = subs[subs.length - 1]
        if (!s || s.location !== r.location) subs.push(s = { location: r.location, ...z() })
        for (const k of KEYS) { s[k] += r[k]; tot[k] += r[k] }
      }
      const line = (t, r) => [t, r.location ?? '', r.month ?? '', ...KEYS.map((k) => r[k])]
      const csv = [['row_type', 'location', 'month', 'movements', 'in', 'out', 'transfer_in', 'transfer_out', 'adjustment', 'disposed', 'net']]
      for (const s of subs) { for (const r of rows) if (r.location === s.location) csv.push(line('detail', r)); csv.push(line('subtotal', s)) }
      csv.push(line('total', tot))
      return { rows, extra: { by_location: subs, totals: tot }, csv }
    },
    sla_compliance(org, p, at) {
      rangeCheck(p.from_month, p.to_month, 24, monthsSpan)
      const z = () => ({ tickets: 0, first_response_met: 0, first_response_breached: 0, resolution_met: 0, resolution_breached: 0, sla_met: 0, res_sum: 0, res_n: 0 })
      const add = (g, t) => {
        g.tickets++; if (t.sla_met) g.sla_met++
        if (t.first_response.state === 'met') g.first_response_met++; else if (t.first_response.state === 'breached') g.first_response_breached++
        if (t.resolution.state === 'met') g.resolution_met++; else if (t.resolution.state === 'breached') g.resolution_breached++
        if (t.resolved_at !== null) { g.res_sum += t.resolution.elapsed_minutes; g.res_n++ }
      }
      const fin = (g) => { const { res_sum, res_n, ...r } = g; return { ...r, compliance_bp: r.tickets ? rnd(r.sla_met * 10000, r.tickets) : null, avg_resolution_minutes: res_n ? rnd(res_sum, res_n) : null } }
      const cells = new Map(), months = new Map(), tot = z()
      for (const t of dep('support').tickets(org, at)) {
        const m = t.created_at.slice(0, 7)
        if (m < p.from_month || m > p.to_month || (p.priority !== null && t.priority !== p.priority)) continue
        const k = m + '|' + t.priority
        if (!cells.has(k)) cells.set(k, { month: m, priority: t.priority, ...z() })
        if (!months.has(m)) months.set(m, { month: m, ...z() })
        add(cells.get(k), t); add(months.get(m), t); add(tot, t)
      }
      const rows = [...cells.values()].sort((a, b) => cmp(a.month, b.month) || PRIOS.indexOf(a.priority) - PRIOS.indexOf(b.priority)).map(fin)
      const subs = [...months.values()].sort((a, b) => cmp(a.month, b.month)).map(fin), totals = fin(tot)
      const line = (t, r) => [t, r.month ?? '', r.priority ?? '', r.tickets, r.first_response_met, r.first_response_breached, r.resolution_met, r.resolution_breached, r.sla_met, pct(r.compliance_bp), r.avg_resolution_minutes]
      const csv = [['row_type', 'month', 'priority', 'tickets', 'fr_met', 'fr_breached', 'res_met', 'res_breached', 'sla_met', 'compliance_pct', 'avg_resolution_minutes']]
      for (const s of subs) { for (const r of rows) if (r.month === s.month) csv.push(line('detail', r)); csv.push(line('subtotal', s)) }
      csv.push(line('total', totals))
      return { rows, extra: { by_month: subs, totals }, csv }
    },
    support_workload(org, p, at) {
      if (p.created_from !== null && p.created_to !== null && p.created_from > p.created_to) fail('OUT_OF_RANGE')
      const z = () => ({ tickets: 0, active: 0, resolved: 0, cancelled: 0, breached: 0, escalated: 0, res_sum: 0, res_n: 0 })
      const groups = new Map(), tot = z()
      const add = (g, t) => {
        g.tickets++
        if (['new', 'open', 'pending'].includes(t.status)) g.active++
        else if (t.status === 'cancelled') g.cancelled++
        else g.resolved++
        if (!t.sla_met) g.breached++
        if (t.escalation_level > 0) g.escalated++
        if (t.resolved_at !== null) { g.res_sum += t.resolution.elapsed_minutes; g.res_n++ }
      }
      for (const t of dep('support').tickets(org, at)) {
        const d = t.created_at.slice(0, 10)
        if ((p.created_from !== null && d < p.created_from) || (p.created_to !== null && d > p.created_to)) continue
        const k = t.assignee ?? '\u0000'
        if (!groups.has(k)) groups.set(k, { assignee: t.assignee, ...z() })
        add(groups.get(k), t); add(tot, t)
      }
      const fin = (g) => { const { res_sum, res_n, ...r } = g; return { ...r, avg_resolution_minutes: res_n ? rnd(res_sum, res_n) : null } }
      const share = (g) => ({ ...g, share_bp: rnd(g.tickets * 10000, tot.tickets) })
      const named = [...groups.values()].filter((g) => g.assignee !== null).map(fin).map(share)
        .sort((a, b) => (p.sort === 'active' ? b.active - a.active : p.sort === 'breached' ? b.breached - a.breached : 0) || cmp(a.assignee, b.assignee))
      const rows = groups.has('\u0000') ? [...named, share(fin(groups.get('\u0000')))] : named
      const totals = fin(tot)
      const line = (t, r) => [t, r.assignee ?? '', r.tickets, r.active, r.resolved, r.cancelled, r.breached, r.escalated, r.avg_resolution_minutes, t === 'total' ? '' : pct(r.share_bp)]
      return { rows, extra: { totals },
        csv: [['row_type', 'assignee', 'tickets', 'active', 'resolved', 'cancelled', 'breached', 'escalated', 'avg_resolution_minutes', 'share_pct'], ...rows.map((r) => line('detail', r)), line('total', totals)] }
    },
    staff_hours(org, p) {
      rangeCheck(p.from_week, p.to_week, 26, weeksSpan)
      const sf = dep('staff'), emps = new Map(sf.employees(org).map((e) => [e.employee_id, e]))
      if (p.employee_id !== null && !emps.has(p.employee_id)) fail('NOT_FOUND')
      const KEYS = ['shift_count', 'worked_minutes', 'regular_minutes', 'overtime_minutes']
      const rows = sf.weeklyHours(org).filter((h) => h.week >= p.from_week && h.week <= p.to_week && (p.employee_id === null || h.employee_id === p.employee_id)
        && (p.status === null || emps.get(h.employee_id).status === p.status))
        .map((h) => ({ employee_id: h.employee_id, name: emps.get(h.employee_id).name, week: h.week, shift_count: h.shift_count, worked_minutes: h.worked_minutes, regular_minutes: h.regular_minutes, overtime_minutes: h.overtime_minutes }))
      const z = () => Object.fromEntries(KEYS.map((k) => [k, 0]))
      const byEmp = [], weeks = new Map(), tot = { weeks: 0, ...z() }
      for (const r of rows) {
        let s = byEmp[byEmp.length - 1]
        if (!s || s.employee_id !== r.employee_id) byEmp.push(s = { employee_id: r.employee_id, name: r.name, weeks: 0, ...z() })
        if (!weeks.has(r.week)) weeks.set(r.week, { week: r.week, employees: 0, ...z() })
        const w = weeks.get(r.week); s.weeks++; w.employees++
        for (const k of KEYS) { s[k] += r[k]; w[k] += r[k]; tot[k] += r[k] }
      }
      tot.weeks = weeks.size
      const line = (t, r) => [t, r.employee_id ?? '', r.name ?? '', r.week ?? '', r.shift_count, hours(r.worked_minutes), hours(r.regular_minutes), hours(r.overtime_minutes)]
      const csv = [['row_type', 'employee_id', 'name', 'week', 'shifts', 'worked_hours', 'regular_hours', 'overtime_hours']]
      for (const s of byEmp) { for (const r of rows) if (r.employee_id === s.employee_id) csv.push(line('detail', r)); csv.push(line('subtotal', s)) }
      csv.push(line('total', tot))
      return { rows, extra: { by_employee: byEmp, by_week: [...weeks.values()].sort((a, b) => cmp(a.week, b.week)), totals: tot }, csv }
    },
    payroll_cost(org, p) {
      rangeCheck(p.from_week, p.to_week, 26, weeksSpan)
      const sf = dep('staff'), emps = new Map(sf.employees(org).map((e) => [e.employee_id, e]))
      const KEYS = ['worked_minutes', 'overtime_minutes', 'regular_pay_cents', 'overtime_pay_cents', 'gross_cents', 'charges_cents', 'cost_cents']
      const z = () => Object.fromEntries(KEYS.map((k) => [k, 0]))
      const groups = new Map(), tot = { lines: 0, ...z() }
      for (const h of sf.weeklyHours(org)) {
        if (h.week < p.from_week || h.week > p.to_week) continue
        const e = emps.get(h.employee_id), r = e.hourly_rate_cents
        const reg = rnd(r * h.regular_minutes, 60), ot = rnd(r * h.overtime_minutes * p.overtime_premium_pct, 6000), gross = reg + ot
        const ch = rnd(gross * p.employer_charge_bp, 10000)
        const v = { worked_minutes: h.worked_minutes, overtime_minutes: h.overtime_minutes, regular_pay_cents: reg, overtime_pay_cents: ot, gross_cents: gross, charges_cents: ch, cost_cents: gross + ch }
        const k = p.group_by === 'week' ? h.week : h.employee_id
        if (!groups.has(k)) groups.set(k, p.group_by === 'week' ? { week: k, lines: 0, ...z() } : { employee_id: k, name: e.name, lines: 0, ...z() })
        const g = groups.get(k); g.lines++; tot.lines++
        for (const kk of KEYS) { g[kk] += v[kk]; tot[kk] += v[kk] }
      }
      const avg = (g) => ({ ...g, avg_hourly_cost_cents: g.worked_minutes ? rnd(g.cost_cents * 60, g.worked_minutes) : null })
      const rows = [...groups.values()].sort((a, b) => cmp(a.week ?? a.employee_id, b.week ?? b.employee_id)).map(avg), totals = avg(tot)
      const W = p.group_by === 'week'
      const line = (t, r) => [t, ...(W ? [r.week ?? ''] : [r.employee_id ?? '', r.name ?? '']), r.lines, hours(r.worked_minutes), hours(r.overtime_minutes),
        money(r.regular_pay_cents), money(r.overtime_pay_cents), money(r.gross_cents), money(r.charges_cents), money(r.cost_cents), r.avg_hourly_cost_cents === null ? '' : money(r.avg_hourly_cost_cents)]
      return { rows, extra: { totals },
        csv: [['row_type', ...(W ? ['week'] : ['employee_id', 'name']), 'lines', 'worked_hours', 'overtime_hours', 'regular_pay', 'overtime_pay', 'gross', 'charges', 'cost', 'avg_hourly_cost'], ...rows.map((r) => line('detail', r)), line('total', totals)] }
    },
    ledger_by_class(org, p) {
      rangeCheck(p.from_period, p.to_period, 24, monthsSpan)
      const lg = dep('ledger'), accts = lg.accounts(org).filter((a) => p.class === null || +a.code[0] === p.class)
      const classes = [...new Set(accts.map((a) => +a.code[0]))].sort((a, b) => a - b)
      const pb = lg.periodBalances(org, p.from_period, p.to_period)
      const prevEnd = lastDay(mStr(mIdx(p.from_period) - 1))
      const rows = [], subs = [], tot = { opening_cents: 0, debit_cents: 0, credit_cents: 0, closing_cents: 0, net_income_cents: 0 }
      for (const c of classes) {
        const codes = accts.filter((a) => +a.code[0] === c).map((a) => a.code), set = new Set(codes)
        let bal = codes.reduce((s, code) => s + lg.balanceAt(org, code, prevEnd), 0)
        const s = { class: c, label: CLASS_LABEL[c], opening_cents: bal, debit_cents: 0, credit_cents: 0, closing_cents: 0 }
        let any = false
        for (let i = mIdx(p.from_period); i <= mIdx(p.to_period); i++) {
          const per = mStr(i); let d = 0, cr = 0
          for (const x of pb) if (x.period === per && set.has(x.account)) { d += x.debit; cr += x.credit }
          const r = { class: c, label: CLASS_LABEL[c], period: per, opening_cents: bal, debit_cents: d, credit_cents: cr, closing_cents: bal + d - cr }
          bal = r.closing_cents; s.debit_cents += d; s.credit_cents += cr
          if (p.include_zero || r.opening_cents !== 0 || d !== 0 || cr !== 0) { rows.push(r); any = true }
        }
        s.closing_cents = bal
        if (!any) continue
        subs.push(s)
        for (const k of ['opening_cents', 'debit_cents', 'credit_cents', 'closing_cents']) tot[k] += s[k]
        if (c === 6 || c === 7) tot.net_income_cents -= s.debit_cents - s.credit_cents
      }
      const line = (t, r) => [t, r.class ?? '', r.label ?? '', r.period ?? '', money(r.opening_cents), money(r.debit_cents), money(r.credit_cents), money(r.closing_cents)]
      const csv = [['row_type', 'class', 'label', 'period', 'opening', 'debit', 'credit', 'closing']]
      for (const s of subs) { for (const r of rows) if (r.class === s.class) csv.push(line('detail', r)); csv.push(line('subtotal', s)) }
      csv.push(line('total', tot))
      return { rows, extra: { by_class: subs, totals: tot }, csv }
    },
    dashboard(org, p, at) {
      rangeCheck(p.from_month, p.to_month, 12, monthsSpan)
      const inv = dep('inventory'), tickets = dep('support').tickets(org, at), wh = dep('staff').weeklyHours(org), lg = dep('ledger')
      const types = new Map(lg.accounts(org).map((a) => [a.code, a.type]))
      const pb = lg.periodBalances(org, p.from_month, p.to_month)
      const rows = []
      for (let i = mIdx(p.from_month); i <= mIdx(p.to_month); i++) {
        const m = mStr(i), vals = inv.itemValues(org, lastDay(m), undefined)
        const tk = tickets.filter((t) => t.created_at.slice(0, 7) === m), met = tk.filter((t) => t.sla_met).length
        const ws = wh.filter((h) => dateOf(mondayOf(h.week) + 3).slice(0, 7) === m)
        let rev = 0, exp = 0
        for (const x of pb) if (x.period === m) { const ty = types.get(x.account); if (ty === 'revenue') rev -= x.net; else if (ty === 'expense') exp += x.net }
        rows.push({ month: m, assets_count: vals.length, assets_book_value_cents: vals.reduce((s, v) => s + v.book_value_cents, 0),
          stock_movements: inv.listMovements(org, { from: m + '-01T00:00:00Z', to: mStr(i + 1) + '-01T00:00:00Z' }).length,
          tickets_created: tk.length, tickets_sla_met: met, sla_compliance_bp: tk.length ? rnd(met * 10000, tk.length) : null,
          worked_minutes: ws.reduce((s, h) => s + h.worked_minutes, 0), overtime_minutes: ws.reduce((s, h) => s + h.overtime_minutes, 0),
          revenue_cents: rev, expense_cents: exp, net_income_cents: rev - exp })
      }
      const sum = (k) => rows.reduce((s, r) => s + r[k], 0), last = rows[rows.length - 1]
      const totals = { assets_count: last.assets_count, assets_book_value_cents: last.assets_book_value_cents, stock_movements: sum('stock_movements'),
        tickets_created: sum('tickets_created'), tickets_sla_met: sum('tickets_sla_met'), sla_compliance_bp: sum('tickets_created') ? rnd(sum('tickets_sla_met') * 10000, sum('tickets_created')) : null,
        worked_minutes: sum('worked_minutes'), overtime_minutes: sum('overtime_minutes'), revenue_cents: sum('revenue_cents'), expense_cents: sum('expense_cents'), net_income_cents: sum('net_income_cents') }
      const line = (t, r) => [t, r.month ?? '', r.assets_count, money(r.assets_book_value_cents), r.stock_movements, r.tickets_created, r.tickets_sla_met, pct(r.sla_compliance_bp),
        hours(r.worked_minutes), hours(r.overtime_minutes), money(r.revenue_cents), money(r.expense_cents), money(r.net_income_cents)]
      return { rows, extra: { totals },
        csv: [['row_type', 'month', 'assets_count', 'assets_book_value', 'stock_movements', 'tickets_created', 'tickets_sla_met', 'sla_compliance_pct', 'worked_hours', 'overtime_hours', 'revenue', 'expense', 'net_income'], ...rows.map((r) => line('detail', r)), line('total', totals)] }
    },
  }

  // Exécute un rapport déjà validé en forme : résolution, contrôles métier, pagination, format.
  function execute(report, a, at) {
    const params = resolveParams(report, a, at)
    const b = builders[report](a.org, params, at)
    const head = { report, generated_at: at, params, format: a.format, row_count: b.rows.length }
    if (a.format === 'csv') return { ok: true, ...head, csv: csvText(b.csv) }
    let rows = b.rows, next = null
    if (!NO_PAGING.has(report)) {
      const off = a.cursor === null ? 0 : +a.cursor.slice(2)
      if (off > rows.length) fail('OUT_OF_RANGE')
      rows = b.rows.slice(off, off + a.limit)
      next = off + a.limit < b.rows.length ? `r:${off + a.limit}` : null
    }
    return { ok: true, ...head, rows, next_cursor: next, ...b.extra }
  }

  // ----- définitions, planification, historique -----
  function text(v) {
    if (typeof v !== 'string') BAD()
    const s = v.normalize('NFC').replace(/[\t\n\r ]+/g, ' ').replace(/^ | $/g, '')
    if (/[\u0000-\u001f\u007f]/.test(s)) BAD()
    const n = [...s].length; return n >= 1 && n <= 80 ? s : BAD()
  }
  function instant(v) {
    if (typeof v !== 'string') BAD()
    const m = /^(\d{4}-\d{2}-\d{2})T([01]\d|2[0-3]):([0-5]\d):([0-5]\d)Z$/.exec(v)
    return m && dayOf(m[1]) !== null && inYears(m[1]) ? v : BAD()
  }
  function schedule(v) {
    if (v === null) return null
    const s = parseFields(v, { every: [oneOf(['day', 'week', 'month']), true], start: [instant, true] })
    return s
  }
  function occurrence(s, k) {
    if (s.every === 'month') return addMonths(s.start.slice(0, 10), k) + s.start.slice(10)
    return dateOf(dayOf(s.start.slice(0, 10)) + k * (s.every === 'day' ? 1 : 7)) + s.start.slice(10)
  }
  // Plus petit k >= k0 tel que occurrence(k) > at (strict) ou >= at (large).
  function firstK(s, k0, at, strict) {
    let k = k0
    while (strict ? occurrence(s, k) <= at : occurrence(s, k) < at) k++
    return k
  }
  const defView = (d) => ({ definition_id: d.definition_id, report: d.report, title: d.title, params: d.params, version: d.version,
    schedule: d.schedule ? { every: d.schedule.every, start: d.schedule.start, next_run: occurrence(d.schedule, d.next_k) } : null,
    created_at: d.created_at, updated_at: d.updated_at, run_count: d.run_count, last_run_at: d.last_run_at })
  function record(o, d, at, extra) {
    o.run_seq++
    const run = { run_id: `RUN-${pad(o.run_seq, 6)}`, definition_id: d.definition_id, version: d.version, report: d.report, at, ...extra }
    o.runs.push(run)
    if (o.runs.length > 100) o.runs.shift()
    d.run_count++; d.last_run_at = at
    return run
  }
  const runView = (r) => ({ run_id: r.run_id, definition_id: r.definition_id, version: r.version, report: r.report, trigger: r.trigger,
    scheduled_for: r.scheduled_for, at: r.at, status: r.status, error: r.error, row_count: r.row_count })

  const operations = {}
  for (const r of REPORTS) operations[`reports.${r}`] = (args, req) => wrap(() => execute(r, parseReportArgs(r, args), req.at))

  operations['reports.save_definition'] = (args, req) => wrap(() => {
    const a = parseFields(args, { org: [re(RE_ORG), true], definition_id: [re(RE_DEF), true], report: [oneOf(REPORTS), true], params: [(v) => (isObj(v) ? v : BAD()), true],
      title: [text, false, null], schedule: [schedule, false, null], replace: [bool, false, false] })
    parseFields(a.params, SPECS[a.report])
    const o = orgOf(a.org, false), old = o.defs[a.definition_id]
    if (old && !a.replace) fail('ALREADY_EXISTS')
    if (!old && a.replace) fail('NOT_FOUND')
    if (!old && Object.keys(o.defs).length >= 50) fail('RESOURCE_EXHAUSTED')
    const oo = orgOf(a.org, true)
    const d = { definition_id: a.definition_id, report: a.report, title: a.title ?? a.definition_id, params: JSON.parse(JSON.stringify(a.params)),
      version: old ? old.version + 1 : 1, schedule: a.schedule, next_k: a.schedule ? firstK(a.schedule, 0, req.at, false) : null,
      created_at: old ? old.created_at : req.at, updated_at: req.at, run_count: old ? old.run_count : 0, last_run_at: old ? old.last_run_at : null }
    oo.defs[a.definition_id] = d
    ctx.touch()
    return { ok: true, definition: defView(d) }
  })

  operations['reports.list_definitions'] = (args) => wrap(() => {
    const a = parseFields(args, { org: [re(RE_ORG), true], report: [oneOf(REPORTS), false, null], scheduled: [bool, false, null], limit: [int(1, 100), false, 20], cursor: [re(RE_DEF), false, null] })
    const all = Object.values(orgOf(a.org, false).defs).filter((d) => (a.report === null || d.report === a.report) && (a.scheduled === null || (d.schedule !== null) === a.scheduled)
      && (a.cursor === null || d.definition_id > a.cursor)).sort((x, y) => cmp(x.definition_id, y.definition_id))
    const page = all.slice(0, a.limit)
    return { ok: true, definitions: page.map(defView), next_cursor: all.length > a.limit ? page[page.length - 1].definition_id : null }
  })

  operations['reports.run_saved'] = (args, req) => wrap(() => {
    const a = parseFields(args, { org: [re(RE_ORG), true], definition_id: [re(RE_DEF), true], format: PAGING.format,
      limit: [int(1, 100), false, null], cursor: [re(/^r:[1-9][0-9]{0,6}$/), false, null] })
    const o = orgOf(a.org, false), d = o.defs[a.definition_id] ?? fail('NOT_FOUND')
    const call = { ...d.params, org: a.org, format: a.format }
    if (a.limit !== null) call.limit = a.limit
    if (a.cursor !== null) call.cursor = a.cursor
    const res = execute(d.report, parseReportArgs(d.report, call), req.at)
    let runId = null
    if (a.cursor === null) {
      runId = record(o, d, req.at, { trigger: 'manual', scheduled_for: null, status: 'ok', error: null, row_count: res.row_count }).run_id
      ctx.touch()
    }
    return { ...res, definition_id: d.definition_id, version: d.version, run_id: runId }
  })

  operations['reports.run_due'] = (args, req) => wrap(() => {
    const a = parseFields(args, { org: [re(RE_ORG), true], max_runs: [int(1, 50), false, 50] })
    const o = orgOf(a.org, false), at = req.at
    const due = Object.values(o.defs).filter((d) => d.schedule && occurrence(d.schedule, d.next_k) <= at)
      .sort((x, y) => cmp(occurrence(x.schedule, x.next_k), occurrence(y.schedule, y.next_k)) || cmp(x.definition_id, y.definition_id))
      .slice(0, a.max_runs)
    const runs = []
    for (const d of due) {
      const nk = firstK(d.schedule, d.next_k, at, true)
      let status = 'ok', error = null, rows = null
      try { rows = execute(d.report, parseReportArgs(d.report, { ...d.params, org: a.org }), at).row_count } catch (e) { if (!(e instanceof Fail)) throw e; status = 'error'; error = e.code }
      const run = record(o, d, at, { trigger: 'schedule', scheduled_for: occurrence(d.schedule, nk - 1), status, error, row_count: rows })
      runs.push({ ...runView(run), skipped: nk - 1 - d.next_k })
      d.next_k = nk
    }
    if (runs.length) ctx.touch()
    const nexts = Object.values(o.defs).filter((d) => d.schedule).map((d) => occurrence(d.schedule, d.next_k)).sort(cmp)
    return { ok: true, runs, next_due: nexts.length ? nexts[0] : null }
  })

  operations['reports.history'] = (args) => wrap(() => {
    const a = parseFields(args, { org: [re(RE_ORG), true], definition_id: [re(RE_DEF), false, null], trigger: [oneOf(['manual', 'schedule']), false, null],
      status: [oneOf(['ok', 'error']), false, null], limit: [int(1, 100), false, 20], cursor: [re(RE_RUN), false, null] })
    const o = orgOf(a.org, false)
    if (a.definition_id !== null && !o.defs[a.definition_id]) fail('NOT_FOUND')
    const num = (id) => +RE_RUN.exec(id)[1]
    const all = o.runs.filter((r) => (a.definition_id === null || r.definition_id === a.definition_id) && (a.trigger === null || r.trigger === a.trigger)
      && (a.status === null || r.status === a.status) && (a.cursor === null || num(r.run_id) < num(a.cursor))).reverse()
    const page = all.slice(0, a.limit)
    return { ok: true, runs: page.map(runView), next_cursor: all.length > a.limit ? page[page.length - 1].run_id : null }
  })

  function wrap(fn) {
    try { return fn() } catch (e) { if (e instanceof Fail) return { ok: false, error: e.code }; throw e }
  }
  return { operations, snapshot: () => st }
}
