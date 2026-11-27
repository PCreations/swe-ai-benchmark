// Module de fond `imports` — référence compacte (voir modules/imports.md). Dépend d'`inventory`.
const BAD = 'INVALID_ARGUMENT'
class Fail extends Error { constructor(code) { super(code); this.code = code } }
const fail = (code) => { throw new Fail(code) }

const ID_RE = /^[A-Za-z0-9_-]{1,32}$/
const MAX_CHARS = 200_000
const MAX_RECORDS = 5_000
const MAX_MAPPINGS = 50
const METHODS = ['linear', 'declining', 'none']
const KINDS = ['receipt', 'issue', 'transfer', 'adjustment']
const STATUSES = ['uploaded', 'failed', 'validated', 'rejected', 'applied', 'cancelled']
const DELIMS = [',', ';', '\t']

// Champs importables par cible : [nom, type, requis, champ inventory]
const TARGETS = {
  categories: [['category_id', 'text', true], ['name', 'text', true], ['parent_id', 'text', false], ['method', METHODS, false], ['useful_life_months', 'int', false]],
  items: [['item_id', 'text', true], ['name', 'text', true], ['category_id', 'text', true], ['cost', 'money', true, 'cost_cents'], ['salvage', 'money', false, 'salvage_cents'],
    ['in_service_date', 'date', true], ['method', METHODS, false], ['useful_life_months', 'int', false], ['quantity', 'int', false], ['location', 'text', true], ['serial', 'text', false]],
  movements: [['item_id', 'text', true], ['kind', KINDS, true], ['quantity', 'int', true], ['location', 'text', true], ['to_location', 'text', false], ['note', 'text', false]],
}

function shape(a, allowed, required) {
  if (a === null || typeof a !== 'object' || Array.isArray(a)) fail(BAD)
  for (const k of Object.keys(a)) if (!allowed.includes(k)) fail(BAD)
  for (const k of required) if (a[k] === undefined) fail(BAD)
}
const vId = (v) => (typeof v === 'string' && ID_RE.test(v) ? v : fail(BAD))
const vInt = (v, min, max) => (Number.isInteger(v) && v >= min && v <= max ? v : fail(BAD))
const vEnum = (v, vals) => (typeof v === 'string' && vals.includes(v) ? v : fail(BAD))
const vBool = (v) => (typeof v === 'boolean' ? v : fail(BAD))
const trim = (s) => s.replace(/^[ \t]+|[ \t]+$/g, '')
const lowerAscii = (s) => s.replace(/[A-Z]/g, (c) => c.toLowerCase())
const cmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0)

// ---- conversion des cellules ----
const dim = (y, m) => [31, (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0 ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
function convert(type, t, opts) {
  if (type === 'text') return { value: t }
  if (Array.isArray(type)) { const v = lowerAscii(t); return type.includes(v) ? { value: v } : { error: 'invalid_enum' } }
  if (type === 'int') return /^[0-9]{1,9}$/.test(t) ? { value: Number(t) } : { error: 'invalid_integer' }
  if (type === 'date') {
    let y, m, d
    let r = opts.date_format === 'iso' ? /^(\d{4})-(\d{2})-(\d{2})$/.exec(t) : /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(t)
    if (!r) return { error: 'invalid_date' }
    if (opts.date_format === 'iso') [y, m, d] = [+r[1], +r[2], +r[3]]; else [d, m, y] = [+r[1], +r[2], +r[3]]
    if (y < 2000 || y > 2099 || m < 1 || m > 12 || d < 1 || d > dim(y, m)) return { error: 'invalid_date' }
    return { value: `${String(y).padStart(4, '0')}-${String(m).padStart(2, '0')}-${String(d).padStart(2, '0')}` }
  }
  // money
  const D = opts.decimal_separator, other = D === '.' ? ',' : '.'
  const esc = (c) => c.replace(/[.]/g, '\\.')
  const frac = `(?:${esc(D)}([0-9]{1,2}))?$`
  let r = new RegExp(`^([0-9]{1,12})${frac}`).exec(t)
  let int = r ? r[1] : null
  if (!r) {
    for (const g of [' ', ' ', ' ', other]) {
      r = new RegExp(`^([0-9]{1,3}(?:${esc(g)}[0-9]{3}){1,3})${frac}`).exec(t)
      if (r) { int = r[1].split(g).join(''); break }
    }
  }
  if (!r) return { error: 'invalid_money' }
  const f = r[2] === undefined ? 0 : r[2].length === 1 ? Number(r[2]) * 10 : Number(r[2])
  return { value: Number(int) * 100 + f }
}

// ---- lecture CSV (RFC 4180 étendue) ----
function detectDelimiter(text) {
  let i = 0
  while (i < text.length && (text[i] === '\r' || text[i] === '\n')) i++
  const n = { ',': 0, ';': 0, '\t': 0 }
  let q = false
  for (; i < text.length; i++) {
    const c = text[i]
    if (c === '"') q = !q
    else if (!q && (c === '\r' || c === '\n')) break
    else if (!q && c in n) n[c]++
  }
  let best = ','
  for (const d of DELIMS) if (n[d] > n[best]) best = d
  return best
}
function parseCsv(text, delim) {
  const recs = []
  let i = 0, line = 1
  const N = text.length
  const eol = () => { if (text[i] === '\r' && text[i + 1] === '\n') i += 2; else i += 1; line += 1 }
  while (i < N) {
    if (text[i] === '\r' || text[i] === '\n') { eol(); continue }
    const start = line, fields = []
    for (;;) {
      let v = ''
      if (text[i] === '"') {
        const fline = line
        i++
        for (;;) {
          if (i >= N) return { error: { reason: 'unterminated_quote', line: fline } }
          const c = text[i]
          if (c === '"') { if (text[i + 1] === '"') { v += '"'; i += 2 } else { i++; break } }
          else if (c === '\r' || c === '\n') { const s = i; eol(); v += text.slice(s, i) }
          else { v += c; i++ }
        }
        if (i < N && text[i] !== delim && text[i] !== '\r' && text[i] !== '\n') return { error: { reason: 'invalid_quote', line } }
      } else {
        while (i < N && text[i] !== delim && text[i] !== '\r' && text[i] !== '\n') {
          if (text[i] === '"') return { error: { reason: 'invalid_quote', line } }
          v += text[i]; i++
        }
      }
      fields.push(v)
      if (i < N && text[i] === delim) { i++; continue }
      if (i < N) eol()
      break
    }
    recs.push({ line: start, fields })
  }
  return { recs }
}

export function createModule(ctx) {
  const state = ctx.state ?? { orgs: {} }
  const orgOf = (org, create) => {
    if (!state.orgs[org] && create) state.orgs[org] = { mappings: {}, imports: {} }
    return state.orgs[org] ?? { mappings: {}, imports: {} }
  }
  const inv = () => ctx.module('inventory').api

  const mappingView = (m) => ({ mapping_id: m.mapping_id, target: m.target, columns: m.columns.map((c) => ({ ...c })),
    defaults: m.defaults.map((d) => ({ field: d.field, value: d.value })), decimal_separator: m.decimal_separator, date_format: m.date_format, created_at: m.created_at })
  const summary = (r) => r && { kind: r.kind, mode: r.mode, records: r.records, valid: r.valid, invalid: r.invalid, applied: r.applied, error_count: r.errors.length }
  const importView = (im) => ({ import_id: im.import_id, target: im.target, status: im.status, delimiter: im.delimiter, has_header: im.has_header,
    columns: im.header ? [...im.header] : null, column_count: im.column_count, records: im.records.length, created_at: im.created_at,
    mapping_id: im.mapping_id, report: summary(im.report), parse_error: im.parse_error ? { ...im.parse_error } : null })

  function resolve(im, m) {
    const keys = im.header ? im.header.map(lowerAscii) : null
    const idx = []
    for (const c of m.columns) {
      const pos = /^#([1-9][0-9]{0,2})$/.exec(c.source)
      let k = -1
      if (pos) k = Number(pos[1]) - 1 < im.column_count ? Number(pos[1]) - 1 : -1
      else if (keys) k = keys.indexOf(lowerAscii(c.source))
      if (k < 0) return null
      idx.push(k)
    }
    return idx
  }

  function run(org, im, m, idx, at) {
    const spec = TARGETS[m.target]
    const call = m.target === 'categories' ? inv().createCategory : m.target === 'items' ? inv().createItem : inv().recordMovement
    const errors = []
    let valid = 0, invalid = 0
    for (let r = 0; r < im.records.length; r++) {
      const rec = im.records[r], number = r + 1
      const errs = []
      const E = (column, field, code, value) => errs.push({ record: number, line: rec.line, column, field, code, value })
      if (rec.fields.length !== im.column_count) {
        E(null, null, 'column_count', String(rec.fields.length))
      } else {
        const vals = {}, bad = new Set()
        m.columns.forEach((c, j) => {
          const t = trim(rec.fields[idx[j]])
          if (t === '') return
          const type = spec.find((f) => f[0] === c.field)[1]
          const cv = convert(type, t, m)
          if (cv.error) { E(c.source, c.field, cv.error, t); bad.add(c.field) } else vals[c.field] = cv.value
        })
        for (const d of m.defaults) if (vals[d.field] === undefined && !bad.has(d.field)) vals[d.field] = d.converted
        for (const [f, , req] of spec) {
          if (req && vals[f] === undefined && !bad.has(f)) {
            const c = m.columns.find((x) => x.field === f)
            E(c ? c.source : null, f, 'missing_value', null)
          }
        }
        if (errs.length === 0) {
          const args = { org }
          for (const [f, , , invName] of spec) if (vals[f] !== undefined) args[invName ?? f] = vals[f]
          const res = call(args, at)
          if (!res.ok) E(null, null, `inventory:${res.error}`, null)
        }
      }
      if (errs.length) { invalid++; errors.push(...errs) } else valid++
    }
    return { records: im.records.length, valid, invalid, errors }
  }

  const ops = {
    'imports.create_mapping'(a, req) {
      shape(a, ['org', 'mapping_id', 'target', 'columns', 'defaults', 'decimal_separator', 'date_format'], ['org', 'mapping_id', 'target', 'columns'])
      const org = vId(a.org), id = vId(a.mapping_id), target = vEnum(a.target, Object.keys(TARGETS))
      const spec = TARGETS[target]
      const opts = { decimal_separator: a.decimal_separator === undefined ? '.' : vEnum(a.decimal_separator, ['.', ',']),
        date_format: a.date_format === undefined ? 'iso' : vEnum(a.date_format, ['iso', 'dmy']) }
      if (!Array.isArray(a.columns) || a.columns.length < 1 || a.columns.length > 30) fail(BAD)
      const columns = a.columns.map((c) => {
        shape(c, ['source', 'field'], ['source', 'field'])
        if (typeof c.source !== 'string') fail(BAD)
        const source = trim(c.source).normalize('NFC')
        if ([...source].length < 1 || [...source].length > 64) fail(BAD)
        if (source[0] === '#' && !/^#[1-9][0-9]{0,2}$/.test(source)) fail(BAD)
        const field = vEnum(c.field, spec.map((f) => f[0]))
        return { source, field }
      })
      if (new Set(columns.map((c) => c.field)).size !== columns.length) fail(BAD)
      const dl = a.defaults === undefined ? [] : a.defaults
      if (!Array.isArray(dl) || dl.length > 30) fail(BAD)
      const defaults = dl.map((d) => {
        shape(d, ['field', 'value'], ['field', 'value'])
        const field = vEnum(d.field, spec.map((f) => f[0]))
        if (typeof d.value !== 'string') fail(BAD)
        const value = trim(d.value)
        if (value === '') fail(BAD)
        const cv = convert(spec.find((f) => f[0] === field)[1], value, opts)
        if (cv.error) fail(BAD)
        return { field, value, converted: cv.value }
      })
      if (new Set(defaults.map((d) => d.field)).size !== defaults.length) fail(BAD)
      const o = orgOf(org, false)
      if (o.mappings[id]) fail('ALREADY_EXISTS')
      for (const [f, , req] of spec) if (req && !columns.some((c) => c.field === f) && !defaults.some((d) => d.field === f)) fail('FAILED_PRECONDITION')
      if (Object.keys(o.mappings).length >= MAX_MAPPINGS) fail('RESOURCE_EXHAUSTED')
      const m = { mapping_id: id, target, columns, defaults, ...opts, created_at: req.at }
      orgOf(org, true).mappings[id] = m
      ctx.touch()
      return { ok: true, mapping: mappingView(m) }
    },

    'imports.get_mapping'(a) {
      shape(a, ['org', 'mapping_id'], ['org', 'mapping_id'])
      const m = orgOf(vId(a.org), false).mappings[vId(a.mapping_id)] ?? fail('NOT_FOUND')
      return { ok: true, mapping: mappingView(m) }
    },

    'imports.list_mappings'(a) {
      shape(a, ['org', 'target'], ['org'])
      const org = vId(a.org), target = a.target === undefined ? undefined : vEnum(a.target, Object.keys(TARGETS))
      const list = Object.values(orgOf(org, false).mappings).filter((m) => !target || m.target === target).sort((x, y) => cmp(x.mapping_id, y.mapping_id))
      return { ok: true, mappings: list.map(mappingView) }
    },

    'imports.delete_mapping'(a) {
      shape(a, ['org', 'mapping_id'], ['org', 'mapping_id'])
      const org = vId(a.org), id = vId(a.mapping_id)
      const o = orgOf(org, false)
      if (!o.mappings[id]) fail('NOT_FOUND')
      if (Object.values(o.imports).some((im) => im.status === 'validated' && im.mapping_id === id)) fail('CONFLICT')
      delete o.mappings[id]
      ctx.touch()
      return { ok: true, mapping_id: id, deleted: true }
    },

    'imports.upload'(a, req) {
      shape(a, ['org', 'import_id', 'target', 'content', 'delimiter', 'has_header'], ['org', 'import_id', 'target', 'content'])
      const org = vId(a.org), id = vId(a.import_id), target = vEnum(a.target, Object.keys(TARGETS))
      if (typeof a.content !== 'string') fail(BAD)
      const delimArg = a.delimiter === undefined ? 'auto' : vEnum(a.delimiter, ['auto', ...DELIMS])
      const hasHeader = a.has_header === undefined ? true : vBool(a.has_header)
      const o = orgOf(org, false)
      if (o.imports[id]) fail('ALREADY_EXISTS')
      if ([...a.content].length > MAX_CHARS) fail('RESOURCE_EXHAUSTED')
      const text = a.content[0] === '﻿' ? a.content.slice(1) : a.content
      const delimiter = delimArg === 'auto' ? detectDelimiter(text) : delimArg
      const im = { import_id: id, target, status: 'uploaded', delimiter, has_header: hasHeader, header: null, column_count: 0, records: [],
        created_at: req.at, mapping_id: null, report: null, parse_error: null }
      const p = parseCsv(text, delimiter)
      let error = p.error
      if (!error && p.recs.length === 0) error = { reason: 'empty_file', line: 1 }
      if (!error) {
        let recs = p.recs
        if (hasHeader) {
          const h = recs[0]
          const names = h.fields.map((f) => trim(f).normalize('NFC'))
          if (names.some((n) => n === '')) error = { reason: 'empty_header', line: h.line }
          else if (new Set(names.map(lowerAscii)).size !== names.length) error = { reason: 'duplicate_header', line: h.line }
          else { im.header = names; im.column_count = names.length; recs = recs.slice(1) }
        } else im.column_count = recs[0].fields.length
        if (!error) {
          if (recs.length > MAX_RECORDS) fail('RESOURCE_EXHAUSTED')
          im.records = recs
        }
      }
      if (error) { im.status = 'failed'; im.parse_error = error; im.header = null; im.column_count = 0; im.records = [] }
      orgOf(org, true).imports[id] = im
      ctx.touch()
      return { ok: true, import: importView(im) }
    },

    'imports.get_import'(a) {
      shape(a, ['org', 'import_id'], ['org', 'import_id'])
      const im = orgOf(vId(a.org), false).imports[vId(a.import_id)] ?? fail('NOT_FOUND')
      return { ok: true, import: importView(im) }
    },

    'imports.list_imports'(a) {
      shape(a, ['org', 'status', 'target', 'limit', 'cursor'], ['org'])
      const org = vId(a.org)
      const status = a.status === undefined ? undefined : vEnum(a.status, STATUSES)
      const target = a.target === undefined ? undefined : vEnum(a.target, Object.keys(TARGETS))
      const limit = a.limit === undefined ? 20 : vInt(a.limit, 1, 100)
      const cursor = a.cursor === undefined ? undefined : vId(a.cursor)
      const rest = Object.values(orgOf(org, false).imports).filter((im) => (!status || im.status === status) && (!target || im.target === target) && (cursor === undefined || im.import_id > cursor))
        .sort((x, y) => cmp(x.import_id, y.import_id))
      const out = rest.slice(0, limit)
      return { ok: true, imports: out.map((im) => ({ import_id: im.import_id, target: im.target, status: im.status, records: im.records.length, created_at: im.created_at })),
        next_cursor: rest.length > limit ? out[out.length - 1].import_id : null }
    },

    'imports.preview'(a) {
      shape(a, ['org', 'import_id', 'limit'], ['org', 'import_id'])
      const org = vId(a.org), id = vId(a.import_id), limit = a.limit === undefined ? 5 : vInt(a.limit, 1, 50)
      const im = orgOf(org, false).imports[id] ?? fail('NOT_FOUND')
      if (im.status === 'failed') fail('FAILED_PRECONDITION')
      return { ok: true, import_id: id, columns: im.header ? [...im.header] : null, records: im.records.length,
        rows: im.records.slice(0, limit).map((r, i) => ({ record: i + 1, line: r.line, fields: [...r.fields] })) }
    },

    'imports.validate'(a, req) {
      shape(a, ['org', 'import_id', 'mapping_id'], ['org', 'import_id', 'mapping_id'])
      const org = vId(a.org), id = vId(a.import_id), mid = vId(a.mapping_id)
      const o = orgOf(org, false)
      const im = o.imports[id] ?? fail('NOT_FOUND')
      const m = o.mappings[mid] ?? fail('NOT_FOUND')
      if (!['uploaded', 'validated', 'rejected'].includes(im.status)) fail('FAILED_PRECONDITION')
      if (m.target !== im.target) fail('FAILED_PRECONDITION')
      const idx = resolve(im, m) ?? fail('FAILED_PRECONDITION')
      const r = inv().dryRun(() => run(org, im, m, idx, req.at))
      im.status = 'validated'; im.mapping_id = mid
      im.report = { kind: 'validate', mode: null, ...r, applied: 0 }
      ctx.touch()
      return { ok: true, import_id: id, status: im.status, mapping_id: mid, records: r.records, valid: r.valid, invalid: r.invalid, first_errors: r.errors.slice(0, 10) }
    },

    'imports.apply'(a, req) {
      shape(a, ['org', 'import_id', 'mode'], ['org', 'import_id'])
      const org = vId(a.org), id = vId(a.import_id), mode = a.mode === undefined ? 'atomic' : vEnum(a.mode, ['atomic', 'partial'])
      const o = orgOf(org, false)
      const im = o.imports[id] ?? fail('NOT_FOUND')
      if (im.status !== 'validated') fail('FAILED_PRECONDITION')
      const m = o.mappings[im.mapping_id]
      const idx = resolve(im, m)
      let r
      if (mode === 'atomic') {
        r = inv().dryRun(() => run(org, im, m, idx, req.at))
        if (r.invalid === 0) r = run(org, im, m, idx, req.at)
      } else r = run(org, im, m, idx, req.at)
      const applied = mode === 'atomic' && r.invalid > 0 ? 0 : r.valid
      im.status = mode === 'atomic' && r.invalid > 0 ? 'rejected' : 'applied'
      im.report = { kind: 'apply', mode, ...r, applied }
      ctx.touch()
      return { ok: true, import_id: id, status: im.status, mode, records: r.records, applied, invalid: r.invalid, first_errors: r.errors.slice(0, 10) }
    },

    'imports.errors'(a) {
      shape(a, ['org', 'import_id', 'offset', 'limit', 'format'], ['org', 'import_id'])
      const org = vId(a.org), id = vId(a.import_id)
      const offset = a.offset === undefined ? 0 : vInt(a.offset, 0, 1_000_000)
      const limit = a.limit === undefined ? 100 : vInt(a.limit, 1, 500)
      const format = a.format === undefined ? 'json' : vEnum(a.format, ['json', 'csv'])
      const im = orgOf(org, false).imports[id] ?? fail('NOT_FOUND')
      if (!im.report) fail('FAILED_PRECONDITION')
      const all = im.report.errors, slice = all.slice(offset, offset + limit)
      const base = { ok: true, import_id: id, kind: im.report.kind, total: all.length, offset, next_offset: offset + limit < all.length ? offset + limit : null }
      if (format === 'json') return { ...base, errors: slice.map((e) => ({ ...e })) }
      const cell = (v) => { if (v === null) return ''; const s = String(v); return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s }
      const lines = ['record,line,column,field,code,value', ...slice.map((e) => [e.record, e.line, e.column, e.field, e.code, e.value].map(cell).join(','))]
      return { ...base, csv: lines.map((l) => l + '\r\n').join('') }
    },

    'imports.cancel'(a) {
      shape(a, ['org', 'import_id'], ['org', 'import_id'])
      const org = vId(a.org), id = vId(a.import_id)
      const im = orgOf(org, false).imports[id] ?? fail('NOT_FOUND')
      if (im.status === 'applied' || im.status === 'cancelled') fail('FAILED_PRECONDITION')
      im.status = 'cancelled'
      ctx.touch()
      return { ok: true, import_id: id, status: 'cancelled' }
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
