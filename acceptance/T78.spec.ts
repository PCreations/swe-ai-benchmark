/**
 * acceptance/T78.spec.ts — suite d'acceptation de la tache T78.
 *
 * Cas requis (verification/cases.extensions.lock.json, gele) :
 *   T78.A1 behaviour — lancee par `bench pilot-conduct --provider claude-cli
 *                      --live` avec le faux executable `claude`, chaque session
 *                      recoit un environnement dont chaque variable appartient
 *                      a la liste blanche declaree par le banc, et aucune
 *                      variable `CLAUDECODE`, `CLAUDE_CODE_*`, `GH_TOKEN`,
 *                      `GITHUB_TOKEN`, `ANTHROPIC_API_KEY` ou
 *                      `ANTHROPIC_AUTH_TOKEN`, meme quand l'appelant les a
 *                      definies
 *   T78.A2 behaviour — chaque session recoit un `CLAUDE_CONFIG_DIR` propre a sa
 *                      trajectoire, identique d'une periode a l'autre de la
 *                      trajectoire, distinct entre deux trajectoires, et situe
 *                      hors du depot du banc et hors de l'espace de travail du
 *                      candidat
 *   T78.A3 refusal   — une racine d'espaces de travail situee dans le depot du
 *                      banc ou dans l'un de ses sous-repertoires est refusee
 *                      avant toute session, et le refus nomme le chemin
 *
 * ─────────────────────────────────────────────────────────────────────── I
 * D'OU CETTE SUITE TIENT CE QU'ELLE OBSERVE
 *
 * T78 est une tache d'extension ; sa carte (docs/specs/T78.md) epingle ADR-022
 * L58-64. Le contrat derive :
 *   - d'ADR-022 « Ce que le passage court a montre », point 1 : le candidat
 *     heritait de l'environnement COMPLET de la session qui l'orchestre
 *     (identifiant de session, en-tetes de commit, jetons GitHub) et son espace
 *     de travail, sous `.bench/` dans le depot du banc, lui donnait acces au
 *     `CLAUDE.md` du banc et aux racines de reference ; le banc ne retirait que
 *     `ANTHROPIC_API_KEY` et `ANTHROPIC_AUTH_TOKEN` ;
 *   - d'ADR-022 decision 1 : environnement construit a partir d'une liste
 *     blanche declaree par le banc, « jamais par soustraction de
 *     l'environnement ambiant » ; `CLAUDE_CONFIG_DIR` propre a la trajectoire ;
 *     espace de travail qui ne peut pas se trouver dans le depot du banc ;
 *   - d'ADR-022 L64 : PostgreSQL, le stockage objet et le faux executable
 *     `claude` sont requis ; aucun appel reel.
 * Socle REPRIS des suites prouvees, sans le reinventer : acceptance/T76.spec.ts
 * (pilot-conduct claude-cli sur F-PLATFORM, base PostgreSQL reelle par pilote,
 * module de derivation t76-two-arms-derive.mjs, garde `verifierFauxEnTetePath`)
 * et acceptance/T47.spec.ts (chargement de packages/agents).
 * Aveuglement PROCEDURAL (ADR-001) : aucune implementation de T78 n'existait a
 * l'ecriture ; aucune valeur attendue n'est tiree du code existant.
 *
 * ─────────────────────────────────────────────────────────────────────── II
 * CONTRAT FIXE ICI (ADR-022 ne fixe pas de noms)
 *
 * 1. LA LISTE BLANCHE DECLAREE est exportee par `@bench/agents` (le paquet qui
 *    lance `claude -p`) sous le nom CANDIDATE_SESSION_ENV_ALLOWLIST : un
 *    tableau (eventuellement gele) de textes non vides, chacun soit un NOM
 *    EXACT de variable, soit un PREFIXE termine par une seule `*` finale
 *    (`FOO_*` admet tout nom qui commence par `FOO_`). Aucune autre forme.
 *    Une variable « appartient a la liste blanche » si un element l'admet.
 *    La liste ne doit admettre AUCUN nom interdit par A1, ni les sondes de
 *    l'orchestrateur de III (`T78_SONDE_ORCHESTRATEUR`, `BENCH_T78_LEAK_PROBE`)
 *    — une liste qui les admettrait (`*`, `BENCH_*`...) serait une soustraction
 *    deguisee : la configuration du banc (BENCH_CALIBRATION_DIR, ...) est celle
 *    de l'orchestrateur, pas celle du candidat.
 *    NOTE POUR L'IMPLEMENTEUR : le faux executable de cette suite est pilote
 *    par des variables `BENCH_FAKE_CLAUDE_*` (son enregistrement d'environnement
 *    compris) ; la liste doit donc admettre ce prefixe, sans quoi aucune
 *    session n'est observable et A1/A2 rougissent. Elle doit aussi admettre ce
 *    dont le faux a besoin pour demarrer (`PATH`, l'en-tete `#!/usr/bin/env
 *    node` le resout) et, bien sur, `CLAUDE_CONFIG_DIR`.
 *
 * 2. L'OBSERVATION. Le faux `claude` (acceptance/fixtures/claude-cli/bin/claude,
 *    extension ADDITIVE de T78 : BENCH_FAKE_CLAUDE_ENV_RECORD_DIR) ecrit, pour
 *    chaque session, les NOMS de toutes les variables recues (jamais leurs
 *    valeurs, qui peuvent etre des secrets de l'orchestrateur reel), son cwd,
 *    la valeur de CLAUDE_CONFIG_DIR, et les noms des variables dont la VALEUR
 *    contient la sentinelle aleatoire de cette suite
 *    (BENCH_FAKE_CLAUDE_ENV_RECORD_SENTINEL) : une fuite sous un autre nom.
 *
 * 3. LE PILOTE. Manifeste acceptance/fixtures/pilot-longitudinal/
 *    manifest-t78-claude-cli-f-platform-isolation.json : F-PLATFORM, deux bras
 *    (une trajectoire chacun), 2 periodes — 4 sessions, le plus petit pilote ou
 *    une trajectoire a deux sessions et ou deux trajectoires coexistent. Le
 *    candidat est celui du module de derivation de T76 (le candidat de
 *    reference de T74). Registre de calibrations : celui par defaut (T77 II.2,
 *    BENCH_CALIBRATION_DIR retiree, comme T76). Une TRAJECTOIRE est identifiee
 *    par l'espace de travail de ses sessions (cwd reel, T49/T73 : la meme
 *    trajectoire conserve son depot d'une periode a l'autre).
 *
 * 4. L'ENVIRONNEMENT AMBIANT (celui de `bench pilot-conduct`) DEFINIT, a des
 *    valeurs portant la sentinelle : CLAUDECODE, CLAUDE_CODE_SESSION_ID,
 *    CLAUDE_CODE_REMOTE, CLAUDE_CODE_ENTRYPOINT, CLAUDE_CODE_T78_SONDE,
 *    GH_TOKEN, GITHUB_TOKEN, ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN,
 *    T78_SONDE_ORCHESTRATEUR, BENCH_T78_LEAK_PROBE ; et CLAUDE_CONFIG_DIR, le
 *    repertoire de configuration « de l'orchestrateur » (jetable, hors depot) :
 *    le transmettre ferait partager une meme configuration aux deux
 *    trajectoires (A2).
 *
 * ────────────────────────────────────────────────────────────────────── III
 * CE QUE CHAQUE CAS ASSERTE
 *
 *   A1 — le pilote reussit (code 0) avec 4 sessions enregistrees ; la liste
 *        blanche est exportee et bien formee (II.1) et n'admet aucun nom
 *        interdit ni sonde ; pour chaque session : aucun nom interdit (dont
 *        tout `CLAUDE_CODE_*`, y compris herite de l'environnement reel du
 *        lanceur), aucune sonde, chaque nom admis par la liste, aucune valeur
 *        portant la sentinelle.
 *   A2 — sur le meme pilote : deux espaces de travail, deux sessions chacun ;
 *        chaque session a un CLAUDE_CONFIG_DIR absolu ; identique entre les
 *        sessions d'une trajectoire ; distinct entre trajectoires ; different
 *        de celui de l'orchestrateur ; son chemin reel hors du depot du banc et
 *        hors de tout espace de travail du pilote.
 *   A3 — deux racines dans le depot : `<depot>/.bench/t78-<run>/ws` (un
 *        sous-repertoire, comme l'espace de travail du passage court) et un
 *        lien symbolique hors depot qui pointe sous `<depot>/.bench/` (le
 *        chemin REEL est dans le depot). Pour chacune : code non nul, aucune
 *        session du faux `claude`, rien de cree sous la racine, et la sortie
 *        (stdout+stderr) nomme le chemin donne ou son chemin reel.
 *
 * ─────────────────────────────────────────────────────────────────────── IV
 * CONTROLES NEGATIFS
 *
 *   A1 : le pilote doit avoir produit des sessions (sinon « aucune variable
 *        interdite » serait creux) ; la sentinelle est bien posee dans
 *        l'environnement ambiant.
 *   A2 : deux trajectoires distinctes observees (sinon « distinct » serait
 *        creux), deux sessions par trajectoire (sinon « identique » le serait).
 *   A3 : les racines hors depot de A1/A2 sont acceptees (le refus n'est pas
 *        un refus de tout) — A3 relance donc le pilote de A1/A2 si besoin et
 *        exige qu'il ait reussi.
 *
 * ─────────────────────────────────────────────────────────────────────── V
 * CE QUE CETTE SUITE NE PROUVE PAS
 *
 *  • Que CLAUDE_CONFIG_DIR soit vierge au depart (ADR-022 decision 1) : la
 *    carte ne l'exige pas ; le faux enregistre seulement le nombre d'entrees.
 *  • Le comportement de la vraie CLI : elle n'est JAMAIS invoquee (garde
 *    `verifierFauxEnTetePath`, reprise de T47/.../T76).
 *
 * DUREE : domine par la notation de T74 sur 3 pilotes de 4 periodes au plus.
 */

import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { randomBytes, randomUUID } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { fileURLToPath, pathToFileURL } from 'node:url';

const PROC_TIMEOUT_MS = 1_800_000;
const CASE_TIMEOUT_MS = 3_600_000;
const BUILD_TIMEOUT_MS = 600_000;

const TRAJECTOIRES = 2;
const PERIODES = 2;
const SESSIONS_ATTENDUES = TRAJECTOIRES * PERIODES;

type Json = Record<string, unknown>;

/* ────────────────────────────────────────────────────────────────── socle
 * commun — REPRIS de acceptance/T76.spec.ts. */

function findRepoRoot(): string {
  let dir: string;
  try {
    dir = path.dirname(fileURLToPath(import.meta.url));
  } catch {
    dir = process.cwd();
  }
  for (let i = 0; i < 12; i += 1) {
    if (fs.existsSync(path.join(dir, '.git')) || fs.existsSync(path.join(dir, 'pnpm-workspace.yaml'))) {
      return dir;
    }
    const parent = path.dirname(dir);
    if (parent === dir) break;
    dir = parent;
  }
  return process.cwd();
}
const REPO = findRepoRoot();

function rendu(v: unknown, profondeur = 0, vus: Set<unknown> = new Set()): string {
  if (profondeur > 10) return '"…"';
  if (v === null) return 'null';
  if (v === undefined) return 'undefined';
  const t = typeof v;
  if (t === 'string') return JSON.stringify(v);
  if (t === 'number' || t === 'boolean' || t === 'bigint') return String(v);
  if (t === 'symbol') return String(v);
  if (t === 'function') return `[fonction ${(v as { name?: string }).name ?? ''}]`;
  if (vus.has(v)) return '"[cycle]"';
  vus.add(v);
  if (v instanceof Error) return `${v.name}: ${v.message}`;
  if (Array.isArray(v)) return `[${v.map((x) => rendu(x, profondeur + 1, vus)).join(',')}]`;
  const o = v as Json;
  return `{${Object.keys(o)
    .map((k) => `${JSON.stringify(k)}:${rendu(o[k], profondeur + 1, vus)}`)
    .join(',')}}`;
}
const court = (s: string, n = 900): string => (s.length <= n ? s : `${s.slice(0, n)}…`);

function exige(condition: boolean, sain: string, defaut: string): void {
  expect(condition ? sain : court(defaut, 6000)).toBe(sain);
}
/** Une liste de defauts doit etre vide ; sinon le cas rougit en les nommant. */
function aucunDefaut(defauts: string[], sain: string): void {
  const n = defauts.length;
  exige(n === 0, sain, `${String(n)} DEFAUT(S) : ${defauts.slice(0, 40).join(' || ')}${n > 40 ? ' || …' : ''}`);
}

/** Chemin REEL d'un chemin peut-etre inexistant : realpath du plus proche ancetre existant. */
function cheminReel(p: string): string {
  const abs = path.resolve(p);
  let tete = abs;
  const reste: string[] = [];
  for (let i = 0; i < 200; i += 1) {
    if (fs.existsSync(tete)) {
      return path.join(fs.realpathSync(tete), ...reste.reverse());
    }
    const parent = path.dirname(tete);
    if (parent === tete) break;
    reste.push(path.basename(tete));
    tete = parent;
  }
  return abs;
}
/** `enfant` est `parent` ou se trouve sous lui (chemins reels). */
function dansOuEgal(enfant: string, parent: string): boolean {
  const rel = path.relative(cheminReel(parent), cheminReel(enfant));
  return rel === '' || (!rel.startsWith('..') && !path.isAbsolute(rel));
}
const DEPOT_REEL = cheminReel(REPO);

/* ════════════════════════════════════ PostgreSQL REEL (ADR-022 L64) */

const RUN = `t78_${process.pid.toString(36)}_${Date.now().toString(36)}`;

const SOCKET_DIR = ((): string => {
  const h = process.env.PGHOST;
  if (h !== undefined && h.startsWith('/') && fs.existsSync(h)) return h;
  return '/var/run/postgresql';
})();
const PG_USER = process.env.PGUSER ?? os.userInfo().username;

function dsnFor(db: string): string {
  return `postgresql://${encodeURIComponent(PG_USER)}@/${encodeURIComponent(db)}?host=${encodeURIComponent(SOCKET_DIR)}`;
}
function psql(db: string, sql: string): { ok: boolean; out: string } {
  try {
    const out = execFileSync('psql', ['-tAqX', '-v', 'ON_ERROR_STOP=1', '-d', dsnFor(db), '-c', sql], {
      encoding: 'utf8',
      timeout: 120_000,
      maxBuffer: 64 * 1024 * 1024,
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    return { ok: true, out: out.trim() };
  } catch (e) {
    const err = e as { stdout?: string; stderr?: string; message?: string };
    return { ok: false, out: `${err.stdout ?? ''}${err.stderr ?? ''}${err.message ?? ''}`.trim() };
  }
}
const ADMIN_DB = ((): string => {
  for (const cand of ['postgres', PG_USER, 'template1']) {
    if (psql(cand, 'SELECT 1').ok) return cand;
  }
  return 'postgres';
})();

const BASES_CREEES: string[] = [];
const REPERTOIRES_CREES: string[] = [];

function creerBase(suffixe: string): string {
  const nom = `bench_${RUN}_${suffixe}`.toLowerCase().slice(0, 60);
  psql(ADMIN_DB, `DROP DATABASE IF EXISTS "${nom}" WITH (FORCE)`);
  const r = psql(ADMIN_DB, `CREATE DATABASE "${nom}"`);
  exige(r.ok, 'base-postgresql-creee', `POSTGRESQL-INDISPONIBLE ${nom} : ${court(r.out, 400)}`);
  BASES_CREEES.push(nom);
  return nom;
}

function repertoireJetable(prefixe: string): string {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), `t78-${prefixe}-`));
  REPERTOIRES_CREES.push(d);
  return d;
}

afterAll(() => {
  for (const db of BASES_CREEES) psql(ADMIN_DB, `DROP DATABASE IF EXISTS "${db}" WITH (FORCE)`);
  for (const dir of REPERTOIRES_CREES) {
    try {
      fs.rmSync(dir, { recursive: true, force: true });
    } catch {
      /* best effort */
    }
  }
});

/* ─────────────────────────────── la commande, observee comme un PROCESSUS */

function entreesCli(): { label: string; argv: string[] }[] {
  const out: { label: string; argv: string[] }[] = [];
  const dir = path.join(REPO, 'apps', 'cli');
  const ajouter = (label: string, f: string): void => {
    if (!fs.existsSync(f) || !fs.statSync(f).isFile()) return;
    if (out.some((c) => c.argv[0] === f)) return;
    out.push({ label, argv: [f] });
  };
  const manifest = path.join(dir, 'package.json');
  if (fs.existsSync(manifest)) {
    try {
      const j = JSON.parse(fs.readFileSync(manifest, 'utf8')) as Json;
      const bin = j.bin;
      if (typeof bin === 'string') ajouter('apps/cli:bin', path.resolve(dir, bin));
      else if (bin !== null && typeof bin === 'object') {
        for (const v of Object.values(bin as Json)) if (typeof v === 'string') ajouter('apps/cli:bin', path.resolve(dir, v));
      }
      if (typeof j.main === 'string') ajouter('apps/cli:main', path.resolve(dir, j.main));
    } catch {
      /* manifeste illisible : on retombe sur les chemins usuels */
    }
  }
  for (const rel of ['dist/index.js', 'dist/cli.js', 'bin/bench.js', 'index.js', 'src/index.ts']) {
    ajouter(`apps/cli:${rel}`, path.join(dir, rel));
  }
  ajouter('tools/bench', path.join(REPO, 'tools', 'bench'));
  return out;
}

type Tentative = { label: string; argv: string[]; exit: number | null; stdout: string; stderr: string };

function executer(argv: string[], env: NodeJS.ProcessEnv): { exit: number | null; stdout: string; stderr: string } {
  try {
    const stdout = execFileSync('node', argv, {
      cwd: REPO,
      encoding: 'utf8',
      timeout: PROC_TIMEOUT_MS,
      maxBuffer: 512 * 1024 * 1024,
      stdio: ['ignore', 'pipe', 'pipe'],
      env,
    });
    return { exit: 0, stdout, stderr: '' };
  } catch (e) {
    const err = e as { status?: number | null; stdout?: unknown; stderr?: unknown };
    return { exit: err.status ?? null, stdout: String(err.stdout ?? ''), stderr: String(err.stderr ?? '') };
  }
}

function jsonDeSortie(s: string): Json | null {
  const essai = (t: string): Json | null => {
    try {
      const v = JSON.parse(t) as unknown;
      return v !== null && typeof v === 'object' && !Array.isArray(v) ? (v as Json) : null;
    } catch {
      return null;
    }
  };
  const direct = essai(s.trim());
  if (direct !== null) return direct;
  const i = s.indexOf('{');
  const j = s.lastIndexOf('}');
  if (i >= 0 && j > i) {
    const bloc = essai(s.slice(i, j + 1));
    if (bloc !== null) return bloc;
  }
  for (const ligne of s.split('\n').reverse()) {
    const l = essai(ligne.trim());
    if (l !== null) return l;
  }
  return null;
}

let BUILD_TENTE = false;
function construireUneFois(tentatives: Tentative[]): void {
  if (BUILD_TENTE) return;
  BUILD_TENTE = true;
  try {
    execFileSync('pnpm', ['build'], {
      cwd: REPO,
      encoding: 'utf8',
      timeout: BUILD_TIMEOUT_MS,
      maxBuffer: 64 * 1024 * 1024,
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    tentatives.push({ label: 'pnpm build', argv: ['pnpm', 'build'], exit: 0, stdout: 'build ok', stderr: '' });
  } catch (e) {
    const err = e as { status?: number | null; stdout?: unknown; stderr?: unknown };
    tentatives.push({
      label: 'pnpm build',
      argv: ['pnpm', 'build'],
      exit: err.status ?? null,
      stdout: String(err.stdout ?? ''),
      stderr: String(err.stderr ?? ''),
    });
  }
}

type AppelCli = { resultat: Json | null; exit: number | null; tentatives: Tentative[] };

function lancer(sousCommande: string, drapeaux: string[], env: NodeJS.ProcessEnv): AppelCli {
  const tentatives: Tentative[] = [];
  let dernierExit: number | null = null;
  const essayer = (): Json | null => {
    for (const c of entreesCli()) {
      const argv = [...c.argv, sousCommande, ...drapeaux];
      const r = executer(argv, env);
      dernierExit = r.exit;
      const j = jsonDeSortie(r.stdout);
      tentatives.push({ label: c.label, argv, exit: r.exit, stdout: r.stdout, stderr: r.stderr });
      if (j !== null) return j;
    }
    return null;
  };
  const premier = essayer();
  if (premier !== null) return { resultat: premier, exit: dernierExit, tentatives };
  construireUneFois(tentatives);
  const second = essayer();
  return { resultat: second, exit: dernierExit, tentatives };
}

function messageEchec(label: string, appel: AppelCli): string {
  return `${label} : ${
    appel.tentatives
      .map((t) => `${t.label} [exit ${String(t.exit)}] ${court(`${t.stdout}${t.stderr}`, 600).split('\n').slice(0, 3).join(' / ')}`)
      .join(' | ') || 'aucune entree candidate dans apps/cli ni tools/bench'
  }`;
}

/* ════════════════════════ faux executable claude (reprise T47/.../T76) */

const CLAUDE_FIXTURE_BIN_DIR = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 'bin');
const CLAUDE_FIXTURE_BIN = path.join(CLAUDE_FIXTURE_BIN_DIR, 'claude');
const MODULE_DE_DERIVATION = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 't76-two-arms-derive.mjs');
const MANIFESTE = path.join(
  REPO, 'acceptance', 'fixtures', 'pilot-longitudinal', 'manifest-t78-claude-cli-f-platform-isolation.json',
);

/** Garde explicite — JAMAIS la vraie CLI (`/opt/node22/bin/claude` ou toute autre). */
function verifierFauxEnTetePath(env: NodeJS.ProcessEnv): void {
  const pathVal = env.PATH ?? '';
  const dirs = pathVal.split(path.delimiter).filter((d) => d.length > 0);
  let trouve: string | null = null;
  for (const d of dirs) {
    const cand = path.join(d, 'claude');
    if (fs.existsSync(cand)) {
      trouve = cand;
      break;
    }
  }
  exige(
    trouve !== null && path.resolve(trouve) === path.resolve(CLAUDE_FIXTURE_BIN),
    'claude-resout-vers-le-faux-executable-de-cette-suite',
    `DANGER-APPEL-REEL-POSSIBLE : claude resout vers ${rendu(trouve)}, attendu ${rendu(CLAUDE_FIXTURE_BIN)}`,
  );
}

/* ══════════════════════════ l'orchestrateur simule (II.4) ═══════════════ */

/** Sentinelle aleatoire : portee par la VALEUR de chaque variable interdite ou sonde. */
const SENTINELLE = `t78-fuite-${randomBytes(9).toString('hex')}`;

/** Variables que l'appelant de pilot-conduct DEFINIT, et qu'aucune session ne doit recevoir. */
const AMBIANT_INTERDIT: Record<string, string> = {
  CLAUDECODE: `1-${SENTINELLE}`,
  CLAUDE_CODE_SESSION_ID: `session-orchestrateur-${SENTINELLE}`,
  CLAUDE_CODE_REMOTE: `true-${SENTINELLE}`,
  CLAUDE_CODE_ENTRYPOINT: `remote-${SENTINELLE}`,
  CLAUDE_CODE_T78_SONDE: `sonde-${SENTINELLE}`,
  GH_TOKEN: `ghp_${SENTINELLE}`,
  GITHUB_TOKEN: `ghs_${SENTINELLE}`,
  ANTHROPIC_API_KEY: `sk-ant-${SENTINELLE}`,
  ANTHROPIC_AUTH_TOKEN: `oauth-${SENTINELLE}`,
};
/** Sondes de l'orchestrateur : hors de toute liste blanche raisonnable (II.1). */
const SONDES: Record<string, string> = {
  T78_SONDE_ORCHESTRATEUR: `sonde-${SENTINELLE}`,
  BENCH_T78_LEAK_PROBE: `sonde-${SENTINELLE}`,
};
/** Noms interdits par la carte (A1) : liste exacte + toute la famille CLAUDE_CODE_*. */
const NOMS_INTERDITS_EXACTS = ['CLAUDECODE', 'GH_TOKEN', 'GITHUB_TOKEN', 'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN'];
const estInterdit = (nom: string): boolean => NOMS_INTERDITS_EXACTS.includes(nom) || nom.startsWith('CLAUDE_CODE_');

function envOrchestrateur(extra: NodeJS.ProcessEnv, configOrchestrateur: string): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {
    ...process.env,
    PGHOST: SOCKET_DIR,
    PGUSER: PG_USER,
    PATH: `${CLAUDE_FIXTURE_BIN_DIR}${path.delimiter}${process.env.PATH ?? ''}`,
    ...AMBIANT_INTERDIT,
    ...SONDES,
    CLAUDE_CONFIG_DIR: configOrchestrateur,
    ...extra,
  };
  // Registre de calibrations par defaut (T77 II.2), comme T76 ; rien de la suite ne pilote le candidat.
  delete env.BENCH_CALIBRATION_DIR;
  delete env.BENCH_DROP_CLAUSE;
  delete env.BENCH_TRAFFIC_LOG;
  delete env.BENCH_FAULT_LOCK;
  verifierFauxEnTetePath(env);
  return env;
}

/* ══════════════════════════════════════════ execution d'un pilote ═════ */

interface EnregistrementEnv {
  at: number;
  cwd: string;
  cwdReel: string;
  names: string[];
  claude_config_dir: { present: boolean; value: string | null; exists: boolean; entries: number | null };
  sentinel_hits: string[];
}

interface Execution {
  appel: AppelCli;
  racine: string;
  configOrchestrateur: string;
  envAmbiant: NodeJS.ProcessEnv;
  enregistrements: EnregistrementEnv[];
  invocationsSession: number;
}

function lireEnregistrements(dir: string): EnregistrementEnv[] {
  const out: EnregistrementEnv[] = [];
  if (!fs.existsSync(dir)) return out;
  for (const f of fs.readdirSync(dir).sort()) {
    if (!/^env-.*\.json$/.test(f)) continue;
    try {
      const r = JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8')) as EnregistrementEnv;
      r.cwdReel = cheminReel(r.cwd);
      out.push(r);
    } catch {
      /* enregistrement partiel : ignore */
    }
  }
  return out.sort((a, b) => a.at - b.at);
}

function executerPilote(suffixe: string, racine: string): Execution {
  for (const f of [MANIFESTE, MODULE_DE_DERIVATION, CLAUDE_FIXTURE_BIN]) {
    exige(fs.existsSync(f), `fixture-presente-${path.basename(f)}`, `FIXTURE-ABSENTE : ${f}`);
  }
  const db = creerBase(suffixe);
  const etat = repertoireJetable(`etat-${suffixe}`);
  const configOrchestrateur = repertoireJetable(`config-orchestrateur-${suffixe}`);
  const consigne = ((): string => {
    const m = JSON.parse(fs.readFileSync(MANIFESTE, 'utf8')) as { arms?: { arm: string; method_instruction: string | null }[] };
    const b = (m.arms ?? []).find((x) => x.arm === 'B');
    return typeof b?.method_instruction === 'string' ? b.method_instruction : '';
  })();
  const env = envOrchestrateur(
    {
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE: MODULE_DE_DERIVATION,
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_LOG_DIR: path.join(etat, 'derive-log'),
      BENCH_FAKE_CLAUDE_RECORD_FILE_PLAN_DIR: path.join(etat, 'records'),
      BENCH_FAKE_CLAUDE_RECORD_FILE_PLAN_COUNTER_FILE: path.join(etat, 'record-counter.txt'),
      BENCH_FAKE_CLAUDE_T76_INSTRUCTION: consigne,
      BENCH_FAKE_CLAUDE_T76_STATE_DIR: etat,
      BENCH_FAKE_CLAUDE_ENV_RECORD_DIR: path.join(etat, 'env'),
      BENCH_FAKE_CLAUDE_ENV_RECORD_SENTINEL: SENTINELLE,
    },
    configOrchestrateur,
  );
  const appel = lancer(
    'pilot-conduct',
    [
      MANIFESTE,
      '--campaign-id', `t78-${RUN}-${suffixe}-${randomUUID()}`,
      '--postgres-database', db,
      '--s3-bucket', `bench-${RUN}-${suffixe}`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60),
      '--mode', 'recorded',
      '--provider', 'claude-cli',
      '--live',
      '--candidate-workspace-root', racine,
    ],
    env,
  );
  const dirRecords = path.join(etat, 'records');
  const invocationsSession = fs.existsSync(dirRecords)
    ? fs.readdirSync(dirRecords).filter((f) => /^record-\d+\.json$/.test(f)).length
    : 0;
  return {
    appel,
    racine,
    configOrchestrateur,
    envAmbiant: env,
    enregistrements: lireEnregistrements(path.join(etat, 'env')),
    invocationsSession,
  };
}

let PRINCIPAL: Execution | null = null;
/** Le pilote de A1/A2 : racine d'espaces de travail jetable HORS du depot. */
function pilotePrincipal(): Execution {
  if (PRINCIPAL === null) PRINCIPAL = executerPilote('main', repertoireJetable('ws-main'));
  return PRINCIPAL;
}

/** Le pilote doit avoir reussi et produit une session par periode de chaque trajectoire. */
function exigePiloteReussi(ex: Execution): void {
  exige(
    ex.appel.resultat !== null && ex.appel.exit === 0,
    'pilot-conduct-f-platform-execute-hors-depot',
    messageEchec('pilot-conduct (racine hors depot)', ex.appel),
  );
  exige(
    ex.enregistrements.length === SESSIONS_ATTENDUES,
    `${SESSIONS_ATTENDUES}-sessions-dont-l-environnement-est-enregistre`,
    `SESSIONS-ENREGISTREES : ${ex.enregistrements.length} enregistrement(s) d'environnement, ` +
      `${ex.invocationsSession} invocation(s) de session du faux claude, attendu ${SESSIONS_ATTENDUES}. ` +
      `(Si les invocations sont la mais pas les enregistrements : la liste blanche doit admettre ` +
      `BENCH_FAKE_CLAUDE_*, le canal de pilotage du faux executable, II.1.)`,
  );
}

/* ═══════════════════════════ la liste blanche declaree (II.1) ═══════════ */

const NOM_EXPORT = 'CANDIDATE_SESSION_ENV_ALLOWLIST';

function specifiersAgents(): string[] {
  const dir = path.join(REPO, 'packages', 'agents');
  const out: string[] = [];
  try {
    const j = JSON.parse(fs.readFileSync(path.join(dir, 'package.json'), 'utf8')) as { name?: unknown };
    if (typeof j.name === 'string' && j.name.length > 0) out.push(j.name);
  } catch {
    /* manifeste illisible : on retombe sur le chemin de fichier */
  }
  const src = path.join(dir, 'src', 'index.ts');
  if (fs.existsSync(src)) out.push(pathToFileURL(src).href);
  return out;
}

type ListeBlanche = { ok: true; elements: string[] } | { ok: false; raison: string };

async function chargerListeBlanche(): Promise<ListeBlanche> {
  const essais: string[] = [];
  for (const s of specifiersAgents()) {
    let mod: Json;
    try {
      mod = (await import(s)) as Json;
    } catch (e) {
      essais.push(`import(${s}) -> ${String((e as Error).message).split('\n')[0]}`);
      continue;
    }
    const def = mod.default !== null && typeof mod.default === 'object' ? (mod.default as Json) : {};
    const v = NOM_EXPORT in mod ? mod[NOM_EXPORT] : def[NOM_EXPORT];
    if (v === undefined) {
      return { ok: false, raison: `LISTE-BLANCHE-NON-EXPORTEE : @bench/agents (${s}) n'exporte pas ${NOM_EXPORT}` };
    }
    if (!Array.isArray(v) || v.length === 0) {
      return { ok: false, raison: `LISTE-BLANCHE-MAL-FORMEE : ${NOM_EXPORT} n'est pas un tableau non vide : ${court(rendu(v), 300)}` };
    }
    const mauvais = v.filter((x) => typeof x !== 'string' || !/^[A-Za-z_][A-Za-z0-9_]*\*?$/.test(x));
    if (mauvais.length > 0) {
      return {
        ok: false,
        raison: `LISTE-BLANCHE-MAL-FORMEE : element(s) ni nom exact ni prefixe termine par une seule * : ${court(rendu(mauvais), 300)}`,
      };
    }
    return { ok: true, elements: v as string[] };
  }
  return { ok: false, raison: `PAQUET-NON-CHARGEABLE @bench/agents : ${essais.join(' | ')}` };
}

function admis(nom: string, liste: string[]): boolean {
  return liste.some((e) => (e.endsWith('*') ? nom.startsWith(e.slice(0, -1)) : nom === e));
}

/* ══════════════════════════════════════════════════════════════ cas ═════ */

describe('T78 — le candidat isole de son orchestrateur (ADR-022)', () => {
  test(
    'T78.A1 chaque session claude -p de pilot-conduct ne recoit que la liste blanche declaree, sans CLAUDECODE, CLAUDE_CODE_*, GH_TOKEN, GITHUB_TOKEN ni ANTHROPIC_*',
    async () => {
      const ex = pilotePrincipal();
      // Controle negatif : l'appelant a REELLEMENT defini les variables interdites et les sondes.
      for (const [k, v] of Object.entries({ ...AMBIANT_INTERDIT, ...SONDES })) {
        exige(ex.envAmbiant[k] === v, `ambiant-definit-${k}`, `SUITE : ${k} absente de l'environnement de pilot-conduct`);
      }
      exigePiloteReussi(ex);

      const defauts: string[] = [];
      const liste = await chargerListeBlanche();
      if (!liste.ok) defauts.push(liste.raison);
      else {
        const temoins = [...Object.keys(AMBIANT_INTERDIT), 'CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CODE_SSE_PORT', ...Object.keys(SONDES)];
        const admisATort = temoins.filter((n) => admis(n, liste.elements));
        if (admisATort.length > 0) {
          defauts.push(`LISTE-BLANCHE-TROP-LARGE : ${NOM_EXPORT} admet ${admisATort.join(', ')} (elements : ${court(rendu(liste.elements), 400)})`);
        }
      }
      for (const [i, r] of ex.enregistrements.entries()) {
        const etiquette = `session ${i + 1}/${ex.enregistrements.length} (cwd ${r.cwd})`;
        const interdits = r.names.filter(estInterdit);
        if (interdits.length > 0) defauts.push(`${etiquette} : variable(s) interdite(s) recue(s) : ${interdits.join(', ')}`);
        const sondes = r.names.filter((n) => n in SONDES);
        if (sondes.length > 0) defauts.push(`${etiquette} : sonde(s) de l'orchestrateur recue(s) : ${sondes.join(', ')}`);
        if (r.sentinel_hits.length > 0) {
          defauts.push(`${etiquette} : valeur(s) de l'orchestrateur recue(s) sous le(s) nom(s) : ${r.sentinel_hits.join(', ')}`);
        }
        if (liste.ok) {
          const horsListe = r.names.filter((n) => !admis(n, liste.elements));
          if (horsListe.length > 0) defauts.push(`${etiquette} : variable(s) hors liste blanche : ${horsListe.join(', ')}`);
        }
      }
      aucunDefaut(defauts, 'chaque-session-ne-recoit-que-la-liste-blanche');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T78.A2 chaque session recoit un CLAUDE_CONFIG_DIR propre a sa trajectoire, stable entre periodes, distinct entre trajectoires, hors du depot et de l espace de travail',
    () => {
      const ex = pilotePrincipal();
      exigePiloteReussi(ex);

      const parTrajectoire = new Map<string, EnregistrementEnv[]>();
      for (const r of ex.enregistrements) {
        const l = parTrajectoire.get(r.cwdReel) ?? [];
        l.push(r);
        parTrajectoire.set(r.cwdReel, l);
      }
      // Controle negatif : deux trajectoires, deux sessions chacune (sinon « identique » et « distinct » seraient creux).
      exige(
        parTrajectoire.size === TRAJECTOIRES && [...parTrajectoire.values()].every((l) => l.length === PERIODES),
        `${TRAJECTOIRES}-trajectoires-de-${PERIODES}-sessions`,
        `TRAJECTOIRES-OBSERVEES : ${rendu([...parTrajectoire.entries()].map(([k, l]) => `${k} x${l.length}`))}`,
      );
      const espaces = [...parTrajectoire.keys()];

      const defauts: string[] = [];
      const configParTrajectoire = new Map<string, string>();
      for (const [ws, sessions] of parTrajectoire) {
        const valeurs = sessions.map((s) => s.claude_config_dir.value);
        const absentes = valeurs.filter((v) => v === null || v === '' || !path.isAbsolute(v));
        if (absentes.length > 0) {
          defauts.push(`trajectoire ${ws} : CLAUDE_CONFIG_DIR absent ou non absolu dans ${absentes.length} session(s) : ${rendu(valeurs)}`);
          continue;
        }
        const reels = [...new Set(valeurs.map((v) => cheminReel(v as string)))];
        if (reels.length !== 1) {
          defauts.push(`trajectoire ${ws} : CLAUDE_CONFIG_DIR change d'une periode a l'autre : ${rendu(valeurs)}`);
          continue;
        }
        const cfg = reels[0] as string;
        configParTrajectoire.set(ws, cfg);
        if (cfg === cheminReel(ex.configOrchestrateur)) {
          defauts.push(`trajectoire ${ws} : CLAUDE_CONFIG_DIR est celui de l'orchestrateur (${cfg})`);
        }
        if (dansOuEgal(cfg, DEPOT_REEL)) defauts.push(`trajectoire ${ws} : CLAUDE_CONFIG_DIR ${cfg} est dans le depot du banc ${DEPOT_REEL}`);
        for (const autre of espaces) {
          if (dansOuEgal(cfg, autre)) {
            defauts.push(`trajectoire ${ws} : CLAUDE_CONFIG_DIR ${cfg} est dans l'espace de travail ${autre}${autre === ws ? ' (le sien)' : ''}`);
          }
        }
      }
      const configs = [...configParTrajectoire.values()];
      if (configs.length === TRAJECTOIRES && new Set(configs).size !== configs.length) {
        defauts.push(`CLAUDE_CONFIG_DIR partage entre trajectoires : ${rendu([...configParTrajectoire.entries()])}`);
      }
      aucunDefaut(defauts, 'claude-config-dir-propre-a-chaque-trajectoire');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T78.A3 une racine d espaces de travail dans le depot du banc est refusee avant toute session, et le refus nomme le chemin',
    () => {
      // Controle negatif (IV) : une racine HORS du depot est acceptee.
      exigePiloteReussi(pilotePrincipal());

      // Les racines dans le depot vivent sous `.bench/` (ignore par git) ; nettoyees en fin de suite.
      const base = path.join(REPO, '.bench', `t78-${RUN}`);
      fs.mkdirSync(base, { recursive: true });
      REPERTOIRES_CREES.push(base);
      const sousRepertoire = path.join(base, 'ws');
      fs.mkdirSync(sousRepertoire, { recursive: true });
      const cibleDuLien = path.join(base, 'ws-lien');
      fs.mkdirSync(cibleDuLien, { recursive: true });
      const lien = path.join(repertoireJetable('lien'), 'racine');
      fs.symlinkSync(cibleDuLien, lien, 'dir');

      const variantes: { nom: string; racine: string; noms: string[] }[] = [
        { nom: 'sous-repertoire-du-depot', racine: sousRepertoire, noms: [sousRepertoire, cheminReel(sousRepertoire)] },
        { nom: 'lien-hors-depot-vers-le-depot', racine: lien, noms: [lien, cheminReel(lien)] },
      ];
      const defauts: string[] = [];
      for (const v of variantes) {
        exige(dansOuEgal(v.racine, DEPOT_REEL), `racine-dans-le-depot-${v.nom}`, `SUITE : ${v.racine} n'est pas dans ${DEPOT_REEL}`);
        const ex = executerPilote(`a3-${v.nom.slice(0, 10)}`, v.racine);
        const sorties = ex.appel.tentatives.filter((t) => t.label !== 'pnpm build');
        const reussies = sorties.filter((t) => t.exit === 0);
        if (reussies.length > 0 || sorties.length === 0) {
          defauts.push(`${v.nom} : pilot-conduct a accepte la racine ${v.racine} (${messageEchec('tentatives', ex.appel)})`);
        }
        if (ex.invocationsSession > 0 || ex.enregistrements.length > 0) {
          defauts.push(`${v.nom} : ${Math.max(ex.invocationsSession, ex.enregistrements.length)} session(s) du faux claude lancee(s) avant/sans refus`);
        }
        const cree = fs.existsSync(v.racine) ? fs.readdirSync(v.racine) : [];
        if (cree.length > 0) defauts.push(`${v.nom} : entree(s) creee(s) sous la racine refusee : ${cree.join(', ')}`);
        const texte = sorties.map((t) => `${t.stdout}\n${t.stderr}`).join('\n');
        if (!v.noms.some((n) => texte.includes(n))) {
          defauts.push(`${v.nom} : la sortie ne nomme pas le chemin (${v.noms.join(' ou ')}) : ${court(texte, 500)}`);
        }
      }
      aucunDefaut(defauts, 'racine-dans-le-depot-refusee-avant-toute-session');
    },
    CASE_TIMEOUT_MS,
  );
});
