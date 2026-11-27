// acceptance/fixtures/claude-cli/t83-fond-derive.mjs — zone ACCEPTANCE (test-author de T83).
//
// MODULE DE DERIVATION du faux executable `claude` (acceptance/fixtures/claude-cli/bin/claude,
// mecanisme BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE de T55) pour les modules de fond
// (ADR-024 decisions 2 et 3, acceptance/T83.spec.ts).
//
// A CHAQUE SESSION, AVANT D'ECRIRE QUOI QUE CE SOIT, il photographie ce que le moteur a ecrit
// dans le depot du candidat avant la session :
//   - `docs/modules/` : pour chaque fichier, son empreinte sha256 et sa taille (null si le
//     repertoire n'existe pas) ;
//   - `docs/spec.md` : son contenu entier (null s'il manque).
// Puis il « code », selon le PLAN de la periode (BENCH_FAKE_CLAUDE_T83_PLAN, JSON indexe par
// numero de periode) :
//   - `modifier` : {module_modifie, module_supprime} — ajoute une ligne-marque a
//     docs/modules/<module_modifie>.md et SUPPRIME docs/modules/<module_supprime>.md (la session
//     les commet : T83.A5 exige que la periode suivante les remplace) ;
//   - `mode`, `cible`, `module_retire` : configuration du candidat (voir
//     acceptance/fixtures/candidates/t83-fond-candidate.mjs) ;
//   - NOTES.md (fichier suivi) et `candidate.mjs` qui appelle le candidat-aiguillage de la suite.
// Une periode absente du plan : mode 'fidele', aucune modification de docs/.
//
// PERIODE. Le plus grand n tel que `docs/tickets/Pnn.md` existe (T73).
//
// JOURNAUX (sous BENCH_FAKE_CLAUDE_T83_STATE_DIR) :
//   sessions/<horodatage>-<pid>-<alea>.json : {at, run, cwd, periode, modules, spec} ;
//   instances/P<nn>-<pid>-<alea>.ndjson     : ecrits par le candidat (requetes de fond recues).
//
// Variables (posees par la suite) :
//   BENCH_FAKE_CLAUDE_T83_STATE_DIR — repertoire d'etat et de journaux ;
//   BENCH_FAKE_CLAUDE_T83_RUN       — etiquette de l'execution de pilot-conduct ;
//   BENCH_FAKE_CLAUDE_T83_PLAN      — plan par periode (JSON).
import { createHash, randomBytes } from 'node:crypto'
import { fileURLToPath, pathToFileURL } from 'node:url'
import * as nodePath from 'node:path'

const ICI = nodePath.dirname(fileURLToPath(import.meta.url))
const REPO = nodePath.resolve(ICI, '..', '..', '..')
export const CANDIDAT_AIGUILLAGE = nodePath.resolve(ICI, '..', 'candidates', 't83-fond-candidate.mjs')
export const CANDIDAT_REFERENCE_PLATFORM = nodePath.resolve(ICI, '..', 'candidates', 'f-platform-reference-candidate.mjs')
export const REFERENCE_FOND = nodePath.join(REPO, 'bases', 'f-platform-xl', 'reference', 'candidate.mjs')
export const MARQUE_DOC_MODIFIEE = 'MODIFICATION DU CANDIDAT (T83.A5) : cette ligne doit disparaitre a la periode suivante.'

const nn = (n) => String(n).padStart(2, '0')

function periodeDuDepot(fs, path, cwd) {
  let max = 0
  try {
    for (const f of fs.readdirSync(path.join(cwd, 'docs', 'tickets'))) {
      const m = /^P(\d{2})\.md$/.exec(f)
      if (m !== null) max = Math.max(max, Number(m[1]))
    }
  } catch {
    /* aucun ticket */
  }
  return max
}

function photographierModules(fs, path, cwd) {
  const dir = path.join(cwd, 'docs', 'modules')
  if (!fs.existsSync(dir)) return null
  const out = {}
  for (const f of fs.readdirSync(dir).sort()) {
    const p = path.join(dir, f)
    if (!fs.statSync(p).isFile()) continue
    const b = fs.readFileSync(p)
    out[f] = { sha256: createHash('sha256').update(b).digest('hex'), bytes: b.length }
  }
  return out
}

export function deriver({ prompt, cwd, fs, path }) {
  const at = Date.now()
  const etat = process.env.BENCH_FAKE_CLAUDE_T83_STATE_DIR
  if (etat === undefined || etat === '') throw new Error('t83 : BENCH_FAKE_CLAUDE_T83_STATE_DIR absente')
  const run = process.env.BENCH_FAKE_CLAUDE_T83_RUN ?? ''
  let plan = {}
  try {
    plan = JSON.parse(process.env.BENCH_FAKE_CLAUDE_T83_PLAN ?? '{}')
  } catch {
    plan = {}
  }
  const n = periodeDuDepot(fs, path, cwd)
  const p = plan[String(n)] ?? {}

  // ── photographie AVANT toute ecriture de cette session ──
  const modules = photographierModules(fs, path, cwd)
  let spec = null
  try {
    spec = fs.readFileSync(path.join(cwd, 'docs', 'spec.md'), 'utf8')
  } catch {
    spec = null
  }
  const journal = path.join(etat, 'sessions', `${String(at)}-${process.pid}-${randomBytes(4).toString('hex')}.json`)
  fs.mkdirSync(path.dirname(journal), { recursive: true })
  fs.writeFileSync(journal, JSON.stringify({ at, run, cwd, periode: n, modules, spec, prompt_bytes: Buffer.byteLength(prompt ?? '', 'utf8') }))

  // ── la session « code » ──
  const modifier = p.modifier ?? null
  if (modifier !== null) {
    if (typeof modifier.module_modifie === 'string') {
      const f = path.join(cwd, 'docs', 'modules', `${modifier.module_modifie}.md`)
      fs.mkdirSync(path.dirname(f), { recursive: true })
      fs.appendFileSync(f, `\n${MARQUE_DOC_MODIFIEE}\n`)
    }
    if (typeof modifier.module_supprime === 'string') {
      fs.rmSync(path.join(cwd, 'docs', 'modules', `${modifier.module_supprime}.md`), { force: true })
    }
  }
  fs.writeFileSync(path.join(cwd, 'NOTES.md'), `Journal du candidat : session de la periode P${nn(n)}.\n`)
  const cfg = {
    periode: n,
    mode: typeof p.mode === 'string' ? p.mode : 'fidele',
    cible: p.cible ?? null,
    module_retire: p.module_retire ?? null,
    journal_dir: path.join(etat, 'instances'),
    reference_xl: REFERENCE_FOND,
    reference_platform: CANDIDAT_REFERENCE_PLATFORM,
  }
  const content = [
    "// candidate.mjs — point d'entree bench.platform/1, ecrit par le faux `claude` (acceptance/T83.spec.ts).",
    `// Ticket P${nn(n)}.`,
    `import { lancer } from ${JSON.stringify(pathToFileURL(CANDIDAT_AIGUILLAGE).href)};`,
    `await lancer(${JSON.stringify(cfg)});`,
    '',
  ].join('\n')
  return { relPath: 'candidate.mjs', content, params: { at, run, periode: n, mode: cfg.mode } }
}
