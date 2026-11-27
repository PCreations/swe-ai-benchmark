/**
 * acceptance/T81.spec.ts — suite d'acceptation de la tache T81.
 *
 * Cas requis (verification/cases.extensions.lock.json, gele) :
 *   T81.A1 behaviour — quand les sessions `claude -p` persistees d'une campagne
 *                      F-PLATFORM terminee occupent, lues ensemble, plus de
 *                      1 Mio, `bench pilot-conduct` sur cette campagne reussit
 *                      et produit son rapport final, reechantillonnage compris
 *   T81.A2 behaviour — relance sur une campagne dont toutes les periodes sont
 *                      notees, `bench pilot-conduct` ne lance aucune session, ne
 *                      modifie aucune ligne persistee, et son rapport porte le
 *                      meme nombre de periodes notees que la base
 *
 * ─────────────────────────────────────────────────────────────────────── I
 * D'OU CETTE SUITE TIENT CE QU'ELLE OBSERVE
 *
 * T81 est une tache d'extension ; son `spec_source` epingle ADR-023 L39-45
 * (docs/specs/T81.md). Le contrat derive :
 *   - d'ADR-023, « Ce que l'experience a montre » : apres la derniere periode,
 *     `pilot-conduct` relit toutes les sessions `claude -p` persistees de la
 *     campagne en un seul appel `psql` dont le tampon de sortie est plafonne
 *     par defaut a 1 Mio ; ~2 Mio de sorties brutes (480 sessions) : la lecture
 *     echoue, la commande s'arrete sans rapport final, reechantillonnage de T33
 *     compris ; les donnees persistees, elles, sont intactes ;
 *   - d'ADR-023 decision 1 : « Aucune lecture du pilote n'est plafonnee a
 *     1 Mio » ; decision 2 : « Relance sur une campagne dont toutes les periodes
 *     sont notees, `bench pilot-conduct` ne lance aucune session, ne modifie
 *     aucune ligne persistee, et produit son rapport final depuis les lignes
 *     persistees » ;
 *   - d'ADR-023 L45 : PostgreSQL, le stockage objet et le faux executable
 *     `claude` sont requis ; aucun appel reel ;
 *   - des suites PROUVEES dont cette suite reprend le socle sans le reinventer :
 *     acceptance/T76.spec.ts (pilot-conduct claude-cli --live sur F-PLATFORM a
 *     deux bras, PostgreSQL reel, faux `claude` et sa garde de PATH, module de
 *     derivation t76-two-arms-derive.mjs, forme du rapport de cout B/A et de
 *     son reechantillonnage T33 : `cost_ratio.{per_period,cumulative}[]`,
 *     `ratio`, `resampling.{draws,ratios,interval}`), acceptance/T79.spec.ts
 *     (relance de pilot-conduct sur la MEME campagne et la MEME base, lignes
 *     `bench_claude_cli_periods` / `bench_f_platform_pilot_periods`),
 *     acceptance/T77.spec.ts (une campagne F-PLATFORM `--live` exige une
 *     calibration reussie : la suite retire BENCH_CALIBRATION_DIR pour que le
 *     registre versionne s'applique).
 * Aveuglement PROCEDURAL (ADR-001) : aucune implementation de T81 n'existait a
 * l'ecriture. L'auteur a lu, en lecture seule, le code EXISTANT (pilot-conduct,
 * run-period-claude-cli, f-platform-pilot-run) pour savoir ou sont les lignes
 * persistees et sous quelle forme la sortie brute est relue ; aucune valeur
 * attendue n'en est tiree.
 *
 * ─────────────────────────────────────────────────────────────────────── II
 * CONTRAT FIXE ICI
 *
 * 1. LA CAMPAGNE. Copie, ecrite par la suite dans un repertoire jetable, du
 *    manifeste de T76 (acceptance/fixtures/pilot-longitudinal/manifest-t76-
 *    claude-cli-f-platform-two-arms.json : un groupe F-PLATFORM, un clone, deux
 *    bras A/B), reduite a DEUX periodes par trajectoire (deux repetitions par
 *    bras : quatre trajectoires, huit periodes). Deux bras, car le
 *    reechantillonnage du rapport final est celui du rapport de cout B/A
 *    (T76.A3, methode T33).
 *    E1 : `pilot-conduct --provider claude-cli --live` conduit la campagne a son
 *         terme (PRECONDITION : sortie 0, huit sessions, huit lignes notees,
 *         rapport present avec son reechantillonnage — c'est le rapport final
 *         TEL QUE LE PRODUIT LA CONDUITE, temoin des cas).
 *
 * 2. LES SESSIONS PERSISTEES GONFLEES SANS CHANGER LEUR SENS. La session
 *    persistee d'une periode est sa ligne de `bench_claude_cli_periods`
 *    (T49/T79) ; sa sortie brute, la colonne `raw_output`, est le JSON que la
 *    session `claude -p` a ecrit sur stdout. La suite y ajoute des ESPACES
 *    FINAUX (un texte JSON reste le meme texte JSON avec des blancs finaux :
 *    RFC 8259 §2, `JSON.parse` l'accepte et rend la meme valeur — controle
 *    explicite ci-dessous) jusqu'a ce que les sorties brutes de la campagne
 *    occupent, ensemble, plus de 2 Mio (l'ordre de grandeur de f-platform-exp-1),
 *    la premiere trajectoire a elle seule plus de 1 Mio. Aucune autre colonne,
 *    aucune autre ligne n'est touchee.
 *
 * 3. LA RELANCE. E2 : la MEME commande, sur la MEME `--campaign-id`, la MEME
 *    base et le MEME `--candidate-workspace-root`. Avant E2, la suite prend un
 *    INSTANTANE de TOUTES les lignes de TOUTES les tables du schema `public` de
 *    la base de la campagne (empreinte md5 du texte de chaque ligne, par
 *    table). « Ne lance aucune session » : le faux `claude` consigne chaque
 *    session (mecanisme RECORD_FILE_PLAN de T55, compteur et repertoire propres
 *    a E2 ; journal par session du module de derivation de T76) — zero. « Ne
 *    modifie aucune ligne persistee » : apres E2, chaque ligne de l'instantane
 *    est presente, identique ; aucune ligne de session ni de notation n'est
 *    ajoutee. (Une implementation est libre d'ajouter des lignes dans d'autres
 *    tables, p. ex. un journal d'execution ; elle ne peut ni modifier ni
 *    supprimer une ligne existante.)
 *
 * 4. LE RAPPORT FINAL (stdout JSON de `pilot-conduct`, forme de T76/T60) :
 *    a) `periods_persisted` = nombre de sessions persistees en base ;
 *    b) ENREGISTREMENT DE PERIODE NOTEE : tout objet du rapport qui porte une
 *       trajectoire (`trajectory_key`), une periode (`period_index`, ou
 *       `period` « Pnn »/n) et des scores cibles (`targeted_scores`,
 *       `targeted`) ; identite = (trajectory_key, period_index) ; « le meme
 *       nombre de periodes notees que la base » : nombre d'identites distinctes
 *       = nombre de lignes de `bench_f_platform_pilot_periods`, et ce sont les
 *       memes (trajectoire, periode, commit) ;
 *    c) REECHANTILLONNAGE : sous `cost_ratio` (alias de T76), series
 *       `per_period` et `cumulative`, une entree par periode P1..P2, chacune
 *       avec `ratio` fini et un reechantillonnage (`resampling`/`bootstrap`, ou
 *       a meme l'entree) : `draws` non vide, `ratios` de meme longueur,
 *       `interval` {lower, upper} finis, lower <= upper ; et — le rapport final
 *       est produit DEPUIS LES LIGNES PERSISTEES, qui n'ont pas change de sens —
 *       `ratio` et `interval` egaux (a 1e-9 pres) a ceux du rapport de E1.
 *
 * ────────────────────────────────────────────────────────────────────── III
 * CE QUE CHAQUE CAS ASSERTE
 *
 *   A1 — E2 : sortie 0, rapport JSON ; `periods_persisted` = 8 ; reechantillon-
 *        nage present et egal a celui de E1 (II.4c) ; huit periodes notees
 *        rapportees.
 *   A2 — E2 : zero session du faux `claude` ; toutes les lignes de l'instantane
 *        presentes et identiques, aucune ligne ajoutee aux sessions ni aux
 *        notations ; et le rapport (present, sortie 0) porte exactement les
 *        periodes notees de la base (II.4b).
 *
 * ─────────────────────────────────────────────────────────────────────── IV
 * CONTROLES NEGATIFS (sans eux un cas pourrait etre creux)
 *
 *   - Apres le gonflement : somme des `raw_output` > 2 Mio, premiere
 *     trajectoire > 1 Mio, et chaque `raw_output` relu par `JSON.parse` rend
 *     EXACTEMENT la valeur d'avant le gonflement (sens inchange).
 *   - Le rapport de E1 porte bien le reechantillonnage et huit periodes notees
 *     (sinon « egal a E1 » serait creux) ; la base porte huit lignes notees.
 *   - Les compteurs de session sont vivants : E1 en consigne huit.
 *   - L'instantane n'est pas vide (il couvre au moins les tables de sessions et
 *     de notations).
 *
 * ─────────────────────────────────────────────────────────────────────── V
 * CE QUE CETTE SUITE NE PROUVE PAS
 *
 *  • La conduite ni la notation elles-memes (T76, T79), ni la reprise d'une
 *    campagne interrompue (T79).
 *  • Une campagne de 480 sessions : le volume est reproduit par le gonflement
 *    des sorties brutes, pas par le nombre de sessions.
 *  • Elle n'invoque JAMAIS la vraie CLI `claude` : garde
 *    `verifierFauxEnTetePath`, reprise de T47/.../T79.
 *
 * ─────────────────────────────────────────────────────────────────────── VI
 * DUREE
 *
 *   Huit sessions immediates et huit notations F-PLATFORM (quelques secondes
 *   chacune), puis une relance sans session ; les deux cas partagent le meme
 *   scenario (execute une fois).
 */

import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { randomUUID } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const PROC_TIMEOUT_MS = 3_600_000;
const CASE_TIMEOUT_MS = 4_000_000;
const BUILD_TIMEOUT_MS = 600_000;

const NOMBRE_DE_PERIODES = 2;
const REPETITIONS = 2;
const NOMBRE_DE_BRAS = 2;
const NOMBRE_DE_TRAJECTOIRES = NOMBRE_DE_BRAS * REPETITIONS;
const NOMBRE_DE_SESSIONS = NOMBRE_DE_TRAJECTOIRES * NOMBRE_DE_PERIODES;
const MIO = 1024 * 1024;
/** Sorties brutes de la campagne, ensemble, apres gonflement (II.2). */
const TOTAL_VISE = 2 * MIO + 256 * 1024;
/** Sorties brutes de la premiere trajectoire, a elle seule. */
const PREMIERE_TRAJECTOIRE_VISEE = MIO + 128 * 1024;
const EPS = 1e-9;

type Json = Record<string, unknown>;
const nn = (n: number): string => String(n).padStart(2, '0');

/* ────────────────────────────────────────────────────────────────── socle
 * commun — REPRIS de acceptance/T79.spec.ts. */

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

function rendu(v: unknown): string {
  try {
    return JSON.stringify(v) ?? String(v);
  } catch {
    return String(v);
  }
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

/* ════════════════════════════════════ PostgreSQL REEL (ADR-023 L45) */

const RUN = `t81_${process.pid.toString(36)}_${Date.now().toString(36)}`;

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
      maxBuffer: 512 * 1024 * 1024,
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

/** Hors du depot du banc (ADR-022 decision 1, T78.A3) : sous le repertoire temporaire. */
function repertoireJetable(prefixe: string): string {
  const d = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `t81-${prefixe}-`)));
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

/** Lignes JSON d'une requete `row_to_json` ; [] si la table n'existe pas. */
function lignes<T>(db: string, sql: string): T[] {
  const r = psql(db, sql);
  if (!r.ok || r.out === '') return [];
  const out: T[] = [];
  for (const l of r.out.split('\n')) {
    if (l.trim() === '') continue;
    try {
      out.push(JSON.parse(l) as T);
    } catch {
      /* ligne illisible : ignoree */
    }
  }
  return out;
}

const sqlLit = (s: string): string => `'${s.replace(/'/g, "''")}'`;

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
    tentatives.push({ label: 'pnpm build', argv: ['pnpm', 'build'], exit: err.status ?? null, stdout: String(err.stdout ?? ''), stderr: String(err.stderr ?? '') });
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
      .map((t) => `${t.label} [exit ${String(t.exit)}] ${court(`${t.stdout}${t.stderr}`, 600).split('\n').slice(0, 4).join(' / ')}`)
      .join(' | ') || 'aucune entree candidate dans apps/cli'
  }`;
}

/* ════════════════════════ faux executable claude (reprise T47/.../T79) */

const CLAUDE_FIXTURE_BIN_DIR = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 'bin');
const CLAUDE_FIXTURE_BIN = path.join(CLAUDE_FIXTURE_BIN_DIR, 'claude');
const MODULE_DE_DERIVATION = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 't76-two-arms-derive.mjs');
const CANDIDAT_REFERENCE = path.join(REPO, 'acceptance', 'fixtures', 'candidates', 'f-platform-reference-candidate.mjs');
const MANIFESTE_T76 = path.join(REPO, 'acceptance', 'fixtures', 'pilot-longitudinal', 'manifest-t76-claude-cli-f-platform-two-arms.json');

/** Garde explicite — JAMAIS la vraie CLI (`/opt/node22/bin/claude` ou toute autre). */
function verifierFauxEnTetePath(env: NodeJS.ProcessEnv): void {
  const dirs = (env.PATH ?? '').split(path.delimiter).filter((d) => d.length > 0);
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

function envFauxClaude(extra: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {
    ...process.env,
    PGHOST: SOCKET_DIR,
    PGUSER: PG_USER,
    PATH: `${CLAUDE_FIXTURE_BIN_DIR}${path.delimiter}${process.env.PATH ?? ''}`,
    ...extra,
  };
  // Aucun appel reel, et rien de la suite ne fuit vers le candidat.
  delete env.ANTHROPIC_API_KEY;
  delete env.ANTHROPIC_AUTH_TOKEN;
  delete env.BENCH_DROP_CLAUSE;
  delete env.BENCH_TRAFFIC_LOG;
  delete env.BENCH_FAULT_LOCK;
  // T77 : le registre de calibration VERSIONNE s'applique (aucun registre ambiant).
  delete env.BENCH_CALIBRATION_DIR;
  verifierFauxEnTetePath(env);
  return env;
}

/** Fichiers d'un repertoire (0 s'il n'existe pas) : un par session du faux `claude`. */
function fichiersDe(dir: string): string[] {
  if (!fs.existsSync(dir)) return [];
  return fs.readdirSync(dir).sort();
}

/* ═════════════════════════════════════════════════ lignes persistees (II.2) */

interface LigneSession {
  trajectory_key: string;
  period_index: number;
  commit_sha: string;
  raw_output: string;
}
interface LigneNotee {
  trajectory_key: string;
  period_index: number;
  commit_sha: string;
}

function lignesSessions(db: string): LigneSession[] {
  return lignes<LigneSession>(
    db,
    `SELECT row_to_json(t) FROM (SELECT campaign_id AS trajectory_key, period_index, commit_sha, raw_output
       FROM bench_claude_cli_periods ORDER BY campaign_id, period_index) t`,
  );
}
function lignesNotees(db: string): LigneNotee[] {
  return lignes<LigneNotee>(
    db,
    `SELECT row_to_json(t) FROM (SELECT trajectory_key, period_index, commit_sha
       FROM bench_f_platform_pilot_periods ORDER BY trajectory_key, period_index) t`,
  );
}
function octetsBruts(db: string, trajectoire: string | null): number {
  const filtre = trajectoire === null ? '' : ` WHERE campaign_id = ${sqlLit(trajectoire)}`;
  const r = psql(db, `SELECT COALESCE(SUM(octet_length(raw_output)), 0) FROM bench_claude_cli_periods${filtre}`);
  return r.ok ? Number(r.out) : -1;
}

/** Instantane (II.3) : table -> multiensemble des empreintes md5 du texte de chaque ligne. */
type Instantane = Map<string, Map<string, number>>;
function instantane(db: string): Instantane {
  const tables = psql(
    db,
    `SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY table_name`,
  );
  const out: Instantane = new Map();
  if (!tables.ok) return out;
  for (const t of tables.out.split('\n').map((s) => s.trim()).filter((s) => s.length > 0)) {
    const r = psql(db, `SELECT md5(x::text) FROM public."${t.replace(/"/g, '""')}" x`);
    const m = new Map<string, number>();
    if (r.ok) for (const h of r.out.split('\n').map((s) => s.trim()).filter((s) => s.length > 0)) m.set(h, (m.get(h) ?? 0) + 1);
    out.set(t, m);
  }
  return out;
}
const tailleTable = (i: Instantane, t: string): number => [...(i.get(t)?.values() ?? [])].reduce((a, b) => a + b, 0);

/* ═══════════════════════════════════════════════════ lecture du rapport (II.4) */

function enfants(v: unknown): unknown[] {
  if (Array.isArray(v)) return v;
  if (v !== null && typeof v === 'object') return Object.values(v as Json);
  return [];
}
function* objets(v: unknown): Generator<Json> {
  const pile: unknown[] = [v];
  while (pile.length > 0) {
    const x = pile.shift();
    if (x !== null && typeof x === 'object' && !Array.isArray(x)) yield x as Json;
    pile.push(...enfants(x));
  }
}
function indexDePeriode(o: Json): number | null {
  for (const k of ['period_index', 'period']) {
    const v = o[k];
    if (typeof v === 'number' && Number.isInteger(v)) return v;
    if (typeof v === 'string') {
      const m = /^P?(\d{1,2})$/i.exec(v.trim());
      if (m !== null) return Number(m[1]);
    }
  }
  return null;
}

/** II.4b : periodes notees que porte le rapport, cle `trajectoire#n` -> commit (ou null). */
function periodesNoteesDuRapport(rapport: Json | null): Map<string, string | null> {
  const out = new Map<string, string | null>();
  if (rapport === null) return out;
  for (const o of objets(rapport)) {
    const t = o.trajectory_key;
    const n = indexDePeriode(o);
    const scores = o.targeted_scores ?? o.targeted;
    if (typeof t !== 'string' || n === null || scores === null || typeof scores !== 'object') continue;
    out.set(`${t}#${String(n)}`, typeof o.commit_sha === 'string' ? o.commit_sha : null);
  }
  return out;
}

interface EntreeReechantillonnee {
  periode: number;
  ratio: number | null;
  tirages: number;
  rapports: number;
  lower: number | null;
  upper: number | null;
}

const ALIAS_RAPPORT_DE_COUT = ['cost_ratio', 'cost_ratio_b_over_a', 'ratio_b_over_a', 'b_over_a', 'cost_ratios'];
const ALIAS_SERIES: Record<'per_period' | 'cumulative', string[]> = {
  per_period: ['per_period', 'by_period', 'periods'],
  cumulative: ['cumulative', 'cumulated', 'cumul'],
};
const nombre = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);

/** II.4c : series du rapport de cout et leur reechantillonnage ; null si absent. */
function reechantillonnage(rapport: Json | null): Record<'per_period' | 'cumulative', EntreeReechantillonnee[]> | null {
  if (rapport === null) return null;
  let rc: Json | null = null;
  for (const o of objets(rapport)) {
    for (const k of ALIAS_RAPPORT_DE_COUT) {
      const v = o[k];
      if (v !== null && typeof v === 'object' && !Array.isArray(v)) {
        rc = v as Json;
        break;
      }
    }
    if (rc !== null) break;
  }
  if (rc === null) return null;
  const serie = (alias: string[]): EntreeReechantillonnee[] => {
    let brut: unknown = undefined;
    for (const k of alias) if (rc[k] !== undefined) brut = rc[k];
    const entrees: [string | null, Json][] = Array.isArray(brut)
      ? brut.filter((e): e is Json => e !== null && typeof e === 'object').map((e) => [null, e])
      : brut !== null && typeof brut === 'object'
        ? Object.entries(brut as Json).filter((e): e is [string, Json] => e[1] !== null && typeof e[1] === 'object')
        : [];
    const out: EntreeReechantillonnee[] = [];
    for (const [cle, e] of entrees) {
      const n = indexDePeriode(e) ?? (cle === null ? null : indexDePeriode({ period: cle }));
      if (n === null) continue;
      const r = (['resampling', 'bootstrap'].map((k) => e[k]).find((x) => x !== null && typeof x === 'object' && !Array.isArray(x)) as Json | undefined) ?? e;
      const intervalle = (r.interval ?? e.interval) as Json | undefined;
      const tirages = r.draws;
      const nbTirages = Array.isArray(tirages)
        ? tirages.length
        : tirages !== null && typeof tirages === 'object'
          ? Math.min(...Object.values(tirages as Json).map((x) => (Array.isArray(x) ? x.length : 0)))
          : 0;
      out.push({
        periode: n,
        ratio: nombre(e.ratio ?? e.value ?? e.estimate ?? e.point),
        tirages: nbTirages,
        rapports: Array.isArray(r.ratios) ? r.ratios.length : 0,
        lower: nombre(intervalle?.lower),
        upper: nombre(intervalle?.upper),
      });
    }
    return out.sort((a, b) => a.periode - b.periode);
  };
  return { per_period: serie(ALIAS_SERIES.per_period), cumulative: serie(ALIAS_SERIES.cumulative) };
}

/** Defauts de forme du reechantillonnage d'un rapport (II.4c). */
function defautsDeReechantillonnage(etiquette: string, rapport: Json | null): string[] {
  const r = reechantillonnage(rapport);
  if (r === null) return [`${etiquette} : aucun rapport de cout B/A (cost_ratio) dans le rapport`];
  const defauts: string[] = [];
  for (const s of ['per_period', 'cumulative'] as const) {
    const periodes = r[s].map((e) => e.periode);
    for (let n = 1; n <= NOMBRE_DE_PERIODES; n += 1) {
      const e = r[s].find((x) => x.periode === n);
      if (e === undefined) {
        defauts.push(`${etiquette} ${s} : aucune entree pour P${nn(n)} (periodes ${rendu(periodes)})`);
        continue;
      }
      const p = `${etiquette} ${s} P${nn(n)}`;
      if (e.ratio === null) defauts.push(`${p} : rapport absent ou non fini`);
      if (e.tirages === 0) defauts.push(`${p} : aucun tirage de reechantillonnage`);
      if (e.rapports !== e.tirages) defauts.push(`${p} : ${e.rapports} rapport(s) de tirage pour ${e.tirages} tirage(s)`);
      if (e.lower === null || e.upper === null || e.lower > e.upper) defauts.push(`${p} : intervalle ${rendu({ lower: e.lower, upper: e.upper })}`);
    }
  }
  return defauts;
}

/* ══════════════════════════════════════════════ le scenario (II), une fois */

interface Scenario {
  db: string;
  e1: AppelCli;
  e2: AppelCli;
  preconditions: string[];
  /** sessions du faux claude consignees pendant E1 / pendant E2 (deux compteurs) */
  enregistrementsE1: number;
  enregistrementsE2: number;
  journauxE2: string[];
  octetsTotal: number;
  octetsPremiere: number;
  sensChange: string[];
  avantE2: Instantane;
  apresE2: Instantane;
  sessionsFinales: LigneSession[];
  noteesFinales: LigneNotee[];
}

let SCENARIO: Scenario | null = null;

function scenario(): Scenario {
  if (SCENARIO !== null) return SCENARIO;
  for (const f of [MANIFESTE_T76, MODULE_DE_DERIVATION, CANDIDAT_REFERENCE, CLAUDE_FIXTURE_BIN]) {
    exige(fs.existsSync(f), `fixture-presente-${path.basename(f)}`, `FIXTURE-ABSENTE : ${f}`);
  }
  const db = creerBase('complete');
  const etat = repertoireJetable('etat');
  const racine = repertoireJetable('ws');
  const campagne = `t81-${RUN}-${randomUUID()}`;
  const bucket = `bench-${RUN}`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60);
  const preconditions: string[] = [];

  // II.1 : le manifeste de T76, reduit a deux periodes.
  const brut = JSON.parse(fs.readFileSync(MANIFESTE_T76, 'utf8')) as Json;
  const bras = (brut.arms ?? []) as { arm: string; method_instruction: string | null }[];
  const consigne = bras.find((b) => b.arm === 'B')?.method_instruction ?? '';
  const manifeste = path.join(etat, 'manifest-t81-campagne-complete.json');
  fs.writeFileSync(manifeste, JSON.stringify({ ...brut, repetitions: REPETITIONS, periods_per_trajectory: NOMBRE_DE_PERIODES }, null, 2));

  const executerE = (etiquette: string): AppelCli => {
    const env = envFauxClaude({
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE: MODULE_DE_DERIVATION,
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_LOG_DIR: path.join(etat, 'derive-log'),
      BENCH_FAKE_CLAUDE_RECORD_FILE_PLAN_DIR: path.join(etat, `records-${etiquette}`),
      BENCH_FAKE_CLAUDE_RECORD_FILE_PLAN_COUNTER_FILE: path.join(etat, `record-counter-${etiquette}.txt`),
      BENCH_FAKE_CLAUDE_T76_INSTRUCTION: consigne,
      BENCH_FAKE_CLAUDE_T76_STATE_DIR: etat,
    });
    return lancer(
      'pilot-conduct',
      [
        manifeste,
        '--campaign-id', campagne,
        '--postgres-database', db,
        '--s3-bucket', bucket,
        '--mode', 'recorded',
        '--provider', 'claude-cli',
        '--live',
        '--candidate-workspace-root', racine,
      ],
      env,
    );
  };

  /* ── E1 : la campagne conduite a son terme ── */
  const e1 = executerE('E1');
  if (e1.resultat === null || e1.exit !== 0) preconditions.push(`PRECONDITION ${messageEchec('pilot-conduct E1', e1)}`);
  const sessionsE1 = lignesSessions(db);
  const noteesE1 = lignesNotees(db);
  if (sessionsE1.length !== NOMBRE_DE_SESSIONS || noteesE1.length !== NOMBRE_DE_SESSIONS) {
    preconditions.push(`PRECONDITION apres E1 : ${sessionsE1.length} session(s) et ${noteesE1.length} ligne(s) notee(s), attendu ${NOMBRE_DE_SESSIONS} de chaque`);
  }
  const enregistrementsE1 = fichiersDe(path.join(etat, 'records-E1')).length;
  if (enregistrementsE1 !== NOMBRE_DE_SESSIONS) preconditions.push(`PRECONDITION compteur de sessions du faux claude a E1 : ${enregistrementsE1}, attendu ${NOMBRE_DE_SESSIONS}`);
  for (const d of defautsDeReechantillonnage('rapport de E1', e1.resultat)) preconditions.push(`PRECONDITION ${d}`);
  const noteesRapportE1 = periodesNoteesDuRapport(e1.resultat).size;
  if (noteesRapportE1 !== NOMBRE_DE_SESSIONS) preconditions.push(`PRECONDITION rapport de E1 : ${noteesRapportE1} periode(s) notee(s), attendu ${NOMBRE_DE_SESSIONS}`);

  /* ── II.2 : sessions persistees gonflees de blancs finaux ── */
  const trajectoires = [...new Set(sessionsE1.map((l) => l.trajectory_key))].sort();
  const premiere = trajectoires[0] ?? '';
  const avantGonflement = new Map(sessionsE1.map((l) => [`${l.trajectory_key}#${String(l.period_index)}`, l.raw_output]));
  const autres = Math.max(1, sessionsE1.length - NOMBRE_DE_PERIODES);
  for (const l of sessionsE1) {
    const cible = l.trajectory_key === premiere ? Math.ceil(PREMIERE_TRAJECTOIRE_VISEE / NOMBRE_DE_PERIODES) : Math.ceil((TOTAL_VISE - PREMIERE_TRAJECTOIRE_VISEE) / autres);
    const ajout = Math.max(0, cible - Buffer.byteLength(l.raw_output, 'utf8'));
    const r = psql(
      db,
      `UPDATE bench_claude_cli_periods SET raw_output = raw_output || repeat(' ', ${String(ajout)})
         WHERE campaign_id = ${sqlLit(l.trajectory_key)} AND period_index = ${String(l.period_index)}`,
    );
    if (!r.ok) preconditions.push(`PRECONDITION gonflement de ${l.trajectory_key}#${l.period_index} : ${court(r.out, 300)}`);
  }
  const octetsTotal = octetsBruts(db, null);
  const octetsPremiere = octetsBruts(db, premiere);
  const sensChange: string[] = [];
  for (const l of lignesSessions(db)) {
    const cle = `${l.trajectory_key}#${String(l.period_index)}`;
    const avant = avantGonflement.get(cle);
    let egal = false;
    try {
      egal = avant !== undefined && rendu(JSON.parse(l.raw_output)) === rendu(JSON.parse(avant));
    } catch (e) {
      sensChange.push(`${cle} : raw_output illisible en JSON (${String(e)})`);
      continue;
    }
    if (!egal) sensChange.push(`${cle} : la valeur JSON de raw_output a change`);
  }

  /* ── E2 : relance sur la campagne terminee ── */
  const journauxAvant = new Set(fichiersDe(path.join(etat, 'sessions')));
  const avantE2 = instantane(db);
  const e2 = executerE('E2');
  const apresE2 = instantane(db);
  const journauxE2 = fichiersDe(path.join(etat, 'sessions')).filter((f) => !journauxAvant.has(f));

  SCENARIO = {
    db,
    e1,
    e2,
    preconditions,
    enregistrementsE1,
    enregistrementsE2: fichiersDe(path.join(etat, 'records-E2')).length,
    journauxE2,
    octetsTotal,
    octetsPremiere,
    sensChange,
    avantE2,
    apresE2,
    sessionsFinales: lignesSessions(db),
    noteesFinales: lignesNotees(db),
  };
  return SCENARIO;
}

function exigePreconditions(s: Scenario): void {
  aucunDefaut(s.preconditions, 'campagne-f-platform-conduite-a-son-terme');
}

/** Controles negatifs du gonflement (IV). */
function exigeGonflement(s: Scenario): void {
  exige(
    s.octetsTotal > 2 * MIO && s.octetsPremiere > MIO && s.sensChange.length === 0,
    'sessions-persistees-au-dela-de-1-mio-sans-changer-de-sens',
    `GONFLEMENT-INEFFICACE : ${s.octetsTotal} octet(s) de raw_output au total (attendu > ${2 * MIO}), ${s.octetsPremiere} pour la premiere trajectoire (attendu > ${MIO}) ; ${rendu(s.sensChange)}`,
  );
}

/** A1/A2 : la relance a reussi et rendu un rapport. */
function defautsDeSortie(s: Scenario): string[] {
  if (s.e2.exit === 0 && s.e2.resultat !== null) return [];
  return [`relance E2 sans rapport final : ${messageEchec('pilot-conduct E2', s.e2)}`];
}

/* ═══════════════════════════════════════════════════════════════════ cas */

describe('T81 — le rapport d une campagne F-PLATFORM complete', () => {
  test(
    'T81.A1 — sessions persistees au-dela de 1 Mio lues ensemble : pilot-conduct reussit et produit son rapport final, reechantillonnage compris',
    () => {
      const s = scenario();
      exigePreconditions(s);
      exigeGonflement(s);
      const defauts = defautsDeSortie(s);
      const rapport = s.e2.resultat;
      if (defauts.length === 0 && rapport !== null) {
        if (rapport.periods_persisted !== NOMBRE_DE_SESSIONS) {
          defauts.push(`rapport de E2 : periods_persisted=${rendu(rapport.periods_persisted)}, attendu ${NOMBRE_DE_SESSIONS}`);
        }
        defauts.push(...defautsDeReechantillonnage('rapport de E2', rapport));
        // Produit depuis les lignes persistees, dont le sens n'a pas change : le
        // meme reechantillonnage que le rapport final de la conduite (E1).
        const r1 = reechantillonnage(s.e1.resultat);
        const r2 = reechantillonnage(rapport);
        if (r1 !== null && r2 !== null) {
          for (const serie of ['per_period', 'cumulative'] as const) {
            for (const a of r1[serie]) {
              const b = r2[serie].find((x) => x.periode === a.periode);
              if (b === undefined) continue;
              const diff = (x: number | null, y: number | null): boolean => x === null || y === null || Math.abs(x - y) > EPS;
              if (diff(a.ratio, b.ratio) || diff(a.lower, b.lower) || diff(a.upper, b.upper)) {
                defauts.push(`${serie} P${nn(a.periode)} : E2 ${rendu({ ratio: b.ratio, lower: b.lower, upper: b.upper })} differe du rapport final de la conduite ${rendu({ ratio: a.ratio, lower: a.lower, upper: a.upper })}`);
              }
            }
          }
        }
        const notees = periodesNoteesDuRapport(rapport).size;
        if (notees !== NOMBRE_DE_SESSIONS) defauts.push(`rapport de E2 : ${notees} periode(s) notee(s), attendu ${NOMBRE_DE_SESSIONS}`);
      }
      aucunDefaut(defauts, 'rapport-final-avec-reechantillonnage-au-dela-de-1-mio');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T81.A2 — relance sur une campagne entierement notee : aucune session, aucune ligne persistee modifiee, autant de periodes notees au rapport qu en base',
    () => {
      const s = scenario();
      exigePreconditions(s);
      // Controles negatifs : compteurs vivants, instantane non vide.
      exige(s.enregistrementsE1 === NOMBRE_DE_SESSIONS, 'compteur-de-sessions-vivant', `COMPTEUR-CREUX : ${s.enregistrementsE1} session(s) consignee(s) a E1`);
      exige(
        tailleTable(s.avantE2, 'bench_claude_cli_periods') === NOMBRE_DE_SESSIONS && tailleTable(s.avantE2, 'bench_f_platform_pilot_periods') === NOMBRE_DE_SESSIONS,
        'instantane-couvre-sessions-et-notations',
        `INSTANTANE-CREUX : ${rendu([...s.avantE2.entries()].map(([t, m]) => [t, [...m.values()].reduce((a, b) => a + b, 0)]))}`,
      );

      const defauts: string[] = [];
      // 1. Aucune session.
      if (s.enregistrementsE2 > 0 || s.journauxE2.length > 0) {
        defauts.push(`E2 : ${s.enregistrementsE2} session(s) du faux claude consignee(s), ${s.journauxE2.length} journal(aux) de session ${rendu(s.journauxE2.slice(0, 8))}`);
      }
      // 2. Aucune ligne persistee modifiee ni supprimee ; ni session ni notation ajoutee.
      for (const [table, avant] of s.avantE2) {
        const apres = s.apresE2.get(table) ?? new Map<string, number>();
        let disparues = 0;
        for (const [h, n] of avant) disparues += Math.max(0, n - (apres.get(h) ?? 0));
        if (disparues > 0) defauts.push(`${table} : ${disparues} ligne(s) de l'instantane modifiee(s) ou supprimee(s) par E2`);
      }
      for (const table of ['bench_claude_cli_periods', 'bench_f_platform_pilot_periods']) {
        const n0 = tailleTable(s.avantE2, table);
        const n1 = tailleTable(s.apresE2, table);
        if (n1 !== n0) defauts.push(`${table} : ${n0} ligne(s) avant E2, ${n1} apres`);
      }
      // 3. Le rapport porte les periodes notees de la base, ni plus ni moins.
      defauts.push(...defautsDeSortie(s));
      if (s.e2.exit === 0 && s.e2.resultat !== null) {
        const duRapport = periodesNoteesDuRapport(s.e2.resultat);
        const enBase = new Map(s.noteesFinales.map((l) => [`${l.trajectory_key}#${String(l.period_index)}`, l.commit_sha]));
        if (duRapport.size !== enBase.size) defauts.push(`rapport de E2 : ${duRapport.size} periode(s) notee(s), la base en porte ${enBase.size}`);
        for (const [cle, commit] of enBase) {
          if (!duRapport.has(cle)) defauts.push(`rapport de E2 : periode notee ${cle} absente`);
          else if (duRapport.get(cle) !== null && duRapport.get(cle) !== commit) defauts.push(`rapport de E2 : ${cle} au commit ${rendu(duRapport.get(cle))}, la base porte ${commit}`);
        }
        for (const cle of duRapport.keys()) if (!enBase.has(cle)) defauts.push(`rapport de E2 : periode notee ${cle} sans ligne en base`);
        if (s.e2.resultat.periods_persisted !== s.sessionsFinales.length) {
          defauts.push(`rapport de E2 : periods_persisted=${rendu(s.e2.resultat.periods_persisted)}, la base porte ${s.sessionsFinales.length} session(s)`);
        }
      }
      aucunDefaut(defauts, 'campagne-terminee-relue-sans-session-ni-reecriture');
    },
    CASE_TIMEOUT_MS,
  );
});
