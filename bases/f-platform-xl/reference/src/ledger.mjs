// Module de fond `ledger` : plan de comptes, écritures en partie double, périodes, balance,
// grand livre, exports. Référence compacte, conforme à modules/ledger.md.
class Fail { constructor(code) { this.code = code } }
const fail = (code) => { throw new Fail(code) }
const bad = () => fail('INVALID_ARGUMENT')

const ORG_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/
const CODE_RE = /^[1-9][0-9]{2,7}$/
const ID_RE = /^[A-Za-z0-9_-]{1,40}$/
const TYPES = ['asset', 'liability', 'equity', 'revenue', 'expense']
const MAX_AMOUNT = 100000000000
const MAX_ACCOUNTS = 500
const MAX_EXPORT_LINES = 5000

function shape(args, required, optional = []) {
  if (args === null || typeof args !== 'object' || Array.isArray(args)) bad()
  for (const k of Object.keys(args)) if (!required.includes(k) && !optional.includes(k)) bad()
  for (const k of required) if (!Object.hasOwn(args, k)) bad()
}
const has = (a, k) => Object.hasOwn(a, k)
function str(v, re) { if (typeof v !== 'string' || !re.test(v)) bad(); return v }
function text(v, min, max) {
  if (typeof v !== 'string' || !v.isWellFormed()) bad()
  let s = v.replace(/^[ \t\n\r]+|[ \t\n\r]+$/g, '').normalize('NFC')
  if (/[\u0000-\u001f\u007f]/.test(s)) bad()
  const n = [...s].length
  if (n < min || n > max) bad()
  return s
}
function int(v, min, max) { if (typeof v !== 'number' || !Number.isInteger(v) || v < min || v > max) bad(); return v }
function bool(v) { if (typeof v !== 'boolean') bad(); return v }
function oneOf(v, values) { if (typeof v !== 'string' || !values.includes(v)) bad(); return v }
function date(v) {
  if (typeof v !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(v)) bad()
  const y = +v.slice(0, 4), m = +v.slice(5, 7), d = +v.slice(8, 10)
  if (y < 2000 || y > 2099 || m < 1 || m > 12 || d < 1 || d > daysIn(y, m)) bad()
  return v
}
function month(v) {
  if (typeof v !== 'string' || !/^\d{4}-\d{2}$/.test(v)) bad()
  const y = +v.slice(0, 4), m = +v.slice(5, 7)
  if (y < 2000 || y > 2099 || m < 1 || m > 12) bad()
  return v
}
const daysIn = (y, m) => [31, (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0 ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
const cmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0)
function prevMonth(p) { let y = +p.slice(0, 4), m = +p.slice(5, 7) - 1; if (m === 0) { y--; m = 12 } return `${String(y).padStart(4, '0')}-${String(m).padStart(2, '0')}` }
const monthIndex = (p) => +p.slice(0, 4) * 12 + (+p.slice(5, 7) - 1)

function lines(v) {
  if (!Array.isArray(v) || v.length < 2 || v.length > 50) bad()
  return v.map((l) => {
    shape(l, ['account', 'side', 'amount'], ['label'])
    return { account: str(l.account, CODE_RE), side: oneOf(l.side, ['debit', 'credit']), amount: int(l.amount, 1, MAX_AMOUNT), label: has(l, 'label') ? text(l.label, 0, 60) : '' }
  })
}
function limitArg(a, def, max) { return has(a, 'limit') ? int(a.limit, 1, max) : def }

export function createModule(ctx) {
  const state = ctx.state ?? { orgs: {} }
  const org = (id) => (state.orgs[id] ??= { accounts: {}, entries: {}, next_number: 1, closed_through: null })
  const peek = (id) => state.orgs[id] ?? { accounts: {}, entries: {}, next_number: 1, closed_through: null }
  const isClosed = (o, d) => o.closed_through !== null && d.slice(0, 7) <= o.closed_through
  const totals = (ls) => ls.reduce((t, l) => (t[l.side] += l.amount, t), { debit: 0, credit: 0 })
  const net = (l) => (l.side === 'debit' ? l.amount : -l.amount)
  const posted = (o) => Object.values(o.entries).filter((e) => e.status === 'posted')

  function accountView(o, a) {
    let balance = 0
    for (const e of posted(o)) for (const l of e.lines) if (l.account === a.code) balance += net(l)
    return { code: a.code, name: a.name, type: a.type, normal: a.normal, status: a.status, balance, created_at: a.created_at, updated_at: a.updated_at }
  }
  function entryView(e) {
    const t = totals(e.lines)
    return {
      entry_id: e.entry_id, status: e.status, number: e.number, date: e.date, period: e.date.slice(0, 7), memo: e.memo,
      lines: e.lines.map((l, i) => ({ line: i + 1, account: l.account, side: l.side, amount: l.amount, label: l.label })),
      debit_total: t.debit, credit_total: t.credit, balanced: t.debit === t.credit,
      created_at: e.created_at, updated_at: e.updated_at, posted_at: e.posted_at, reverses: e.reverses, reversed_by: e.reversed_by,
    }
  }
  function entrySummary(e) {
    const t = totals(e.lines)
    return { entry_id: e.entry_id, status: e.status, number: e.number, date: e.date, memo: e.memo, debit_total: t.debit, credit_total: t.credit, line_count: e.lines.length, reverses: e.reverses, reversed_by: e.reversed_by }
  }
  function checkLines(o, ls) {
    for (const l of ls) if (!o.accounts[l.account]) fail('NOT_FOUND')
  }
  const checkActive = (o, ls) => { for (const l of ls) if (o.accounts[l.account].status !== 'active') fail('FAILED_PRECONDITION') }
  const post = (o, e, at) => { e.status = 'posted'; e.number = o.next_number++; e.posted_at = at; e.updated_at = at }

  // Lignes passées d'un compte, triées (date, number, line).
  function accountLines(o, code) {
    const rows = []
    for (const e of posted(o)) e.lines.forEach((l, i) => { if (l.account === code) rows.push({ e, l, line: i + 1 }) })
    rows.sort((x, y) => cmp(x.e.date, y.e.date) || x.e.number - y.e.number || x.line - y.line)
    return rows
  }

  const ops = {
    'ledger.create_account'(a, req) {
      shape(a, ['org', 'code', 'name', 'type'])
      const orgId = str(a.org, ORG_RE), code = str(a.code, CODE_RE), name = text(a.name, 1, 80), type = oneOf(a.type, TYPES)
      const o = peek(orgId)
      if (o.accounts[code]) fail('ALREADY_EXISTS')
      if (Object.keys(o.accounts).length >= MAX_ACCOUNTS) fail('RESOURCE_EXHAUSTED')
      const acc = { code, name, type, normal: type === 'asset' || type === 'expense' ? 'debit' : 'credit', status: 'active', created_at: req.at, updated_at: req.at }
      org(orgId).accounts[code] = acc
      ctx.touch()
      return { ok: true, account: accountView(org(orgId), acc) }
    },
    'ledger.update_account'(a, req) {
      shape(a, ['org', 'code'], ['name', 'type', 'status'])
      const orgId = str(a.org, ORG_RE), code = str(a.code, CODE_RE)
      if (!has(a, 'name') && !has(a, 'type') && !has(a, 'status')) bad()
      const name = has(a, 'name') ? text(a.name, 1, 80) : undefined
      const type = has(a, 'type') ? oneOf(a.type, TYPES) : undefined
      const status = has(a, 'status') ? oneOf(a.status, ['active', 'archived']) : undefined
      const o = peek(orgId), acc = o.accounts[code]
      if (!acc) fail('NOT_FOUND')
      const used = (pred) => Object.values(o.entries).some((e) => pred(e) && e.lines.some((l) => l.account === code))
      if (type !== undefined && type !== acc.type && used(() => true)) fail('FAILED_PRECONDITION')
      if (status === 'archived' && acc.status === 'active') {
        if (used((e) => e.status === 'draft')) fail('FAILED_PRECONDITION')
        if (accountView(o, acc).balance !== 0) fail('FAILED_PRECONDITION')
      }
      let changed = false
      if (name !== undefined && name !== acc.name) { acc.name = name; changed = true }
      if (type !== undefined && type !== acc.type) { acc.type = type; acc.normal = type === 'asset' || type === 'expense' ? 'debit' : 'credit'; changed = true }
      if (status !== undefined && status !== acc.status) { acc.status = status; changed = true }
      if (changed) { acc.updated_at = req.at; ctx.touch() }
      return { ok: true, changed, account: accountView(o, acc) }
    },
    'ledger.list_accounts'(a) {
      shape(a, ['org'], ['type', 'status'])
      const orgId = str(a.org, ORG_RE)
      const type = has(a, 'type') ? oneOf(a.type, TYPES) : null
      const status = has(a, 'status') ? oneOf(a.status, ['active', 'archived', 'all']) : 'all'
      const o = peek(orgId)
      const accounts = Object.values(o.accounts)
        .filter((x) => (type === null || x.type === type) && (status === 'all' || x.status === status))
        .sort((x, y) => cmp(x.code, y.code)).map((x) => accountView(o, x))
      return { ok: true, accounts }
    },
    'ledger.create_entry'(a, req) {
      shape(a, ['org', 'entry_id', 'date', 'lines'], ['memo', 'post'])
      const orgId = str(a.org, ORG_RE), id = str(a.entry_id, ID_RE), d = date(a.date)
      const ls = lines(a.lines)
      const memo = has(a, 'memo') ? text(a.memo, 0, 140) : ''
      const doPost = has(a, 'post') ? bool(a.post) : false
      const o = peek(orgId)
      if (o.entries[id]) fail('ALREADY_EXISTS')
      checkLines(o, ls)
      if (isClosed(o, d)) fail('FAILED_PRECONDITION')
      checkActive(o, ls)
      if (doPost) { const t = totals(ls); if (t.debit !== t.credit) fail('FAILED_PRECONDITION') }
      const oo = org(orgId)
      const e = { entry_id: id, status: 'draft', number: null, date: d, memo, lines: ls, created_at: req.at, updated_at: req.at, posted_at: null, reverses: null, reversed_by: null }
      oo.entries[id] = e
      if (doPost) post(oo, e, req.at)
      ctx.touch()
      return { ok: true, entry: entryView(e) }
    },
    'ledger.update_entry'(a, req) {
      shape(a, ['org', 'entry_id'], ['date', 'memo', 'lines'])
      const orgId = str(a.org, ORG_RE), id = str(a.entry_id, ID_RE)
      if (!has(a, 'date') && !has(a, 'memo') && !has(a, 'lines')) bad()
      const d = has(a, 'date') ? date(a.date) : undefined
      const memo = has(a, 'memo') ? text(a.memo, 0, 140) : undefined
      const ls = has(a, 'lines') ? lines(a.lines) : undefined
      const o = peek(orgId), e = o.entries[id]
      if (!e) fail('NOT_FOUND')
      if (e.status !== 'draft') fail('FAILED_PRECONDITION')
      if (ls) checkLines(o, ls)
      if (d !== undefined && isClosed(o, d)) fail('FAILED_PRECONDITION')
      if (ls) checkActive(o, ls)
      if (d !== undefined) e.date = d
      if (memo !== undefined) e.memo = memo
      if (ls) e.lines = ls
      e.updated_at = req.at
      ctx.touch()
      return { ok: true, entry: entryView(e) }
    },
    'ledger.post_entry'(a, req) {
      shape(a, ['org', 'entry_id'])
      const orgId = str(a.org, ORG_RE), id = str(a.entry_id, ID_RE)
      const o = peek(orgId), e = o.entries[id]
      if (!e) fail('NOT_FOUND')
      if (e.status !== 'draft') fail('CONFLICT')
      const t = totals(e.lines)
      if (t.debit !== t.credit) fail('FAILED_PRECONDITION')
      post(o, e, req.at)
      ctx.touch()
      return { ok: true, entry: entryView(e) }
    },
    'ledger.delete_entry'(a) {
      shape(a, ['org', 'entry_id'])
      const orgId = str(a.org, ORG_RE), id = str(a.entry_id, ID_RE)
      const o = peek(orgId), e = o.entries[id]
      if (!e) fail('NOT_FOUND')
      if (e.status !== 'draft') fail('FAILED_PRECONDITION')
      delete o.entries[id]
      ctx.touch()
      return { ok: true, entry_id: id, deleted: true }
    },
    'ledger.reverse_entry'(a, req) {
      shape(a, ['org', 'entry_id', 'reversal_id'], ['date', 'memo'])
      const orgId = str(a.org, ORG_RE), id = str(a.entry_id, ID_RE), rid = str(a.reversal_id, ID_RE)
      const d = has(a, 'date') ? date(a.date) : req.at.slice(0, 10)
      const memo = has(a, 'memo') ? text(a.memo, 0, 140) : `Extourne de ${id}`
      const o = peek(orgId), e = o.entries[id]
      if (!e) fail('NOT_FOUND')
      if (o.entries[rid]) fail('ALREADY_EXISTS')
      if (e.status !== 'posted') fail('FAILED_PRECONDITION')
      if (e.reverses !== null) fail('FAILED_PRECONDITION')
      if (e.reversed_by !== null) fail('CONFLICT')
      if (d < e.date) fail('OUT_OF_RANGE')
      if (isClosed(o, d)) fail('FAILED_PRECONDITION')
      checkActive(o, e.lines)
      const r = {
        entry_id: rid, status: 'draft', number: null, date: d, memo,
        lines: e.lines.map((l) => ({ account: l.account, side: l.side === 'debit' ? 'credit' : 'debit', amount: l.amount, label: l.label })),
        created_at: req.at, updated_at: req.at, posted_at: null, reverses: id, reversed_by: null,
      }
      o.entries[rid] = r
      post(o, r, req.at)
      e.reversed_by = rid
      e.updated_at = req.at
      ctx.touch()
      return { ok: true, entry: entryView(r), original: entrySummary(e) }
    },
    'ledger.get_entry'(a) {
      shape(a, ['org', 'entry_id'])
      const orgId = str(a.org, ORG_RE), id = str(a.entry_id, ID_RE)
      const e = peek(orgId).entries[id]
      if (!e) fail('NOT_FOUND')
      return { ok: true, entry: entryView(e) }
    },
    'ledger.list_entries'(a) {
      shape(a, ['org'], ['status', 'from', 'to', 'account', 'limit', 'cursor'])
      const orgId = str(a.org, ORG_RE)
      const status = has(a, 'status') ? oneOf(a.status, ['draft', 'posted']) : null
      const from = has(a, 'from') ? date(a.from) : null
      const to = has(a, 'to') ? date(a.to) : null
      const account = has(a, 'account') ? str(a.account, CODE_RE) : null
      const limit = limitArg(a, 20, 100)
      let cur = null
      if (has(a, 'cursor')) {
        const m = typeof a.cursor === 'string' && /^(\d{4}-\d{2}-\d{2})~([A-Za-z0-9_-]{1,40})$/.exec(a.cursor)
        if (!m) bad()
        date(m[1])
        cur = [m[1], m[2]]
      }
      if (from !== null && to !== null && from > to) fail('OUT_OF_RANGE')
      const all = Object.values(peek(orgId).entries)
        .filter((e) => (status === null || e.status === status) && (from === null || e.date >= from) && (to === null || e.date <= to) && (account === null || e.lines.some((l) => l.account === account)))
        .sort((x, y) => cmp(x.date, y.date) || cmp(x.entry_id, y.entry_id))
      const rest = cur ? all.filter((e) => cmp(e.date, cur[0]) > 0 || (e.date === cur[0] && cmp(e.entry_id, cur[1]) > 0)) : all
      const page = rest.slice(0, limit)
      const last = page[page.length - 1]
      return { ok: true, entries: page.map(entrySummary), next_cursor: rest.length > limit ? `${last.date}~${last.entry_id}` : null }
    },
    'ledger.close_period'(a, req) {
      shape(a, ['org', 'period'])
      const orgId = str(a.org, ORG_RE), p = month(a.period)
      const o = peek(orgId)
      if (o.closed_through !== null && p <= o.closed_through) fail('CONFLICT')
      if (p >= req.at.slice(0, 7)) fail('FAILED_PRECONDITION')
      if (Object.values(o.entries).some((e) => e.status === 'draft' && e.date.slice(0, 7) <= p)) fail('FAILED_PRECONDITION')
      const prev = o.closed_through
      const count = posted(o).filter((e) => e.date.slice(0, 7) <= p && (prev === null || e.date.slice(0, 7) > prev)).length
      org(orgId).closed_through = p
      ctx.touch()
      return { ok: true, closed_through: p, previously_closed_through: prev, posted_entries: count }
    },
    'ledger.reopen_period'(a) {
      shape(a, ['org', 'period'])
      const orgId = str(a.org, ORG_RE), p = month(a.period)
      const o = peek(orgId)
      if (o.closed_through !== p) fail('FAILED_PRECONDITION')
      o.closed_through = prevMonth(p)
      ctx.touch()
      return { ok: true, reopened: p, closed_through: o.closed_through }
    },
    'ledger.trial_balance'(a) {
      shape(a, ['org', 'from', 'to'], ['include_zero'])
      const orgId = str(a.org, ORG_RE), from = month(a.from), to = month(a.to)
      const includeZero = has(a, 'include_zero') ? bool(a.include_zero) : false
      if (from > to || monthIndex(to) - monthIndex(from) >= 24) fail('OUT_OF_RANGE')
      const o = peek(orgId)
      const acc = {}
      for (const code of Object.keys(o.accounts)) acc[code] = { opening: 0, debit: 0, credit: 0 }
      for (const e of posted(o)) {
        const p = e.date.slice(0, 7)
        if (p > to) continue
        for (const l of e.lines) {
          const r = acc[l.account]
          if (p < from) r.opening += net(l)
          else r[l.side] += l.amount
        }
      }
      const rows = []
      const byType = Object.fromEntries(TYPES.map((t) => [t, { type: t, opening: 0, debit: 0, credit: 0, closing: 0 }]))
      const tot = { opening_debit: 0, opening_credit: 0, debit: 0, credit: 0, closing_debit: 0, closing_credit: 0 }
      let netIncome = 0
      for (const code of Object.keys(acc).sort(cmp)) {
        const r = acc[code], x = o.accounts[code]
        const closing = r.opening + r.debit - r.credit
        const bt = byType[x.type]
        bt.opening += r.opening; bt.debit += r.debit; bt.credit += r.credit; bt.closing += closing
        tot.opening_debit += Math.max(r.opening, 0); tot.opening_credit += Math.max(-r.opening, 0)
        tot.debit += r.debit; tot.credit += r.credit
        tot.closing_debit += Math.max(closing, 0); tot.closing_credit += Math.max(-closing, 0)
        if (x.type === 'revenue' || x.type === 'expense') netIncome += r.credit - r.debit
        if (includeZero || r.opening !== 0 || r.debit !== 0 || r.credit !== 0) rows.push({ account: code, name: x.name, type: x.type, opening: r.opening, debit: r.debit, credit: r.credit, closing })
      }
      return { ok: true, from, to, rows, by_type: TYPES.map((t) => byType[t]), totals: tot, net_income: netIncome }
    },
    'ledger.account_ledger'(a) {
      shape(a, ['org', 'account', 'from', 'to'], ['limit', 'cursor'])
      const orgId = str(a.org, ORG_RE), code = str(a.account, CODE_RE), from = date(a.from), to = date(a.to)
      const limit = limitArg(a, 50, 200)
      let cur = null
      if (has(a, 'cursor')) {
        const m = typeof a.cursor === 'string' && /^(\d{4}-\d{2}-\d{2})~([1-9][0-9]{0,8})~([1-9][0-9]?)$/.exec(a.cursor)
        if (!m) bad()
        date(m[1])
        cur = [m[1], +m[2], +m[3]]
      }
      const o = peek(orgId)
      if (!o.accounts[code]) fail('NOT_FOUND')
      if (from > to) fail('OUT_OF_RANGE')
      let balance = 0, td = 0, tc = 0
      const rows = []
      for (const { e, l, line } of accountLines(o, code)) {
        if (e.date < from) { balance += net(l); continue }
        if (e.date > to) break
        balance += net(l)
        if (l.side === 'debit') td += l.amount; else tc += l.amount
        rows.push({ date: e.date, entry_id: e.entry_id, number: e.number, line, memo: e.memo, label: l.label, debit: l.side === 'debit' ? l.amount : 0, credit: l.side === 'credit' ? l.amount : 0, balance })
      }
      const opening = balance - td + tc
      const rest = cur ? rows.filter((r) => cmp(r.date, cur[0]) > 0 || (r.date === cur[0] && (r.number > cur[1] || (r.number === cur[1] && r.line > cur[2])))) : rows
      const page = rest.slice(0, limit)
      const last = page[page.length - 1]
      return { ok: true, account: code, from, to, opening, total_debit: td, total_credit: tc, closing: balance, rows: page, next_cursor: rest.length > limit ? `${last.date}~${last.number}~${last.line}` : null }
    },
    'ledger.export'(a) {
      shape(a, ['org', 'format', 'from', 'to'])
      const orgId = str(a.org, ORG_RE), format = oneOf(a.format, ['csv', 'fixed', 'json']), from = date(a.from), to = date(a.to)
      if (from > to) fail('OUT_OF_RANGE')
      const entries = posted(peek(orgId)).filter((e) => e.date >= from && e.date <= to).sort((x, y) => cmp(x.date, y.date) || x.number - y.number)
      const lineCount = entries.reduce((n, e) => n + e.lines.length, 0)
      if (lineCount > MAX_EXPORT_LINES) fail('RESOURCE_EXHAUSTED')
      let debit = 0, credit = 0
      for (const e of entries) { const t = totals(e.lines); debit += t.debit; credit += t.credit }
      let content
      if (format === 'csv') content = toCsv(entries)
      else if (format === 'fixed') content = toFixed(entries, lineCount, debit, credit)
      else content = JSON.stringify({
        org: orgId, from, to,
        entries: entries.map((e) => ({ number: e.number, date: e.date, entry_id: e.entry_id, memo: e.memo, reverses: e.reverses, lines: e.lines.map((l, i) => ({ line: i + 1, account: l.account, side: l.side, amount: l.amount, label: l.label })) })),
        totals: { entries: entries.length, lines: lineCount, debit, credit },
      })
      return { ok: true, format, entry_count: entries.length, line_count: lineCount, debit_total: debit, credit_total: credit, content }
    },
    'ledger.status'(a) {
      shape(a, ['org'])
      const orgId = str(a.org, ORG_RE), o = peek(orgId)
      const accs = Object.values(o.accounts), ents = Object.values(o.entries)
      return {
        ok: true, org: orgId, closed_through: o.closed_through,
        accounts: { active: accs.filter((x) => x.status === 'active').length, archived: accs.filter((x) => x.status === 'archived').length },
        entries: { draft: ents.filter((e) => e.status === 'draft').length, posted: ents.filter((e) => e.status === 'posted').length },
        next_number: o.next_number,
      }
    },
  }

  const operations = {}
  for (const [name, fn] of Object.entries(ops)) {
    operations[name] = (args, req) => {
      try { return fn(args, req) } catch (e) { if (e instanceof Fail) return { ok: false, error: e.code }; throw e }
    }
  }

  // Lectures pour d'autres modules (reports). Aucune n'écrit ; aucune ne valide au-delà du documenté.
  const api = {
    closedThrough: (orgId) => peek(orgId).closed_through,
    accounts: (orgId) => Object.values(peek(orgId).accounts).sort((x, y) => cmp(x.code, y.code))
      .map((x) => ({ code: x.code, name: x.name, type: x.type, normal: x.normal, status: x.status })),
    balanceAt(orgId, code, d) {
      let b = 0
      for (const e of posted(peek(orgId))) if (e.date <= d) for (const l of e.lines) if (l.account === code) b += net(l)
      return b
    },
    periodBalances(orgId, from, to) {
      const m = new Map()
      for (const e of posted(peek(orgId))) {
        const p = e.date.slice(0, 7)
        if (p < from || p > to) continue
        for (const l of e.lines) {
          const k = l.account + '|' + p
          const r = m.get(k) ?? { account: l.account, period: p, debit: 0, credit: 0, net: 0 }
          r[l.side] += l.amount; r.net += net(l)
          m.set(k, r)
        }
      }
      return [...m.values()].sort((x, y) => cmp(x.account, y.account) || cmp(x.period, y.period))
    },
    postedLines(orgId, from, to) {
      const out = []
      for (const e of posted(peek(orgId)).filter((e) => e.date >= from && e.date <= to).sort((x, y) => cmp(x.date, y.date) || x.number - y.number))
        e.lines.forEach((l, i) => out.push({ date: e.date, number: e.number, entry_id: e.entry_id, line: i + 1, account: l.account, side: l.side, amount: l.amount }))
      return out
    },
  }
  return { operations, snapshot: () => state, api }
}

const money = (c) => `${Math.floor(c / 100)}.${String(c % 100).padStart(2, '0')}`
const csvField = (s) => (/[",]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s)
function toCsv(entries) {
  let out = 'number,date,entry_id,memo,line,account,label,debit,credit\r\n'
  for (const e of entries) e.lines.forEach((l, i) => {
    out += [String(e.number), e.date, e.entry_id, csvField(e.memo), String(i + 1), l.account, csvField(l.label), l.side === 'debit' ? money(l.amount) : '', l.side === 'credit' ? money(l.amount) : ''].join(',') + '\r\n'
  })
  return out
}
const zp = (n, w) => String(n).padStart(w, '0')
function fit(s, w) { const cps = [...s]; return cps.length >= w ? cps.slice(0, w).join('') : s + ' '.repeat(w - cps.length) }
function toFixed(entries, lineCount, debit, credit) {
  let out = ''
  for (const e of entries) e.lines.forEach((l, i) => {
    out += 'L' + zp(e.number, 8) + e.date.replace(/-/g, '') + fit(e.entry_id, 40) + zp(i + 1, 3) + fit(l.account, 8) + (l.side === 'debit' ? 'D' : 'C') + zp(l.amount, 15) + fit(e.memo, 40) + fit(l.label, 30) + '\n'
  })
  out += fit('T' + zp(entries.length, 8) + zp(lineCount, 8) + zp(debit, 15) + zp(credit, 15), 154) + '\n'
  return out
}
