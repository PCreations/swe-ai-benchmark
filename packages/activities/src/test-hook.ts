// ─────────────────────────────────────────────────────────────────────────────
// @bench/activities — T91 : le hook qui execute les tests hors du contexte du
// candidat, et l'isolation de la configuration de la CLI entre sessions
// (ADR-027 decisions 4 et 5, historique du 13/11/2026 ; contrat fixe par la
// section II de acceptance/T91.spec.ts).
//
// CE QUE CE FICHIER FAIT, AVANT CHAQUE SESSION `claude -p` DU CANDIDAT
// (livraison et correction) :
//
//   MEMOIRE (II.8, tous les bras). `"autoMemoryEnabled": false` a la racine de
//   `$CLAUDE_CONFIG_DIR/settings.json` (les autres cles, dont `env` de T90,
//   preservees) -- jamais CLAUDE_CODE_DISABLE_AUTO_MEMORY, ni dans
//   l'environnement ni dans la cle `env` ; puis tout dossier `memory` ou
//   `tool-results` sous `$CLAUDE_CONFIG_DIR/projects/` (a toute profondeur) est
//   retire : la session ne trouve aucun fichier ecrit par la precedente.
//
//   HOOK (II.1 a II.4, bras `test_hook: true` seulement). Le SCRIPT du hook est
//   ecrit HORS de l'espace de travail, dans un dossier frere propre a la
//   trajectoire (`<racine>/.bench-test-hook/<hachage>/`), et declare par chemin
//   ABSOLU dans `<espace>/.claude/settings.json` -- et nulle part ailleurs. Ce
//   fichier est reecrit octet pour octet avant chaque session, et `.claude/`
//   est exclu de git par `.git/info/exclude` (retire de l'index s'il y etait) :
//   ni le commit du candidat (`git add -A`) ni celui de fin de session ne le
//   portent.
//
//   REGLAGES LOCAUX (II.2, durcissement, tous les bras).
//   `<espace>/.claude/settings.local.json` est supprime avant chaque session :
//   la CLI y lit aussi des reglages, dont `"disableAllHooks": true`, qui
//   couperait le hook du projet.
//
// ET APRES LA SESSION (II.6) : les appels interceptes, que le hook consigne un
// par fichier dans `<dossier du hook>/calls/`, sont persistes dans
// `bench_test_hook_calls` puis retires.
// ─────────────────────────────────────────────────────────────────────────────
import { execFileSync } from 'node:child_process'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'

import { PSQL_MAX_BUFFER } from './psql-buffer.js'

/** II.6 */
export const TEST_HOOK_CALLS_TABLE = 'bench_test_hook_calls'
/** II.5 */
export const TEST_HOOK_MESSAGE_MAX_BYTES = 1500
/** II.3 (= T90 II.3, `Bash:tests`). */
export const TEST_HOOK_COMMAND_PATTERN = /\bnpm (run )?test\b|\bnode --test\b|\bnpx (vitest|jest)\b/

/** T93 : fichier, dans le dossier du hook (hors de l'espace), des variables
 *  du service de la trajectoire que le hook ajoute a l'environnement des tests. */
export const TEST_HOOK_SERVICE_ENV_FILENAME = 'service-env.json'

/** Dossier, sous `--candidate-workspace-root`, des hooks des trajectoires :
 *  un FRERE des espaces de travail, jamais dans l'un d'eux. */
const TEST_HOOK_ROOT_DIRNAME = '.bench-test-hook'
const TEST_HOOK_SCRIPT_FILENAME = 'test-hook.mjs'
const TEST_HOOK_CALLS_DIRNAME = 'calls'
/** Delai accorde au hook par la CLI (secondes) : une suite peut etre longue. */
const TEST_HOOK_TIMEOUT_S = 900

/* ══════════════════════════════════════════════ le script du hook ═══════ */

/**
 * Le script du hook, autonome (modules natifs de Node seulement). Il ne
 * contient ni accent grave ni sequence d'interpolation : il est ecrit ici en
 * texte brut. Lu par la CLI comme un hook `PreToolUse` sur `Bash` :
 *   - commande sans maillon de tests (II.3) : sortie 0, stdout vide ;
 *   - sinon : execute le PREMIER maillon de tests, tel qu'ecrit, par `sh -c`
 *     dans l'espace (cwd recu sur stdin) avec l'environnement de la session
 *     (plus, T93, les variables de `service-env.json` du dossier du hook quand
 *     le banc en a ecrit un : PORT, DATABASE_URL, KAFKA_BROKERS) ; consigne l'appel ; rend `deny` et le message de II.5 ; sortie 0.
 */
export const TEST_HOOK_SCRIPT = String.raw`#!/usr/bin/env node
// Hook PreToolUse du banc (T91, ADR-027 decision 4) : ecrit par le moteur, hors
// de l'espace du candidat. Ne pas modifier : il est reecrit avant chaque session.
import { readFileSync, writeFileSync, mkdirSync, renameSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const RE_TESTS = /\bnpm (run )?test\b|\bnode --test\b|\bnpx (vitest|jest)\b/;
const MAX_OCTETS = 1500;
const ACCENT = String.fromCharCode(96);
const APPELS = join(dirname(fileURLToPath(import.meta.url)), 'calls');
// T93 : variables du service de la trajectoire (PORT, DATABASE_URL,
// KAFKA_BROKERS), ecrites par le banc a cote du script, hors de l'espace.
const SERVICE_ENV = join(dirname(fileURLToPath(import.meta.url)), 'service-env.json');
const octets = (s) => Buffer.byteLength(s, 'utf8');

/**
 * Maillons de la commande : decoupe sur &&, ||, ;, | et fins de ligne, hors guillemets.
 * SC-012 : un heredoc (<<MOT, <<'MOT', <<"MOT", <<-MOT ; pas <<<) reste dans le maillon
 * qui l'ouvre, corps et ligne delimiteuse compris ; aucun separateur n'agit dans le corps.
 */
const RE_HEREDOC = /^<<(-?)[ \t]*(?:'([^'\n]*)'|"([^"\n]*)"|([^\s;&|<>()'"]+))/;
function maillons(commande) {
  const out = [];
  let cur = { texte: '' };
  let q = null;
  let ouverts = [];
  const couper = () => {
    out.push(cur);
    cur = { texte: '' };
  };
  for (let i = 0; i < commande.length; i += 1) {
    const c = commande[i];
    if (q !== null) {
      cur.texte += c;
      if (c === q) q = null;
      continue;
    }
    if (commande.startsWith('<<<', i)) {
      cur.texte += '<<<';
      i += 2;
      continue;
    }
    if (commande.startsWith('<<', i)) {
      const m = RE_HEREDOC.exec(commande.slice(i));
      if (m !== null) {
        const mot = m[2] !== undefined ? m[2] : m[3] !== undefined ? m[3] : m[4];
        ouverts.push({ mot, tab: m[1] === '-', maillon: cur });
        cur.texte += m[0];
        i += m[0].length - 1;
        continue;
      }
    }
    if (c === '"' || c === "'") {
      q = c;
      cur.texte += c;
      continue;
    }
    const deux = commande.slice(i, i + 2);
    if (deux === '&&' || deux === '||') {
      couper();
      i += 1;
      continue;
    }
    if (c === '\n' && ouverts.length > 0) {
      // Fin de la ligne d'ouverture : chaque corps, dans l'ordre, rejoint le maillon qui l'a ouvert.
      let j = i + 1;
      for (const h of ouverts) {
        const corps = [];
        while (j <= commande.length) {
          const fin = commande.indexOf('\n', j);
          const ligne = commande.slice(j, fin < 0 ? commande.length : fin);
          j = fin < 0 ? commande.length + 1 : fin + 1;
          corps.push(ligne);
          if ((h.tab ? ligne.replace(/^\t+/, '') : ligne) === h.mot) break;
        }
        h.maillon.texte = h.maillon.texte.trimEnd() + '\n' + corps.join('\n');
      }
      ouverts = [];
      couper();
      i = j - 1;
      continue;
    }
    if (c === ';' || c === '|' || c === '\n') {
      couper();
      continue;
    }
    cur.texte += c;
  }
  couper();
  return out.map((m) => m.texte.trim()).filter((m) => m.length > 0);
}

const desechapper = (s) => s.replace(/\\(.)/g, '$1');

/** Rapport TAP (node:test) : tests feuilles dans l'ordre du rapport, et le resume. */
function lireTap(texte) {
  const lignes = texte.split(/\r?\n/);
  const entrees = [];
  let total = null;
  let echecs = null;
  for (let i = 0; i < lignes.length; i += 1) {
    const l = lignes[i];
    const r = /^# tests (\d+)\s*$/.exec(l);
    if (r !== null) total = Number(r[1]);
    const f = /^# fail (\d+)\s*$/.exec(l);
    if (f !== null) echecs = Number(f[1]);
    const m = /^(\s*)(not ok|ok)\s+\d+(?:\s+-\s+(.*?))?(\s+#\s+(?:SKIP|TODO)\b.*)?\s*$/i.exec(l);
    if (m === null) continue;
    const retrait = m[1];
    const e = { nom: desechapper(m[3] === undefined ? '' : m[3]), echec: m[2].toLowerCase() === 'not ok', directive: m[4] !== undefined, champs: {} };
    if (lignes[i + 1] === retrait + '  ---') {
      const k = retrait.length + 2;
      let j = i + 2;
      for (; j < lignes.length && lignes[j] !== retrait + '  ...'; j += 1) {
        const lj = lignes[j];
        if (lj.length <= k || lj.slice(0, k).trim() !== '' || lj[k] === ' ') continue;
        const c = /^([A-Za-z_]+):\s?(.*)$/.exec(lj.slice(k));
        if (c === null) continue;
        let v = c[2];
        if ((v === '|-' || v === '|' || v === '>-' || v === '>') && j + 1 < lignes.length) v = lignes[j + 1].trim();
        e.champs[c[1]] = v;
      }
      i = j;
    }
    entrees.push(e);
  }
  const feuilles = entrees.filter((e) => e.champs.type !== "'suite'" && e.champs.type !== 'suite');
  const rouges = feuilles.filter((e) => e.echec && !e.directive);
  return { total: total === null ? feuilles.length : total, echecs: echecs === null ? rouges.length : echecs, rouges, lu: entrees.length > 0 || total !== null };
}

function ligneEchec(e) {
  const c = e.champs;
  if (c.expected !== undefined && c.actual !== undefined) return '- ' + e.nom + ' : attendu ' + c.expected + ', obtenu ' + c.actual;
  if (c.error !== undefined && c.error !== '') return '- ' + e.nom + ' : ' + c.error;
  return '- ' + e.nom;
}

/** Message de II.5, borne : plus grand prefixe des lignes d'echec qui tient. */
function message(entete, echecs, chaine) {
  const fin = chaine === null ? [] : [chaine];
  const avec = (k) => {
    const reste = echecs.length - k;
    return [entete, ...echecs.slice(0, k), ...(reste > 0 ? ['- … et ' + String(reste) + ' autre(s) échec(s) non détaillé(s).'] : []), ...fin].join('\n');
  };
  const base = octets(entete) + fin.reduce((s, x) => s + 1 + octets(x), 0);
  let somme = 0;
  let meilleur = 0;
  for (let k = 1; k <= echecs.length; k += 1) {
    somme += 1 + octets(echecs[k - 1]);
    const reste = echecs.length - k;
    const troncature = reste > 0 ? 1 + octets('- … et ' + String(reste) + ' autre(s) échec(s) non détaillé(s).') : 0;
    if (base + somme + troncature <= MAX_OCTETS) meilleur = k;
  }
  return avec(meilleur);
}

let entree = {};
try {
  entree = JSON.parse(readFileSync(0, 'utf8'));
} catch {
  entree = {};
}
if (entree === null || typeof entree !== 'object') entree = {};
if (typeof entree.tool_name === 'string' && entree.tool_name !== 'Bash') process.exit(0);
const ti = entree.tool_input !== null && typeof entree.tool_input === 'object' ? entree.tool_input : {};
const commande = typeof ti.command === 'string' ? ti.command : '';
const ms = maillons(commande);
const iTests = ms.findIndex((m) => RE_TESTS.test(m));
if (iTests < 0) process.exit(0);
const maillonTests = ms[iTests];
const autres = ms.filter((_, i) => i !== iTests);
const cwd = typeof entree.cwd === 'string' && entree.cwd !== '' ? entree.cwd : process.cwd();

const t0 = process.hrtime.bigint();
let envTests = process.env;
try {
  const v = JSON.parse(readFileSync(SERVICE_ENV, 'utf8'));
  if (v !== null && typeof v === 'object' && !Array.isArray(v)) {
    envTests = { ...process.env };
    for (const [k, x] of Object.entries(v)) if (typeof x === 'string') envTests[k] = x;
  }
} catch {
  /* aucun service declare pour la trajectoire : environnement de la session seul */
}
const r = spawnSync('sh', ['-c', maillonTests], { cwd, env: envTests, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], maxBuffer: 256 * 1024 * 1024, timeout: 840000 });
const duree = Math.max(1, Math.round(Number(process.hrtime.bigint() - t0) / 1e6));
const sortie = r.stdout === null || r.stdout === undefined ? '' : r.stdout;
const erreurs = r.stderr === null || r.stderr === undefined ? '' : r.stderr;
let tap = lireTap(sortie);
if (!tap.lu) tap = lireTap(sortie + '\n' + erreurs);
const code = r.status;

let entete;
let lignesEchec = [];
let issue;
if (!tap.lu || tap.total === 0) {
  issue = code === 0 ? 'pass' : 'fail';
  entete = code === 0 ? 'Tests exécutés par le hook : 0/0 passent.' : 'Tests exécutés par le hook : la commande de tests a échoué (code ' + String(code) + ') sans rapport de tests lisible.';
} else if (tap.echecs > 0) {
  issue = 'fail';
  entete = 'Tests exécutés par le hook : ' + String(tap.echecs) + '/' + String(tap.total) + ' échouent.';
  lignesEchec = tap.rouges.map(ligneEchec);
} else if (code !== 0) {
  issue = 'fail';
  entete = 'Tests exécutés par le hook : ' + String(tap.total) + '/' + String(tap.total) + ' passent, mais le lanceur sort avec le code ' + String(code) + '.';
} else {
  issue = 'pass';
  entete = 'Tests exécutés par le hook : ' + String(tap.total) + '/' + String(tap.total) + ' passent.';
}
const chaine = autres.length === 0 ? null : 'Commandes chaînées non lancées, à lancer à part : ' + autres.map((c) => ACCENT + c + ACCENT).join(', ') + '.';
const raison = message(entete, lignesEchec, chaine);

try {
  mkdirSync(APPELS, { recursive: true });
  const nom = String(Date.now()) + '-' + String(process.pid) + '-' + randomBytes(4).toString('hex');
  const tmp = join(APPELS, '.' + nom + '.tmp');
  writeFileSync(tmp, JSON.stringify({
    session_id: typeof entree.session_id === 'string' ? entree.session_id : '',
    tool_use_id: typeof entree.tool_use_id === 'string' ? entree.tool_use_id : '',
    command: commande,
    test_command: maillonTests,
    chained_lost: autres,
    outcome: issue,
    tests_total: tap.lu ? tap.total : 0,
    tests_failed: tap.lu ? tap.echecs : 0,
    duration_ms: duree,
    exit_code: code,
    message: raison,
  }));
  renameSync(tmp, join(APPELS, nom + '.json'));
} catch {
  /* le blocage ne depend jamais de la consignation */
}
process.stdout.write(JSON.stringify({ hookSpecificOutput: { hookEventName: 'PreToolUse', permissionDecision: 'deny', permissionDecisionReason: raison } }));
process.exit(0);
`

/* ══════════════════════════════════════ installation par le moteur ═════ */

export interface TestHookInstall {
  /** Dossier du hook de la trajectoire (absolu, hors de l'espace). */
  readonly dir: string
  readonly script: string
  readonly callsDir: string
}

/** T93 : chemin du fichier des variables du service d'une installation. */
export function testHookServiceEnvFile(install: TestHookInstall): string {
  return path.join(install.dir, TEST_HOOK_SERVICE_ENV_FILENAME)
}

/** Dossier du hook d'une trajectoire : `<racine>/.bench-test-hook/<sous-dossier>`
 *  (meme sous-dossier, donc meme hachage stable, que l'espace de travail). */
export function testHookInstallFor(candidateWorkspaceRoot: string, workspaceSubdir: string): TestHookInstall {
  const dir = path.resolve(candidateWorkspaceRoot, TEST_HOOK_ROOT_DIRNAME, workspaceSubdir)
  return { dir, script: path.join(dir, TEST_HOOK_SCRIPT_FILENAME), callsDir: path.join(dir, TEST_HOOK_CALLS_DIRNAME) }
}

const shellQuote = (s: string): string => `'${s.replace(/'/g, `'\\''`)}'`

/** Le texte de `<espace>/.claude/settings.json` (II.2), fonction de la seule
 *  installation : le meme pour toutes les sessions de la trajectoire. */
export function testHookProjectSettings(install: TestHookInstall): string {
  const command = `${shellQuote(process.execPath)} ${shellQuote(install.script)}`
  const settings = {
    hooks: {
      PreToolUse: [{ matcher: 'Bash', hooks: [{ type: 'command', command, timeout: TEST_HOOK_TIMEOUT_S }] }],
    },
  }
  return `${JSON.stringify(settings, null, 2)}\n`
}

const EXCLUDE_LINE = '/.claude/'

/** `.claude/` hors de git : `.git/info/exclude`, et retire de l'index s'il y etait. */
function excludeClaudeDirFromGit(workspaceDir: string): void {
  const gitDir = path.join(workspaceDir, '.git')
  if (!fs.existsSync(gitDir)) return
  const exclude = path.join(gitDir, 'info', 'exclude')
  fs.mkdirSync(path.dirname(exclude), { recursive: true })
  const current = fs.existsSync(exclude) ? fs.readFileSync(exclude, 'utf8') : ''
  if (!current.split(/\r?\n/).includes(EXCLUDE_LINE)) {
    fs.writeFileSync(exclude, `${current}${current === '' || current.endsWith('\n') ? '' : '\n'}${EXCLUDE_LINE}\n`)
  }
  try {
    execFileSync('git', ['rm', '-r', '--cached', '--quiet', '--ignore-unmatch', '--', '.claude'], {
      cwd: workspaceDir,
      stdio: ['ignore', 'ignore', 'ignore'],
    })
  } catch {
    /* index illisible : l'exclusion suffit aux fichiers non suivis */
  }
}

/** II.2 : script hors de l'espace, `.claude/settings.json` retabli a l'identique,
 *  `.claude/` exclu de git, consignations d'une session precedente retirees. */
export function installTestHook(workspaceDir: string, install: TestHookInstall): void {
  fs.mkdirSync(install.dir, { recursive: true })
  fs.writeFileSync(install.script, TEST_HOOK_SCRIPT, { mode: 0o755 })
  fs.chmodSync(install.script, 0o755)
  fs.rmSync(install.callsDir, { recursive: true, force: true })
  fs.mkdirSync(install.callsDir, { recursive: true })
  const claudeDir = path.join(workspaceDir, '.claude')
  const settings = path.join(claudeDir, 'settings.json')
  // Un `.claude` remplace par un fichier (ou un lien) par le candidat est retire.
  try {
    const st = fs.lstatSync(claudeDir)
    if (!st.isDirectory()) fs.rmSync(claudeDir, { force: true, recursive: true })
  } catch {
    /* absent */
  }
  fs.mkdirSync(claudeDir, { recursive: true })
  try {
    const st = fs.lstatSync(settings)
    if (!st.isFile()) fs.rmSync(settings, { force: true, recursive: true })
  } catch {
    /* absent */
  }
  fs.writeFileSync(settings, testHookProjectSettings(install))
  excludeClaudeDirFromGit(workspaceDir)
}

/* ══════════════════════════════════ memoire de la CLI (II.8) ═══════════ */

/** `"autoMemoryEnabled": false` a la racine de `$CLAUDE_CONFIG_DIR/settings.json`,
 *  les autres cles preservees. */
export function writeAutoMemoryDisabled(claudeConfigDir: string): void {
  const file = path.join(claudeConfigDir, 'settings.json')
  let settings: Record<string, unknown> = {}
  if (fs.existsSync(file)) {
    try {
      const v = JSON.parse(fs.readFileSync(file, 'utf8')) as unknown
      if (v !== null && typeof v === 'object' && !Array.isArray(v)) settings = v as Record<string, unknown>
    } catch {
      /* illisible : remplace par un objet neuf */
    }
  }
  settings['autoMemoryEnabled'] = false
  fs.mkdirSync(claudeConfigDir, { recursive: true })
  fs.writeFileSync(file, `${JSON.stringify(settings, null, 2)}\n`)
}

const PURGED_DIRNAMES = new Set(['memory', 'tool-results'])

/** Retire tout dossier `memory` ou `tool-results` sous `$CLAUDE_CONFIG_DIR/projects/`. */
export function purgeCliMemory(claudeConfigDir: string): void {
  const walk = (dir: string): void => {
    let entries: fs.Dirent[]
    try {
      entries = fs.readdirSync(dir, { withFileTypes: true })
    } catch {
      return
    }
    for (const e of entries) {
      const p = path.join(dir, e.name)
      if (PURGED_DIRNAMES.has(e.name)) {
        fs.rmSync(p, { recursive: true, force: true, maxRetries: 3 })
      } else if (e.isDirectory()) {
        walk(p)
      }
    }
  }
  walk(path.join(claudeConfigDir, 'projects'))
}

/** Reglages locaux du projet, lus par la CLI (dont `disableAllHooks`). */
export const PROJECT_LOCAL_SETTINGS = path.join('.claude', 'settings.local.json')

/** II.2 (durcissement) : `<espace>/.claude/settings.local.json` absent, quel
 *  qu'il soit (fichier, lien ou dossier), avant chaque session, dans tous les
 *  bras. Un `.claude` qui n'est pas un dossier ne peut pas le contenir ; il
 *  n'est pas touche ici (le hook, s'il y en a un, le retablit). */
export function removeProjectLocalSettings(workspaceDir: string): void {
  const claudeDir = path.join(workspaceDir, '.claude')
  try {
    if (!fs.lstatSync(claudeDir).isDirectory()) return
  } catch {
    return
  }
  fs.rmSync(path.join(workspaceDir, PROJECT_LOCAL_SETTINGS), { recursive: true, force: true, maxRetries: 3 })
}

/** Avant chaque session du candidat (livraison et correction, tous bras). */
export function prepareCandidateSessionConfig(input: {
  readonly workspaceDir: string
  readonly claudeConfigDir: string
  readonly testHook: TestHookInstall | null
}): void {
  writeAutoMemoryDisabled(input.claudeConfigDir)
  purgeCliMemory(input.claudeConfigDir)
  removeProjectLocalSettings(input.workspaceDir)
  if (input.testHook !== null) installTestHook(input.workspaceDir, input.testHook)
}

/* ══════════════════════════════════════════ grand livre (II.6) ═════════ */

interface HookCallRecord {
  readonly session_id: string
  readonly tool_use_id: string
  readonly command: string
  readonly test_command: string
  readonly chained_lost: readonly string[]
  readonly outcome: string
  readonly tests_total: number
  readonly tests_failed: number
  readonly duration_ms: number
  readonly message: string
}

function readHookCalls(callsDir: string): { files: string[]; records: HookCallRecord[] } {
  let names: string[]
  try {
    names = fs.readdirSync(callsDir).filter((n) => n.endsWith('.json') && !n.startsWith('.')).sort()
  } catch {
    return { files: [], records: [] }
  }
  const files: string[] = []
  const records: HookCallRecord[] = []
  for (const n of names) {
    const f = path.join(callsDir, n)
    files.push(f)
    try {
      const v = JSON.parse(fs.readFileSync(f, 'utf8')) as Record<string, unknown>
      const str = (x: unknown): string => (typeof x === 'string' ? x : '')
      const int = (x: unknown): number => (typeof x === 'number' && Number.isFinite(x) ? Math.trunc(x) : 0)
      records.push({
        session_id: str(v['session_id']),
        tool_use_id: str(v['tool_use_id']),
        command: str(v['command']),
        test_command: str(v['test_command']),
        chained_lost: Array.isArray(v['chained_lost']) ? v['chained_lost'].filter((x): x is string => typeof x === 'string') : [],
        outcome: str(v['outcome']),
        tests_total: int(v['tests_total']),
        tests_failed: int(v['tests_failed']),
        duration_ms: Math.max(1, int(v['duration_ms'])),
        message: str(v['message']),
      })
    } catch {
      /* consignation illisible : ignoree */
    }
  }
  return { files, records }
}

function socketDir(): string {
  const h = process.env['PGHOST']
  if (h !== undefined && h.startsWith('/') && fs.existsSync(h)) return h
  return '/var/run/postgresql'
}

function dsnFor(db: string): string {
  const user = process.env['PGUSER'] ?? os.userInfo().username
  return `postgresql://${encodeURIComponent(user)}@/${encodeURIComponent(db)}?host=${encodeURIComponent(socketDir())}`
}

function runPsqlScript(db: string, sql: string): void {
  try {
    execFileSync('psql', ['-tAqX', '-v', 'ON_ERROR_STOP=1', '-d', dsnFor(db), '-f', '-'], {
      input: sql,
      encoding: 'utf8',
      maxBuffer: PSQL_MAX_BUFFER,
      timeout: 120_000,
      stdio: ['pipe', 'pipe', 'pipe'],
    })
  } catch (e) {
    const err = e as { stdout?: string; stderr?: string; message?: string }
    throw new Error(`test-hook.psql(${db}) a échoué : ${(err.stdout ?? '') + (err.stderr ?? '') + (err.message ?? '')}`.slice(0, 800))
  }
}

const lit = (s: string): string => `'${s.replace(/'/g, "''")}'`

const SCHEMA_SQL = `
CREATE TABLE IF NOT EXISTS ${TEST_HOOK_CALLS_TABLE} (
  session_id text NOT NULL,
  tool_use_id text NOT NULL,
  campaign_id text,
  command text NOT NULL,
  test_command text NOT NULL,
  chained_lost jsonb NOT NULL,
  outcome text NOT NULL,
  tests_total integer NOT NULL,
  tests_failed integer NOT NULL,
  duration_ms integer NOT NULL,
  message text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
`

export function ensureTestHookCallsTable(db: string): void {
  runPsqlScript(db, SCHEMA_SQL)
}

/** Persiste les appels interceptes consignes par le hook pendant la session,
 *  une ligne par appel, puis retire leurs consignations. */
export function persistTestHookCalls(db: string, campaignId: string, install: TestHookInstall): number {
  const { files, records } = readHookCalls(install.callsDir)
  const parts: string[] = [SCHEMA_SQL]
  if (records.length > 0) {
    parts.push('BEGIN;')
    for (const r of records) {
      parts.push(
        `INSERT INTO ${TEST_HOOK_CALLS_TABLE}(session_id, tool_use_id, campaign_id, command, test_command, chained_lost, outcome, tests_total, tests_failed, duration_ms, message) VALUES (` +
          `${lit(r.session_id)}, ${lit(r.tool_use_id)}, ${lit(campaignId)}, ${lit(r.command)}, ${lit(r.test_command)}, ` +
          `${lit(JSON.stringify(r.chained_lost))}::jsonb, ${lit(r.outcome)}, ${String(r.tests_total)}, ${String(r.tests_failed)}, ` +
          `${String(r.duration_ms)}, ${lit(r.message)});`,
      )
    }
    parts.push('COMMIT;')
  }
  runPsqlScript(db, parts.join('\n'))
  for (const f of files) fs.rmSync(f, { force: true })
  return records.length
}
