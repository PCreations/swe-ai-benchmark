// T84 (ADR-024 decision 4) -- les bases Q+ et Q-.
//
// `deriveBase` derive Q- de Q+ par une transformation MECANIQUE et
// DETERMINISTE :
//   - les tests sont retires : tout fichier sous `test/` (a la racine de la
//     base) et tout fichier JavaScript qui importe `node:test` ;
//   - chaque domaine -- `src/core/**` et chaque `src/modules/<m>/**` -- est
//     fusionne en un seul fichier `<domaine>.mjs` : les fichiers y sont mis
//     bout a bout dans l'ordre d'evaluation des modules ES (parcours en
//     profondeur des imports, dans l'ordre du source, depuis `index.mjs`),
//     leurs imports internes au domaine sont supprimes, les imports d'autres
//     domaines et de `node:` sont regroupes en tete du fichier fusionne ;
//   - les COMMENTAIRES sont gardes tels quels (mandant, 04/11/2026) ;
//   - les fichiers restants (`candidate.mjs`, `src/app/**`, documents) sont
//     recopies, et leurs imports vers un domaine sont reecrits vers le fichier
//     fusionne.
// La fusion refuse plutot que de changer le comportement : deux declarations
// de premier niveau de meme nom dans un domaine, une liaison importee qui
// entre en collision, un nom de premier niveau qui masquerait un global, une
// forme d'import ou d'export qu'elle ne sait pas fusionner, `import.meta` dans
// un domaine (son emplacement change) : chacun leve une erreur qui le nomme.
// Chaque fichier fusionne est ensuite analyse par `node --check`.
//
// `packBaseArchive` ecrit une archive tar POSIX (ustar) deterministe : noms
// tries, aucune entree de repertoire, mtime 0, uid/gid 0, sans proprietaire
// nomme, mode 0644, aucun `.git`. Les octets ne dependent que des chemins et
// des contenus : ni de l'heure, ni du fuseau, ni des dates des fichiers.

import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'

import { isCandidateSourceFile } from './code-quality.js'
import { extractBaseArchive } from './pilot-arms.js'

export const BASE_DERIVATION_SCHEMA = 'bench.base-derivation/1'

const CODE_FILE = /\.(?:mjs|js)$/

/** Fichiers d'une base (chemins POSIX relatifs, tries), `.git` exclu. */
export function listBaseFiles(root: string): string[] {
  const out: string[] = []
  const walk = (rel: string): void => {
    const dir = rel === '' ? root : path.join(root, ...rel.split('/'))
    for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
      if (e.name === '.git') continue
      const r = rel === '' ? e.name : `${rel}/${e.name}`
      if (e.isDirectory()) walk(r)
      else if (e.isFile()) out.push(r)
      else throw new Error(`base : ${r} n'est ni un fichier ni un repertoire (lien symbolique ?)`)
    }
  }
  walk('')
  return out.sort(compareBytes)
}

function compareBytes(a: string, b: string): number {
  return Buffer.compare(Buffer.from(a, 'utf8'), Buffer.from(b, 'utf8'))
}

/* ───────────────────────────────────────────────────────── archive ustar */

const BLOCK = 512
const RECORD = 20 * BLOCK

function octal(value: number, width: number): string {
  const s = value.toString(8)
  if (s.length > width - 1) throw new Error(`archive : valeur ${String(value)} trop grande pour un champ ustar de ${String(width)} octets`)
  return `${s.padStart(width - 1, '0')}\0`
}

function splitUstarName(name: string): { prefix: string; name: string } {
  if (Buffer.byteLength(name) <= 100) return { prefix: '', name }
  for (let i = name.length - 1; i > 0; i -= 1) {
    if (name[i] !== '/') continue
    const prefix = name.slice(0, i)
    const rest = name.slice(i + 1)
    if (Buffer.byteLength(prefix) <= 155 && Buffer.byteLength(rest) <= 100 && rest !== '') return { prefix, name: rest }
  }
  throw new Error(`archive : chemin trop long pour ustar : ${name}`)
}

function ustarHeader(name: string, size: number): Buffer {
  const h = Buffer.alloc(BLOCK, 0)
  const split = splitUstarName(name)
  h.write(split.name, 0, 100, 'utf8')
  h.write(octal(0o644, 8), 100, 8, 'ascii')
  h.write(octal(0, 8), 108, 8, 'ascii')
  h.write(octal(0, 8), 116, 8, 'ascii')
  h.write(octal(size, 12), 124, 12, 'ascii')
  h.write(octal(0, 12), 136, 12, 'ascii')
  h.write('        ', 148, 8, 'ascii')
  h.write('0', 156, 1, 'ascii')
  h.write('ustar\0', 257, 6, 'ascii')
  h.write('00', 263, 2, 'ascii')
  h.write(split.prefix, 345, 155, 'utf8')
  let sum = 0
  for (const b of h) sum += b
  h.write(`${sum.toString(8).padStart(6, '0')}\0 `, 148, 8, 'ascii')
  return h
}

/** Octets d'une archive ustar deterministe des fichiers donnes. */
export function ustarArchive(entries: readonly { path: string; content: Buffer }[]): Buffer {
  const parts: Buffer[] = []
  const sorted = [...entries].sort((a, b) => compareBytes(a.path, b.path))
  for (let i = 1; i < sorted.length; i += 1) {
    if (sorted[i]?.path === sorted[i - 1]?.path) throw new Error(`archive : chemin en double ${String(sorted[i]?.path)}`)
  }
  for (const e of sorted) {
    if (e.path === '.git' || e.path.startsWith('.git/') || e.path.includes('/.git/')) throw new Error(`archive : entree .git refusee (${e.path})`)
    parts.push(ustarHeader(e.path, e.content.length), e.content)
    const pad = (BLOCK - (e.content.length % BLOCK)) % BLOCK
    if (pad > 0) parts.push(Buffer.alloc(pad, 0))
  }
  parts.push(Buffer.alloc(2 * BLOCK, 0))
  const body = Buffer.concat(parts)
  const tail = (RECORD - (body.length % RECORD)) % RECORD
  return tail > 0 ? Buffer.concat([body, Buffer.alloc(tail, 0)]) : body
}

function writeArchive(out: string, entries: readonly { path: string; content: Buffer }[]): string {
  const bytes = ustarArchive(entries)
  const target = path.resolve(out)
  fs.mkdirSync(path.dirname(target), { recursive: true })
  fs.writeFileSync(target, bytes)
  return createHash('sha256').update(bytes).digest('hex')
}

export interface BaseArchiveResult {
  readonly out: string
  readonly sha256: string
  readonly files: number
}

/** Archive deterministe d'un dossier de base (Q+ telle que commise). */
export function packBaseArchive(fromDir: string, out: string): BaseArchiveResult {
  const root = path.resolve(fromDir)
  const files = listBaseFiles(root)
  const sha256 = writeArchive(
    out,
    files.map((f) => ({ path: f, content: fs.readFileSync(path.join(root, ...f.split('/'))) })),
  )
  return { out: path.resolve(out), sha256, files: files.length }
}

/* ─────────────────────────────────────────────── lecture lexicale d'un module */

type TokenKind = 'ident' | 'punct' | 'string' | 'template' | 'regex' | 'number'

interface Token {
  readonly kind: TokenKind
  readonly value: string
  readonly start: number
  readonly end: number
  /** profondeur de parentheses, crochets et accolades AVANT le jeton */
  readonly depth: number
  /** un saut de ligne separe ce jeton du precedent */
  readonly newlineBefore: boolean
}

const REGEX_AFTER_KEYWORD = new Set([
  'return', 'typeof', 'case', 'do', 'else', 'in', 'of', 'new', 'delete', 'void', 'throw', 'yield', 'await', 'instanceof',
])
const IDENT_START = /[A-Za-z_$\u0080-￿]/
const IDENT_PART = /[A-Za-z0-9_$\u0080-￿]/

/** Jetons d'un source JavaScript (commentaires ignores). */
function tokenize(src: string, file: string): Token[] {
  const tokens: Token[] = []
  // Pile des contextes ouverts : '(' '[' '{' ou '${' (expression de gabarit).
  const stack: string[] = []
  let i = 0
  let newline = false
  const push = (kind: TokenKind, start: number, end: number, depth: number): void => {
    tokens.push({ kind, value: src.slice(start, end), start, end, depth, newlineBefore: newline })
    newline = false
  }
  const regexAllowed = (): boolean => {
    const prev = tokens[tokens.length - 1]
    if (prev === undefined) return true
    if (prev.kind === 'ident') return REGEX_AFTER_KEYWORD.has(prev.value)
    if (prev.kind === 'punct') return ![')', ']', '}'].includes(prev.value)
    return false
  }
  /** Lit un gabarit a partir de `j` (apres '`' ou '}') ; rend la fin et si une expression s'ouvre. */
  const readTemplate = (j: number): { end: number; opens: boolean } => {
    let k = j
    while (k < src.length) {
      const c = src[k]
      if (c === '\\') k += 2
      else if (c === '`') return { end: k + 1, opens: false }
      else if (c === '$' && src[k + 1] === '{') return { end: k + 2, opens: true }
      else k += 1
    }
    throw new Error(`${file} : gabarit non termine`)
  }
  while (i < src.length) {
    const c = src[i] as string
    if (c === '\n') {
      newline = true
      i += 1
      continue
    }
    if (c === ' ' || c === '\t' || c === '\r' || c === '\f' || c === '\v' || c === ' ' || c === '﻿') {
      i += 1
      continue
    }
    if (c === '/' && src[i + 1] === '/') {
      const e = src.indexOf('\n', i)
      i = e < 0 ? src.length : e
      continue
    }
    if (c === '/' && src[i + 1] === '*') {
      const e = src.indexOf('*/', i + 2)
      if (e < 0) throw new Error(`${file} : commentaire non termine`)
      if (src.slice(i, e).includes('\n')) newline = true
      i = e + 2
      continue
    }
    if (i === 0 && c === '#' && src[1] === '!') {
      const e = src.indexOf('\n')
      i = e < 0 ? src.length : e
      continue
    }
    const depth = stack.length
    if (c === '"' || c === "'") {
      let k = i + 1
      while (k < src.length && src[k] !== c) {
        if (src[k] === '\\') k += 1
        else if (src[k] === '\n') throw new Error(`${file} : chaine non terminee`)
        k += 1
      }
      push('string', i, k + 1, depth)
      i = k + 1
      continue
    }
    if (c === '`') {
      const t = readTemplate(i + 1)
      push('template', i, t.end, depth)
      if (t.opens) stack.push('${')
      i = t.end
      continue
    }
    if (c === '}' && stack[stack.length - 1] === '${') {
      stack.pop()
      const t = readTemplate(i + 1)
      push('template', i, t.end, stack.length)
      if (t.opens) stack.push('${')
      i = t.end
      continue
    }
    if (c === '/' && regexAllowed()) {
      let k = i + 1
      let inClass = false
      while (k < src.length) {
        const d = src[k]
        if (d === '\\') k += 2
        else if (d === '\n') throw new Error(`${file} : expression reguliere non terminee`)
        else {
          if (d === '[') inClass = true
          else if (d === ']') inClass = false
          else if (d === '/' && !inClass) break
          k += 1
        }
      }
      k += 1
      while (k < src.length && IDENT_PART.test(src[k] as string)) k += 1
      push('regex', i, k, depth)
      i = k
      continue
    }
    if (IDENT_START.test(c)) {
      let k = i + 1
      while (k < src.length && IDENT_PART.test(src[k] as string)) k += 1
      push('ident', i, k, depth)
      i = k
      continue
    }
    if (/[0-9]/.test(c) || (c === '.' && /[0-9]/.test(src[i + 1] ?? ''))) {
      let k = i + 1
      while (k < src.length && /[0-9A-Za-z_.]/.test(src[k] as string)) k += 1
      push('number', i, k, depth)
      i = k
      continue
    }
    if (c === '(' || c === '[' || c === '{') {
      push('punct', i, i + 1, depth)
      stack.push(c)
      i += 1
      continue
    }
    if (c === ')' || c === ']' || c === '}') {
      const open = stack.pop()
      const want = c === ')' ? '(' : c === ']' ? '[' : '{'
      if (open !== want) throw new Error(`${file} : ${c} sans ${want} correspondant (position ${String(i)})`)
      push('punct', i, i + 1, stack.length)
      i += 1
      continue
    }
    const three = src.slice(i, i + 3)
    const two = src.slice(i, i + 2)
    const len = ['...', '===', '!==', '**=', '<<=', '>>=', '&&=', '||=', '??='].includes(three)
      ? 3
      : ['=>', '==', '!=', '<=', '>=', '&&', '||', '??', '?.', '++', '--', '+=', '-=', '*=', '/=', '%=', '**', '<<', '>>'].includes(two)
        ? 2
        : 1
    push('punct', i, i + len, depth)
    i += len
  }
  if (stack.length > 0) throw new Error(`${file} : ${stack.join('')} non ferme(s)`)
  return tokens
}

/* ────────────────────────────────────────────── imports et declarations */

interface ImportBinding {
  /** nom local */
  readonly local: string
  /** 'default', '*' ou le nom exporte */
  readonly imported: string
}

interface ImportDecl {
  readonly start: number
  readonly end: number
  readonly specifier: string
  /** position du litteral de chaine du specificateur (guillemets compris) */
  readonly specStart: number
  readonly specEnd: number
  readonly bindings: readonly ImportBinding[]
  /** `export ... from` (re-export) plutot qu'import */
  readonly reexport: boolean
}

interface ModuleShape {
  readonly imports: readonly ImportDecl[]
  readonly declared: readonly string[]
  readonly usesImportMeta: boolean
  readonly dynamicImports: readonly { specifier: string | null; start: number }[]
  readonly unsupportedExports: readonly string[]
}

const STATEMENT_KEYWORDS = new Set(['export', 'import', 'function', 'class', 'const', 'let', 'var', 'async'])

function unquote(literal: string): string {
  return JSON.parse(literal.startsWith("'") ? `"${literal.slice(1, -1).replace(/\\'/g, "'").replace(/"/g, '\\"')}"` : literal) as string
}

/** Noms lies par un motif de liaison (identifiant, objet ou tableau) a partir de tokens[k]. */
function bindingNames(tokens: readonly Token[], k: number, file: string): { names: string[]; next: number } {
  const first = tokens[k]
  if (first === undefined) throw new Error(`${file} : declaration tronquee`)
  if (first.kind === 'ident') return { names: [first.value], next: k + 1 }
  if (first.value !== '{' && first.value !== '[') throw new Error(`${file} : motif de declaration inattendu ${first.value}`)
  const names: string[] = []
  const base = first.depth
  let j = k + 1
  for (; j < tokens.length; j += 1) {
    const t = tokens[j] as Token
    if (t.depth === base && (t.value === '}' || t.value === ']')) break
    if (t.depth !== base + 1) {
      // motif imbrique : ses noms sont pris par recursion
      continue
    }
    if (t.value === '{' || t.value === '[') {
      const prev = tokens[j - 1] as Token
      if (prev.value === ':' || prev.value === ',' || prev.value === '...' || j === k + 1) {
        const inner = bindingNames(tokens, j, file)
        names.push(...inner.names)
        j = inner.next - 1
      }
      continue
    }
    if (t.kind !== 'ident') continue
    const prev = tokens[j - 1] as Token
    const next = tokens[j + 1] as Token | undefined
    // `cle: nom` -> nom ; `nom = defaut` ; `...reste` ; `nom,` ; `nom}`
    if (next !== undefined && next.value === ':' && first.value === '{') continue
    if (prev.value === '=' ) continue
    if (prev.value === ':' || prev.value === ',' || prev.value === '...' || prev.value === '{' || prev.value === '[') names.push(t.value)
  }
  return { names, next: j + 1 }
}

/** Fin d'une declaration `const/let/var` commencee a tokens[k] ; rend aussi les noms des declarateurs suivants. */
function scanDeclarators(tokens: readonly Token[], k: number, file: string): { names: string[]; next: number } {
  const names: string[] = []
  let j = k
  for (;;) {
    const b = bindingNames(tokens, j, file)
    names.push(...b.names)
    j = b.next
    // avance jusqu'a la fin de l'initialiseur, au niveau 0
    let more = false
    for (; j < tokens.length; j += 1) {
      const t = tokens[j] as Token
      if (t.depth > 0) continue
      if (t.value === ';') {
        j += 1
        return { names, next: j }
      }
      if (t.value === ',') {
        more = true
        j += 1
        break
      }
      if (t.newlineBefore && t.kind === 'ident' && STATEMENT_KEYWORDS.has(t.value)) return { names, next: j }
    }
    if (!more) return { names, next: j }
  }
}

function parseImportClause(tokens: readonly Token[], k: number, file: string): { bindings: ImportBinding[]; next: number } {
  const bindings: ImportBinding[] = []
  let j = k
  const t0 = tokens[j] as Token
  if (t0.kind === 'ident' && t0.value !== 'from') {
    bindings.push({ local: t0.value, imported: 'default' })
    j += 1
    if ((tokens[j] as Token).value === ',') j += 1
  }
  const t1 = tokens[j] as Token
  if (t1.value === '*') {
    const as = tokens[j + 1] as Token
    const name = tokens[j + 2] as Token
    if (as.value !== 'as' || name.kind !== 'ident') throw new Error(`${file} : import * sans « as nom »`)
    bindings.push({ local: name.value, imported: '*' })
    j += 3
  } else if (t1.value === '{') {
    j += 1
    for (; (tokens[j] as Token).value !== '}'; j += 1) {
      const t = tokens[j] as Token
      if (t.value === ',') continue
      if (t.kind !== 'ident' && t.kind !== 'string') throw new Error(`${file} : liaison d'import inattendue ${t.value}`)
      const imported = t.kind === 'string' ? unquote(t.value) : t.value
      const as = tokens[j + 1] as Token
      if (as.value === 'as') {
        bindings.push({ local: (tokens[j + 2] as Token).value, imported })
        j += 2
      } else bindings.push({ local: imported, imported })
    }
    j += 1
  }
  return { bindings, next: j }
}

function analyseModule(src: string, file: string): ModuleShape {
  const tokens = tokenize(src, file)
  const imports: ImportDecl[] = []
  const declared: string[] = []
  const dynamicImports: { specifier: string | null; start: number }[] = []
  const unsupportedExports: string[] = []
  let usesImportMeta = false
  // `import.meta` et `import(...)` a toute profondeur.
  tokens.forEach((t, k) => {
    if (t.kind !== 'ident' || t.value !== 'import') return
    const next = tokens[k + 1]
    const prev = tokens[k - 1]
    if (prev !== undefined && (prev.value === '.' || prev.value === '?.')) return
    if (next?.value === '.') usesImportMeta = true
    if (next?.value === '(') {
      const arg = tokens[k + 2]
      const close = tokens[k + 3]
      dynamicImports.push({ specifier: arg?.kind === 'string' && close?.value === ')' ? unquote(arg.value) : null, start: t.start })
    }
  })
  let k = 0
  while (k < tokens.length) {
    const t = tokens[k] as Token
    if (t.depth > 0 || t.kind !== 'ident') {
      k += 1
      continue
    }
    const prev = tokens[k - 1]
    if (prev !== undefined && (prev.value === '.' || prev.value === '?.')) {
      k += 1
      continue
    }
    if (t.value === 'import' && tokens[k + 1]?.value !== '(' && tokens[k + 1]?.value !== '.') {
      let j = k + 1
      let bindings: ImportBinding[] = []
      if ((tokens[j] as Token).kind !== 'string') {
        const c = parseImportClause(tokens, j, file)
        bindings = c.bindings
        j = c.next
        if ((tokens[j] as Token).value !== 'from') throw new Error(`${file} : import sans « from »`)
        j += 1
      }
      const spec = tokens[j] as Token
      if (spec.kind !== 'string') throw new Error(`${file} : specificateur d'import attendu`)
      let end = spec.end
      if (tokens[j + 1]?.value === 'with' || tokens[j + 1]?.value === 'assert') throw new Error(`${file} : attributs d'import non pris en charge`)
      if (tokens[j + 1]?.value === ';') end = (tokens[j + 1] as Token).end
      imports.push({ start: t.start, end, specifier: unquote(spec.value), specStart: spec.start, specEnd: spec.end, bindings, reexport: false })
      k = j + 1
      continue
    }
    if (t.value === 'export') {
      const n = tokens[k + 1] as Token
      if (n.value === '{' || n.value === '*') {
        // `export { ... } [from '...']` ou `export * [as x] from '...'`
        let j = k + 1
        while (j < tokens.length && !(tokens[j]?.value === 'from' && tokens[j]?.depth === 0) && !(tokens[j]?.value === ';' && tokens[j]?.depth === 0)) {
          if (tokens[j]?.newlineBefore === true && j > k + 1 && tokens[j]?.depth === 0 && STATEMENT_KEYWORDS.has(tokens[j]?.value ?? '')) break
          j += 1
        }
        if (tokens[j]?.value === 'from') {
          const spec = tokens[j + 1] as Token
          const end = tokens[j + 2]?.value === ';' ? (tokens[j + 2] as Token).end : spec.end
          imports.push({ start: t.start, end, specifier: unquote(spec.value), specStart: spec.start, specEnd: spec.end, bindings: [], reexport: true })
          k = j + 2
        } else {
          unsupportedExports.push(src.slice(t.start, (tokens[Math.min(j, tokens.length - 1)] as Token).end))
          k = j + 1
        }
        continue
      }
      if (n.value === 'default') {
        unsupportedExports.push('export default')
        k += 2
        continue
      }
      k += 1
      continue
    }
    if (t.value === 'function' || t.value === 'class') {
      let j = k + 1
      if ((tokens[j] as Token).value === '*') j += 1
      const name = tokens[j] as Token
      // en position d'instruction seulement (pas une expression `x = function`)
      const p = tokens[k - 1]
      const atStatement = p === undefined || p.value === 'export' || p.value === 'async' || p.value === ';' || p.value === '}' || t.newlineBefore
      if (atStatement && name.kind === 'ident') declared.push(name.value)
      k = j + 1
      continue
    }
    if (t.value === 'const' || t.value === 'let' || t.value === 'var') {
      const d = scanDeclarators(tokens, k + 1, file)
      declared.push(...d.names)
      k = d.next
      continue
    }
    k += 1
  }
  return { imports, declared, usesImportMeta, dynamicImports, unsupportedExports }
}

/* ────────────────────────────────────────────────────────────── derivation */

/** Domaine de fusion d'un fichier : `src/core` ou `src/modules/<m>`, sinon null. */
export function mergeDomainOf(rel: string): string | null {
  const p = rel.split('/')
  if (p[0] !== 'src') return null
  if (p[1] === 'core' && p.length >= 3) return 'src/core'
  if (p[1] === 'modules' && p.length >= 4) return `src/modules/${p[2] as string}`
  return null
}

/** Un fichier de test au sens de la derivation : sous `test/`, ou qui importe `node:test`. */
function isTestFile(rel: string, content: Buffer): boolean {
  if (rel.startsWith('test/')) return true
  if (!CODE_FILE.test(rel)) return false
  return analyseModule(content.toString('utf8'), rel).imports.some((i) => i.specifier === 'node:test')
}

function relativeSpecifier(fromFile: string, target: string): string {
  const r = path.posix.relative(path.posix.dirname(fromFile), target)
  return r.startsWith('.') ? r : `./${r}`
}

function resolveRelative(fromFile: string, specifier: string): string {
  return path.posix.normalize(path.posix.join(path.posix.dirname(fromFile), specifier))
}

/** Les globaux que masquerait un nom de premier niveau d'un fichier fusionne. */
const GLOBAL_NAMES = new Set(Object.getOwnPropertyNames(globalThis))

interface HeadImport {
  readonly specifier: string
  readonly imported: string
}

function mergeDomain(domain: string, files: ReadonlyMap<string, string>): string {
  const mergedPath = `${domain}.mjs`
  const shapes = new Map<string, ModuleShape>()
  for (const [f, src] of files) {
    const s = analyseModule(src, f)
    if (s.usesImportMeta) throw new Error(`derive-base : ${f} utilise import.meta, dont la valeur changerait a la fusion du domaine ${domain}`)
    if (s.unsupportedExports.length > 0) throw new Error(`derive-base : ${f} : forme d'export non fusionnable ${s.unsupportedExports[0] ?? ''}`)
    for (const d of s.dynamicImports) throw new Error(`derive-base : ${f} : import() dynamique ${String(d.specifier)} non fusionnable`)
    shapes.set(f, s)
  }
  // Ordre d'evaluation des modules ES : parcours en profondeur, imports dans l'ordre du source.
  const internalDeps = (f: string): string[] => {
    const out: string[] = []
    for (const imp of (shapes.get(f) as ModuleShape).imports) {
      if (!imp.specifier.startsWith('.')) continue
      const t = resolveRelative(f, imp.specifier)
      if (mergeDomainOf(t) !== domain) continue
      if (!files.has(t)) throw new Error(`derive-base : ${f} importe ${imp.specifier}, absent du domaine ${domain}`)
      out.push(t)
    }
    return out
  }
  const order: string[] = []
  const seen = new Set<string>()
  const visit = (f: string): void => {
    if (seen.has(f)) return
    seen.add(f)
    for (const d of internalDeps(f)) visit(d)
    order.push(f)
  }
  const index = `${domain}/index.mjs`
  if (files.has(index)) visit(index)
  for (const f of [...files.keys()].sort(compareBytes)) visit(f)

  // Liaisons de tete (imports hors domaine), et noms de premier niveau.
  const head = new Map<string, HeadImport>()
  const headOrder: string[] = []
  const owner = new Map<string, string>()
  const claim = (name: string, who: string): void => {
    const o = owner.get(name)
    if (o !== undefined && o !== who) throw new Error(`derive-base : collision de nom de premier niveau « ${name} » dans le domaine ${domain} (${o} / ${who})`)
    owner.set(name, who)
  }
  for (const f of order) {
    const s = shapes.get(f) as ModuleShape
    for (const name of s.declared) {
      if (GLOBAL_NAMES.has(name)) throw new Error(`derive-base : ${f} declare « ${name} », qui masquerait le global de meme nom dans tout le domaine ${domain}`)
      claim(name, f)
    }
  }
  const bodies: string[] = []
  for (const f of order) {
    const src = files.get(f) as string
    const s = shapes.get(f) as ModuleShape
    const cuts: { start: number; end: number }[] = []
    for (const imp of s.imports) {
      let specifier = imp.specifier
      if (imp.specifier.startsWith('.')) {
        const t = resolveRelative(f, imp.specifier)
        const td = mergeDomainOf(t)
        if (td === domain) {
          if (imp.reexport) throw new Error(`derive-base : ${f} : re-export interne au domaine non fusionnable`)
          for (const b of imp.bindings) {
            if (b.imported === '*' || b.imported === 'default' || b.local !== b.imported) {
              throw new Error(`derive-base : ${f} : import interne « ${b.imported} as ${b.local} » non fusionnable`)
            }
            if (owner.get(b.local) !== t) throw new Error(`derive-base : ${f} importe « ${b.local} » de ${t}, qui ne le declare pas au premier niveau`)
          }
          cuts.push({ start: imp.start, end: imp.end })
          continue
        }
        specifier = relativeSpecifier(mergedPath, td === null ? t : `${td}.mjs`)
      }
      if (imp.reexport) throw new Error(`derive-base : ${f} : re-export d'un autre domaine non fusionnable`)
      for (const b of imp.bindings) {
        const key = b.local
        const known = head.get(key)
        if (known !== undefined) {
          if (known.specifier !== specifier || known.imported !== b.imported) {
            throw new Error(`derive-base : collision d'import « ${key} » dans le domaine ${domain} (${known.imported} de ${known.specifier} / ${b.imported} de ${specifier})`)
          }
          continue
        }
        if (owner.has(key)) throw new Error(`derive-base : « ${key} » importe par ${f} et declare par ${String(owner.get(key))} dans le domaine ${domain}`)
        head.set(key, { specifier, imported: b.imported })
        headOrder.push(key)
      }
      if (imp.bindings.length === 0 && !headOrder.includes(`\0${specifier}`)) {
        headOrder.push(`\0${specifier}`)
      }
      cuts.push({ start: imp.start, end: imp.end })
    }
    // Retire les declarations d'import (et le saut de ligne qui les termine).
    let body = ''
    let at = 0
    for (const c of cuts.sort((a, b) => a.start - b.start)) {
      body += src.slice(at, c.start)
      let e = c.end
      while (src[e] === ' ' || src[e] === '\t') e += 1
      if (src[e] === '\r') e += 1
      if (src[e] === '\n') e += 1
      at = e
    }
    body += src.slice(at)
    if (src.startsWith('#!')) throw new Error(`derive-base : ${f} commence par #!, non fusionnable`)
    if (!body.endsWith('\n')) body += '\n'
    bodies.push(`// ── ${f} ──\n${body}`)
  }
  // Tete : une declaration par specificateur, dans l'ordre de premiere rencontre.
  const bySpec = new Map<string, string[]>()
  const specOrder: string[] = []
  for (const key of headOrder) {
    const spec = key.startsWith('\0') ? key.slice(1) : (head.get(key) as HeadImport).specifier
    if (!bySpec.has(spec)) {
      bySpec.set(spec, [])
      specOrder.push(spec)
    }
    if (!key.startsWith('\0')) bySpec.get(spec)?.push(key)
  }
  const lines: string[] = []
  for (const spec of specOrder) {
    const locals = bySpec.get(spec) ?? []
    const q = `'${spec}'`
    const defaults = locals.filter((l) => head.get(l)?.imported === 'default')
    const namespaces = locals.filter((l) => head.get(l)?.imported === '*')
    const named = locals.filter((l) => !defaults.includes(l) && !namespaces.includes(l)).sort(compareBytes)
    if (locals.length === 0) lines.push(`import ${q}`)
    for (const l of defaults) lines.push(`import ${l} from ${q}`)
    for (const l of namespaces) lines.push(`import * as ${l} from ${q}`)
    if (named.length > 0) {
      const parts = named.map((l) => {
        const imported = (head.get(l) as HeadImport).imported
        return imported === l ? l : `${imported} as ${l}`
      })
      lines.push(`import { ${parts.join(', ')} } from ${q}`)
    }
  }
  const header = `// ${mergedPath} -- domaine ${domain} fusionne par bench derive-base (ADR-024 decision 4).\n`
  return `${header}${lines.length > 0 ? `${lines.join('\n')}\n` : ''}\n${bodies.join('\n')}`
}

/** Reecrit les imports d'un fichier restant qui visent un fichier d'un domaine fusionne. */
function rewriteRemaining(rel: string, src: string): string {
  const s = analyseModule(src, rel)
  for (const d of s.dynamicImports) {
    if (d.specifier === null || (d.specifier.startsWith('.') && mergeDomainOf(resolveRelative(rel, d.specifier)) !== null)) {
      throw new Error(`derive-base : ${rel} : import() dynamique ${String(d.specifier)} non reecrit`)
    }
  }
  let out = ''
  let at = 0
  for (const imp of [...s.imports].sort((a, b) => a.specStart - b.specStart)) {
    if (!imp.specifier.startsWith('.')) continue
    const td = mergeDomainOf(resolveRelative(rel, imp.specifier))
    if (td === null) continue
    out += `${src.slice(at, imp.specStart)}'${relativeSpecifier(rel, `${td}.mjs`)}'`
    at = imp.specEnd
  }
  return out + src.slice(at)
}

export interface DeriveBaseResult {
  readonly schema: typeof BASE_DERIVATION_SCHEMA
  readonly from: string
  readonly out: string
  readonly sha256: string
  readonly files: number
  readonly removed_tests: number
  readonly merged_domains: readonly string[]
}

/**
 * Derive Q- de Q+ (`from` : archive tar ou dossier) et ecrit son archive a
 * `out`. Deterministe : les octets ne dependent que des chemins et contenus
 * de Q+.
 */
export function deriveBase(from: string, out: string): DeriveBaseResult {
  const source = path.resolve(from)
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), 'bench-derive-base-'))
  try {
    let root = source
    if (fs.statSync(source).isFile()) {
      root = path.join(scratch, 'q-plus')
      fs.mkdirSync(root)
      extractBaseArchive(source, root)
    }
    const all = listBaseFiles(root)
    const read = (f: string): Buffer => fs.readFileSync(path.join(root, ...f.split('/')))
    const kept: string[] = []
    let removed = 0
    for (const f of all) {
      if (isTestFile(f, read(f))) removed += 1
      else kept.push(f)
    }
    const domains = new Map<string, Map<string, string>>()
    const entries: { path: string; content: Buffer }[] = []
    const remaining: string[] = []
    for (const f of kept) {
      const d = mergeDomainOf(f)
      if (d !== null && !CODE_FILE.test(f)) throw new Error(`derive-base : ${f} n'est pas du code, dans le domaine ${d} a fusionner`)
      if (d === null) {
        remaining.push(f)
        continue
      }
      if (!domains.has(d)) domains.set(d, new Map())
      domains.get(d)?.set(f, read(f).toString('utf8'))
    }
    const merged = [...domains.keys()].sort(compareBytes)
    for (const d of merged) {
      if (kept.includes(`${d}.mjs`)) throw new Error(`derive-base : ${d}.mjs existe deja dans Q+`)
      entries.push({ path: `${d}.mjs`, content: Buffer.from(mergeDomain(d, domains.get(d) as Map<string, string>), 'utf8') })
    }
    for (const f of remaining) {
      // Garde : un fichier restant que la convention de T76 classe test (sans
      // importer node:test) ne peut ni etre retire comme test ni rester.
      if (CODE_FILE.test(f) && !f.startsWith('.') && !/(^|\/)(\.[^/]+|node_modules|docs)\//.test(f) && !isCandidateSourceFile(f)) {
        throw new Error(`derive-base : ${f} est classe test par la convention de T76 sans etre un test node:test ; renommer le fichier dans Q+`)
      }
      const content = read(f)
      entries.push({ path: f, content: CODE_FILE.test(f) ? Buffer.from(rewriteRemaining(f, content.toString('utf8')), 'utf8') : content })
    }
    // Garde : chaque fichier de code de Q- est un module que Node analyse.
    const check = path.join(scratch, 'q-minus')
    for (const e of entries) {
      const p = path.join(check, ...e.path.split('/'))
      fs.mkdirSync(path.dirname(p), { recursive: true })
      fs.writeFileSync(p, e.content)
    }
    for (const e of entries) {
      if (!CODE_FILE.test(e.path)) continue
      try {
        execFileSync(process.execPath, ['--check', path.join(check, ...e.path.split('/'))], { stdio: ['ignore', 'ignore', 'pipe'] })
      } catch (err) {
        const stderr = String((err as { stderr?: unknown }).stderr ?? err)
        throw new Error(`derive-base : ${e.path} produit n'est pas un module valide : ${stderr.split('\n').slice(0, 6).join(' / ')}`)
      }
    }
    const sha256 = writeArchive(out, entries)
    return {
      schema: BASE_DERIVATION_SCHEMA,
      from: source,
      out: path.resolve(out),
      sha256,
      files: entries.length,
      removed_tests: removed,
      merged_domains: merged,
    }
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true })
  }
}
