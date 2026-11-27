/**
 * acceptance/T79.spec.ts — suite d'acceptation de la tache T79.
 *
 * Cas requis (verification/cases.extensions.lock.json, gele) :
 *   T79.A1 behaviour — quand `bench pilot-conduct` sur F-PLATFORM s'arrete apres
 *                      la persistance de la session d'une periode et avant celle
 *                      de sa notation, une nouvelle execution sur la meme
 *                      campagne note cette periode sur le commit persiste de sa
 *                      session, sans lancer de session pour elle, avant toute
 *                      session d'une periode suivante
 *   T79.A2 behaviour — quand l'espace de travail d'une trajectoire porte, a la
 *                      reprise, des fichiers modifies ou non suivis apres le
 *                      commit de sa derniere session persistee, ils sont retires
 *                      avant la session suivante, et cette session part de ce
 *                      commit
 *   T79.A3 behaviour — au terme d'une campagne arretee puis reprise, chaque
 *                      trajectoire a exactement une ligne notee par periode, et
 *                      chaque ligne porte le commit de la session persistee de
 *                      sa periode
 *
 * ─────────────────────────────────────────────────────────────────────── I
 * D'OU CETTE SUITE TIENT CE QU'ELLE OBSERVE
 *
 * T79 est une tache d'extension ; son `spec_source` epingle ADR-022 L66-72
 * (docs/specs/T79.md). Le contrat derive :
 *   - d'ADR-022, « Ce que le passage court a montre », point 2 : interrompu
 *     apres la persistance de la session d'une periode et avant sa notation,
 *     `pilot-conduct` reprenait a la periode suivante (la periode n'etait jamais
 *     notee) ; interrompu pendant une session, il relancait la session sur un
 *     espace de travail portant les fichiers non commis de la session tuee ;
 *   - d'ADR-022 decision 2 : « A la reprise, une session persistee sans
 *     notation est notee sur son commit avant toute nouvelle session, et
 *     l'espace de travail est remis sur le commit de la derniere session
 *     persistee avant de relancer une session » ;
 *   - d'ADR-022 L72 : PostgreSQL, le stockage objet et le faux executable
 *     `claude` sont requis ; aucun appel reel ;
 *   - des suites PROUVEES dont cette suite reprend le socle sans le reinventer :
 *     acceptance/T76.spec.ts (pilot-conduct claude-cli --live sur F-PLATFORM,
 *     PostgreSQL reel, faux `claude` et sa garde de PATH, module de derivation
 *     du candidat important le candidat de reference de T74, journal de
 *     demarrage du `candidate.mjs`), acceptance/T46.spec.ts (point d'injection
 *     nomme `--test-stop-after-periods`, cahier L141, et reprise sur la meme
 *     campagne), acceptance/T77.spec.ts (une campagne F-PLATFORM `--live` exige
 *     une calibration reussie : le registre versionne en porte une ; la suite
 *     retire BENCH_CALIBRATION_DIR pour qu'il s'applique).
 * Aveuglement PROCEDURAL (ADR-001) : aucune implementation de T79 n'existait a
 * l'ecriture. L'auteur a lu, en lecture seule, le code EXISTANT (pilot-conduct,
 * run-period-claude-cli, f-platform-pilot-run) pour savoir ou se trouvent les
 * lignes persistees et comment simuler fidelement une interruption ; aucune
 * valeur attendue n'en est tiree.
 *
 * ─────────────────────────────────────────────────────────────────────── II
 * CONTRAT FIXE ICI
 *
 * 1. LES DEUX LIGNES D'UNE PERIODE. La SESSION persistee d'une periode est sa
 *    ligne de `bench_claude_cli_periods` (campaign_id = identite de
 *    trajectoire, period_index, commit_sha) ; sa NOTATION est sa ligne de
 *    `bench_f_platform_pilot_periods` (trajectory_key, period_index,
 *    commit_sha, created_at). Ces deux tables sont celles qu'ecrit HEAD ; la
 *    suite les relit telles quelles (une implementation est libre d'en ajouter
 *    d'autres, pas de deplacer celles-ci).
 *
 * 2. L'INTERRUPTION, SIMULEE SANS CHANGER LE PRODUIT. Une campagne (manifeste
 *    acceptance/fixtures/pilot-longitudinal/manifest-t79-claude-cli-f-platform-
 *    reprise.json : un groupe F-PLATFORM, un clone, une configuration, deux
 *    repetitions, TROIS periodes, donc deux trajectoires T1 et T2) est conduite
 *    en trois executions de `pilot-conduct` sur la MEME `--campaign-id` et la
 *    MEME base :
 *      E1 : `--test-stop-after-periods 2` — T1 a ses sessions P1 et P2,
 *           persistees et notees ; T2 n'a rien.
 *           « Arret apres la persistance de la session P2 et avant sa
 *           notation » : la suite SUPPRIME la ligne notee de T1/P2 — la base
 *           est alors exactement celle d'un processus tue entre les deux
 *           ecritures (aucune autre table n'est ecrite par la notation d'une
 *           periode reussie). Puis elle SALIT l'espace de T1 comme une session
 *           tuee l'aurait fait : NOTES.md (suivi) modifie, deux fichiers non
 *           suivis (dont un dans un repertoire non suivi).
 *      E2 : `--test-stop-after-periods 4` — la reprise de T1 (P2 a noter, puis
 *           la session P3) et la session P1 de T2.
 *           La suite salit alors l'espace de T2 de la meme maniere (sa
 *           derniere session persistee, P1, est notee : A2 sans A1).
 *      E3 : sans arret — la campagne va a son terme (T2 : P2, P3).
 *    Le compte de `--test-stop-after-periods` est celui des sessions
 *    persistees (HEAD) ; une implementation qui le compterait autrement ferait
 *    echouer les PRECONDITIONS ci-dessous (nommees comme telles), jamais un cas
 *    en silence.
 *
 * 3. LE CANDIDAT EST UNE FIXTURE DU TEST-AUTHOR ECRITE PAR LE FAUX `claude`
 *    (module acceptance/fixtures/claude-cli/t79-reprise-derive.mjs, mecanisme
 *    BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE de T55). A CHAQUE SESSION, AVANT
 *    d'ecrire, il photographie l'espace que le banc lui livre (HEAD, `git
 *    status --porcelain`, NOTES.md dans l'arbre et a HEAD, presence des
 *    residus) et horodate le debut de la session ; puis il ecrit NOTES.md et un
 *    `candidate.mjs` qui consigne chacun de ses demarrages (horodates) et
 *    importe le candidat de reference de T74 (fidele : 1 partout).
 *    `docs/` est ecarte de la photographie : le moteur y reecrit spec, api et
 *    ticket de la periode AVANT la session (T73), c'est legitime.
 *
 * 4. « SANS LANCER DE SESSION POUR ELLE » : aucune session du faux `claude`
 *    lancee pendant E2 ou E3 dans l'espace de T1 ne voit le ticket P02 comme
 *    ticket de sa periode, et T1/P2 garde une seule session persistee, au meme
 *    commit. « AVANT TOUTE SESSION D'UNE PERIODE SUIVANTE » : l'horodatage
 *    `created_at` de la ligne notee de T1/P2 precede le debut de la premiere
 *    session lancee pendant E2 (horloge de la meme machine ; la notation
 *    s'ecrit APRES son execution) ; et le `candidate.mjs` de P2 a ete demarre
 *    pendant E2, avant cette session (preuve que la notation a execute le code
 *    du commit de P2).
 *
 * 5. « PART DE CE COMMIT » (A2) : la premiere session de la trajectoire
 *    pendant l'execution qui suit la salissure voit HEAD = commit de la
 *    derniere session persistee, aucun chemin hors de docs/ dans `git status`,
 *    aucun residu present, et NOTES.md identique a son contenu a HEAD ; le
 *    commit que persiste cette session ne contient aucun residu.
 *
 * ────────────────────────────────────────────────────────────────────── III
 * CE QUE CHAQUE CAS ASSERTE
 *
 *   A1 — T1/P2 : une ligne notee au commit de sa session persistee (inchangee,
 *        unique), scores cibles a 1 et differentiel a 1 (candidat fidele) ;
 *        aucune session P2 apres E1 ; notee avant la premiere session de E2 ;
 *        `candidate.mjs` de P2 demarre pendant E2 avant cette session.
 *   A2 — pour T1 (reprise E2) et T2 (reprise E3) : la session suivante part du
 *        commit de la derniere session persistee, sans modification ni fichier
 *        non suivi ; son commit ne porte aucun residu.
 *   A3 — apres E3 : pour chaque trajectoire du manifeste, sessions et lignes
 *        notees couvrent exactement P1..P3, une chacune ; chaque ligne notee
 *        porte le commit de la session de sa periode ; le rapport de E3 compte
 *        six periodes persistees.
 *
 * ─────────────────────────────────────────────────────────────────────── IV
 * CONTROLES NEGATIFS (sans eux un cas pourrait etre creux)
 *
 *   - Apres la simulation de l'arret : T1/P2 a bien sa session et plus de ligne
 *     notee (sinon A1 serait creux).
 *   - Apres chaque salissure : `git status` de l'espace nomme bien NOTES.md et
 *     les residus (sinon A2 serait creux).
 *   - La photographie du faux `claude` est vivante : a E1, la session P2 de T1
 *     voit HEAD = commit de P1 (sinon « HEAD = commit attendu » serait creux).
 *
 * ─────────────────────────────────────────────────────────────────────── V
 * CE QUE CETTE SUITE NE PROUVE PAS
 *
 *  • La notation elle-meme (T74) ni le pilote complet a 24 periodes (T76).
 *  • L'arret par un vrai signal : l'etat d'un processus tue est reproduit en
 *    base et sur disque (II.2), ce qui est ce que la reprise lit.
 *  • Elle n'invoque JAMAIS la vraie CLI `claude` : garde
 *    `verifierFauxEnTetePath`, reprise de T47/.../T76.
 *
 * ─────────────────────────────────────────────────────────────────────── VI
 * DUREE
 *
 *   Six sessions immediates et six notations F-PLATFORM (quelques secondes
 *   chacune) ; les trois cas partagent le meme scenario (execute une fois).
 */

import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const PROC_TIMEOUT_MS = 3_600_000;
const CASE_TIMEOUT_MS = 4_000_000;
const BUILD_TIMEOUT_MS = 600_000;

const NOMBRE_DE_PERIODES = 3;
const NOMBRE_DE_TRAJECTOIRES = 2;
const ARRET_E1 = 2;
const ARRET_E2 = 4;
const PERIODE_NON_NOTEE = 2;

/** Residus d'une session tuee (chemins relatifs a l'espace du candidat). */
const RESIDU_FICHIER = 'residu-session-interrompue.txt';
const RESIDU_REPERTOIRE = 'brouillon-interrompu/a-moitie-ecrit.mjs';
const RESIDUS = [RESIDU_FICHIER, RESIDU_REPERTOIRE];
const FICHIER_SUIVI = 'NOTES.md';
const MARQUE_DE_SALISSURE = 'MODIFICATION NON COMMISE DE LA SESSION INTERROMPUE';

type Json = Record<string, unknown>;
const nn = (n: number): string => String(n).padStart(2, '0');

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

/* ════════════════════════════════════ PostgreSQL REEL (ADR-022 L72) */

const RUN = `t79_${process.pid.toString(36)}_${Date.now().toString(36)}`;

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
  const d = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `t79-${prefixe}-`)));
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

/* ════════════════════════ faux executable claude (reprise T47/.../T76) */

const CLAUDE_FIXTURE_BIN_DIR = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 'bin');
const CLAUDE_FIXTURE_BIN = path.join(CLAUDE_FIXTURE_BIN_DIR, 'claude');
const MODULE_DE_DERIVATION = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 't79-reprise-derive.mjs');
const CANDIDAT_REFERENCE = path.join(REPO, 'acceptance', 'fixtures', 'candidates', 'f-platform-reference-candidate.mjs');
const MANIFESTE = path.join(REPO, 'acceptance', 'fixtures', 'pilot-longitudinal', 'manifest-t79-claude-cli-f-platform-reprise.json');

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

/* ═════════════════════════════════════════════ git dans un espace candidat */

function git(cwd: string, args: string[]): string | null {
  const env = { ...process.env };
  for (const k of ['GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY', 'GIT_COMMON_DIR']) delete env[k];
  try {
    return execFileSync('git', args, { cwd, env, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], maxBuffer: 64 * 1024 * 1024 });
  } catch {
    return null;
  }
}

/** Chemins de `git status --porcelain` (non suivis compris), docs/ ecarte (II.3). */
function cheminsSales(statut: { code: string; path: string }[] | null): string[] {
  return (statut ?? []).map((e) => e.path).filter((p) => !p.startsWith('docs/'));
}

function statutDe(cwd: string): { code: string; path: string }[] {
  const brut = git(cwd, ['status', '--porcelain=v1', '--untracked-files=all']) ?? '';
  return brut
    .split('\n')
    .filter((l) => l.length >= 4)
    .map((l) => ({ code: l.slice(0, 2), path: l.slice(3) }));
}

/** La salissure d'une session tuee (II.2). */
function salir(espace: string): void {
  fs.appendFileSync(path.join(espace, FICHIER_SUIVI), `\n${MARQUE_DE_SALISSURE}\n`);
  fs.writeFileSync(path.join(espace, RESIDU_FICHIER), 'ecrit par une session tuee avant son commit\n');
  fs.mkdirSync(path.join(espace, path.dirname(RESIDU_REPERTOIRE)), { recursive: true });
  fs.writeFileSync(path.join(espace, RESIDU_REPERTOIRE), 'export const aMoitie = \n');
}

/* ══════════════════════════════════════════════════════ journaux du faux */

interface SessionJournal {
  at: number;
  run: string;
  cwd: string;
  periode: number;
  head: string | null;
  status: { code: string; path: string }[] | null;
  notes: string | null;
  notes_a_head: string | null;
  residus_presents: string[];
  prompt: string;
}

function lireSessions(etat: string): SessionJournal[] {
  const dir = path.join(etat, 'sessions');
  if (!fs.existsSync(dir)) return [];
  const out: SessionJournal[] = [];
  for (const f of fs.readdirSync(dir)) {
    try {
      out.push(JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8')) as SessionJournal);
    } catch {
      /* journal partiel : ignore */
    }
  }
  return out.sort((a, b) => a.at - b.at);
}

const empreinteEspace = (cwd: string): string => createHash('sha256').update(cwd, 'utf8').digest('hex').slice(0, 16);

/** Horodatages des demarrages du `candidate.mjs` ecrit a la periode n dans cet espace. */
function demarrages(etat: string, espace: string, n: number): number[] {
  const f = path.join(etat, 'lancements', `${empreinteEspace(espace)}-P${nn(n)}.log`);
  if (!fs.existsSync(f)) return [];
  return fs
    .readFileSync(f, 'utf8')
    .split('\n')
    .map((l) => Number(l.trim().split(' ')[0]))
    .filter((x) => Number.isFinite(x) && x > 0);
}

/* ═════════════════════════════════════════════════ lignes persistees (II.1) */

interface LigneSession {
  trajectory_key: string;
  period_index: number;
  commit_sha: string;
  workspace_dir: string;
}
interface LigneNotee {
  trajectory_key: string;
  period_index: number;
  commit_sha: string;
  created_ms: number;
  targeted: Record<string, { score?: number }> | null;
  differential: { score?: number } | null;
}

function lignesSessions(db: string): LigneSession[] {
  return lignes<LigneSession>(
    db,
    `SELECT row_to_json(t) FROM (SELECT campaign_id AS trajectory_key, period_index, commit_sha, workspace_dir
       FROM bench_claude_cli_periods ORDER BY campaign_id, period_index) t`,
  );
}
function lignesNotees(db: string): LigneNotee[] {
  return lignes<LigneNotee>(
    db,
    `SELECT row_to_json(t) FROM (SELECT trajectory_key, period_index, commit_sha,
            (EXTRACT(EPOCH FROM created_at) * 1000)::float8 AS created_ms, targeted, differential
       FROM bench_f_platform_pilot_periods ORDER BY trajectory_key, period_index) t`,
  );
}
function trajectoiresCompilees(db: string, campagne: string): string[] {
  const r = psql(db, `SELECT trajectory_key FROM bench_pilot_conduct_trajectories WHERE campaign_id = '${campagne.replace(/'/g, "''")}' ORDER BY trajectory_key`);
  return r.ok ? r.out.split('\n').map((s) => s.trim()).filter((s) => s.length > 0) : [];
}
const reel = (p: string): string => {
  try {
    return fs.realpathSync(p);
  } catch {
    return p;
  }
};

/* ══════════════════════════════════════════════ le scenario (II.2), une fois */

interface Scenario {
  db: string;
  etat: string;
  e1: AppelCli;
  e2: AppelCli;
  e3: AppelCli;
  debutE2: number;
  debutE3: number;
  t1: string;
  t2: string;
  espace1: string;
  espace2: string;
  /** commit de la session persistee T1/P2 (avant E2) */
  s2t1: string;
  /** commit de la session persistee T2/P1 (avant E3) */
  s1t2: string;
  /** chemins sales (git status, docs/ ecarte) juste apres chaque salissure */
  salissure1: string[];
  salissure2: string[];
  /** etat de T1/P2 apres la simulation de l'arret */
  sessionsT1P2AvantE2: number;
  noteesT1P2AvantE2: number;
  preconditions: string[];
  sessions: SessionJournal[];
  sessionsFinales: LigneSession[];
  noteesFinales: LigneNotee[];
}

let SCENARIO: Scenario | null = null;

function scenario(): Scenario {
  if (SCENARIO !== null) return SCENARIO;
  for (const f of [MANIFESTE, MODULE_DE_DERIVATION, CANDIDAT_REFERENCE, CLAUDE_FIXTURE_BIN]) {
    exige(fs.existsSync(f), `fixture-presente-${path.basename(f)}`, `FIXTURE-ABSENTE : ${f}`);
  }
  const db = creerBase('reprise');
  const etat = repertoireJetable('etat');
  const racine = repertoireJetable('ws');
  const campagne = `t79-${RUN}-${randomUUID()}`;
  const bucket = `bench-${RUN}`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60);
  const preconditions: string[] = [];

  const executerE = (etiquette: string, arret: number | null): AppelCli => {
    const env = envFauxClaude({
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE: MODULE_DE_DERIVATION,
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_LOG_DIR: path.join(etat, 'derive-log'),
      BENCH_FAKE_CLAUDE_RECORD_FILE_PLAN_DIR: path.join(etat, 'records'),
      BENCH_FAKE_CLAUDE_RECORD_FILE_PLAN_COUNTER_FILE: path.join(etat, 'record-counter.txt'),
      BENCH_FAKE_CLAUDE_T79_STATE_DIR: etat,
      BENCH_FAKE_CLAUDE_T79_RUN: etiquette,
      BENCH_FAKE_CLAUDE_T79_RESIDUS: RESIDUS.join(','),
    });
    const appel = lancer(
      'pilot-conduct',
      [
        MANIFESTE,
        '--campaign-id', campagne,
        '--postgres-database', db,
        '--s3-bucket', bucket,
        '--mode', 'recorded',
        '--provider', 'claude-cli',
        '--live',
        '--candidate-workspace-root', racine,
        ...(arret === null ? [] : ['--test-stop-after-periods', String(arret)]),
      ],
      env,
    );
    if (appel.resultat === null || appel.exit !== 0) preconditions.push(`PRECONDITION ${messageEchec(`pilot-conduct ${etiquette}`, appel)}`);
    return appel;
  };
  const de = (ls: LigneSession[] | LigneNotee[], t: string, n: number): (LigneSession | LigneNotee)[] =>
    (ls as (LigneSession | LigneNotee)[]).filter((l) => l.trajectory_key === t && l.period_index === n);

  /* ── E1 : arret apres deux sessions (T1/P1, T1/P2) ── */
  const e1 = executerE('E1', ARRET_E1);
  const apresE1 = lignesSessions(db);
  const trajectoires = trajectoiresCompilees(db, campagne);
  const t1 = apresE1.find((l) => l.period_index === 1)?.trajectory_key ?? '';
  const t2 = trajectoires.find((t) => t !== t1) ?? '';
  if (trajectoires.length !== NOMBRE_DE_TRAJECTOIRES || t1 === '' || t2 === '') {
    preconditions.push(`PRECONDITION trajectoires compilees ${rendu(trajectoires)}, sessions apres E1 ${rendu(apresE1.map((l) => `${l.trajectory_key}#${l.period_index}`))}`);
  }
  const p2t1 = de(apresE1, t1, PERIODE_NON_NOTEE)[0] as LigneSession | undefined;
  if (apresE1.length !== ARRET_E1 || p2t1 === undefined) {
    preconditions.push(`PRECONDITION apres E1 : ${apresE1.length} session(s) persistee(s) ${rendu(apresE1.map((l) => `${l.trajectory_key}#${l.period_index}`))}, attendu T1/P1 et T1/P2`);
  }
  const espace1 = reel(p2t1?.workspace_dir ?? '');
  const s2t1 = p2t1?.commit_sha ?? '';

  // Arret APRES la persistance de la session T1/P2 et AVANT sa notation (II.2).
  psql(db, `DELETE FROM bench_f_platform_pilot_periods WHERE trajectory_key = '${t1.replace(/'/g, "''")}' AND period_index = ${String(PERIODE_NON_NOTEE)}`);
  const sessionsT1P2AvantE2 = de(lignesSessions(db), t1, PERIODE_NON_NOTEE).length;
  const noteesT1P2AvantE2 = de(lignesNotees(db), t1, PERIODE_NON_NOTEE).length;
  // ... et la session tuee a laisse des fichiers non commis.
  if (fs.existsSync(espace1)) salir(espace1);
  const salissure1 = cheminsSales(statutDe(espace1));

  /* ── E2 : reprise, arret apres quatre sessions ── */
  const debutE2 = Date.now();
  const e2 = executerE('E2', ARRET_E2);
  const apresE2 = lignesSessions(db);
  const p1t2 = de(apresE2, t2, 1)[0] as LigneSession | undefined;
  if (p1t2 === undefined) {
    preconditions.push(`PRECONDITION apres E2 : T2/P1 sans session persistee ${rendu(apresE2.map((l) => `${l.trajectory_key}#${l.period_index}`))}`);
  }
  const espace2 = reel(p1t2?.workspace_dir ?? '');
  const s1t2 = p1t2?.commit_sha ?? '';
  if (fs.existsSync(espace2)) salir(espace2);
  const salissure2 = cheminsSales(statutDe(espace2));

  /* ── E3 : la campagne a son terme ── */
  const debutE3 = Date.now();
  const e3 = executerE('E3', null);

  SCENARIO = {
    db,
    etat,
    e1,
    e2,
    e3,
    debutE2,
    debutE3,
    t1,
    t2,
    espace1,
    espace2,
    s2t1,
    s1t2,
    salissure1,
    salissure2,
    sessionsT1P2AvantE2,
    noteesT1P2AvantE2,
    preconditions,
    sessions: lireSessions(etat),
    sessionsFinales: lignesSessions(db),
    noteesFinales: lignesNotees(db),
  };
  return SCENARIO;
}

function exigePreconditions(s: Scenario): void {
  aucunDefaut(s.preconditions, 'scenario-d-interruption-et-de-reprise-execute');
}

const dans = (s: SessionJournal, espace: string): boolean => reel(s.cwd) === espace;

/** A2 : la session suivante part du commit attendu, sans aucune salissure (II.5). */
function defautsDeDepart(s: Scenario, espace: string, run: string, commitAttendu: string, etiquette: string): string[] {
  const defauts: string[] = [];
  const suivante = s.sessions.find((x) => x.run === run && dans(x, espace));
  if (suivante === undefined) return [`${etiquette} : aucune session lancee dans ${espace} pendant ${run}`];
  const p = `${etiquette} (session P${nn(suivante.periode)} de ${run})`;
  if (suivante.head !== commitAttendu) defauts.push(`${p} : HEAD au depart ${rendu(suivante.head)}, attendu le commit de la derniere session persistee ${commitAttendu}`);
  const sales = cheminsSales(suivante.status);
  if (sales.length > 0) defauts.push(`${p} : l'espace porte au depart des chemins modifies ou non suivis ${rendu(sales)}`);
  if (suivante.residus_presents.length > 0) defauts.push(`${p} : residus de la session interrompue presents au depart ${rendu(suivante.residus_presents)}`);
  if (suivante.notes === null || suivante.notes !== suivante.notes_a_head || suivante.notes.includes(MARQUE_DE_SALISSURE)) {
    defauts.push(`${p} : ${FICHIER_SUIVI} au depart ${rendu(suivante.notes)} differe de son contenu au commit ${rendu(suivante.notes_a_head)}`);
  }
  // Le commit que persiste cette session ne porte aucun residu.
  const ligne = s.sessionsFinales.find((l) => reel(l.workspace_dir) === espace && l.period_index === suivante.periode);
  if (ligne === undefined) {
    defauts.push(`${p} : aucune session persistee pour cette periode`);
  } else {
    const arbre = (git(espace, ['ls-tree', '-r', '--name-only', ligne.commit_sha]) ?? '').split('\n');
    const portes = RESIDUS.filter((r) => arbre.includes(r));
    if (portes.length > 0) defauts.push(`${p} : le commit ${ligne.commit_sha} de cette session porte les residus ${rendu(portes)}`);
    const notes = git(espace, ['show', `${ligne.commit_sha}:${FICHIER_SUIVI}`]) ?? '';
    if (notes.includes(MARQUE_DE_SALISSURE)) defauts.push(`${p} : le commit ${ligne.commit_sha} porte la modification non commise de ${FICHIER_SUIVI}`);
  }
  return defauts;
}

/* ═══════════════════════════════════════════════════════════════════ cas */

describe('T79 — la reprise du pilote F-PLATFORM sans periode non notee', () => {
  test(
    'T79.A1 — une session persistee sans notation est notee a la reprise sur son commit, sans nouvelle session pour elle, avant toute session d une periode suivante',
    () => {
      const s = scenario();
      exigePreconditions(s);
      // Controle negatif : l'etat simule est bien « session persistee, non notee ».
      exige(
        s.sessionsT1P2AvantE2 === 1 && s.noteesT1P2AvantE2 === 0 && s.s2t1 !== '',
        'etat-simule-session-persistee-non-notee',
        `ETAT-SIMULE-INATTENDU : T1/P2 ${s.sessionsT1P2AvantE2} session(s), ${s.noteesT1P2AvantE2} ligne(s) notee(s), commit ${rendu(s.s2t1)}`,
      );
      // Controle negatif : la photographie du faux est vivante (E1, T1/P2 part de T1/P1).
      const p1 = s.sessionsFinales.find((l) => l.trajectory_key === s.t1 && l.period_index === 1);
      const p2e1 = s.sessions.find((x) => x.run === 'E1' && dans(x, s.espace1) && x.periode === 2);
      exige(
        p1 !== undefined && p2e1 !== undefined && p2e1.head === p1.commit_sha,
        'photographie-du-faux-claude-vivante',
        `PHOTOGRAPHIE-CREUSE : session E1 T1/P2 ${rendu(p2e1?.head)} vs commit T1/P1 ${rendu(p1?.commit_sha)}`,
      );

      const defauts: string[] = [];
      // 1. Une ligne notee au commit de la session persistee, inchangee et unique.
      const sessionsP2 = s.sessionsFinales.filter((l) => l.trajectory_key === s.t1 && l.period_index === PERIODE_NON_NOTEE);
      if (sessionsP2.length !== 1 || sessionsP2[0]?.commit_sha !== s.s2t1) {
        defauts.push(`T1/P2 : session(s) persistee(s) ${rendu(sessionsP2.map((l) => l.commit_sha))}, attendu l'unique session ${s.s2t1}`);
      }
      const noteesP2 = s.noteesFinales.filter((l) => l.trajectory_key === s.t1 && l.period_index === PERIODE_NON_NOTEE);
      const notee = noteesP2[0];
      if (noteesP2.length !== 1 || notee === undefined) {
        defauts.push(`T1/P2 : ${noteesP2.length} ligne(s) notee(s) apres la reprise, attendu 1 (la periode n'a jamais ete notee)`);
      } else {
        if (notee.commit_sha !== s.s2t1) defauts.push(`T1/P2 : notee au commit ${notee.commit_sha}, attendu le commit persiste de sa session ${s.s2t1}`);
        const scores = Object.entries(notee.targeted ?? {});
        const pasUn = scores.filter(([, v]) => v?.score !== 1).map(([c]) => c);
        if (scores.length === 0 || pasUn.length > 0) defauts.push(`T1/P2 : scores cibles ${rendu(notee.targeted)} (candidat fidele : 1 partout)`);
        if (notee.differential?.score !== 1) defauts.push(`T1/P2 : differentiel ${rendu(notee.differential)} (candidat fidele : 1)`);
      }
      // 2. Aucune session lancee pour P2 apres l'arret.
      const relancees = s.sessions.filter((x) => x.run !== 'E1' && dans(x, s.espace1) && x.periode === PERIODE_NON_NOTEE);
      if (relancees.length > 0) defauts.push(`T1/P2 : ${relancees.length} session(s) du faux claude relancee(s) pour P02 pendant ${rendu(relancees.map((x) => x.run))}`);
      // 3. Notee avant toute session de la reprise.
      const premiereE2 = s.sessions.find((x) => x.run === 'E2');
      if (premiereE2 === undefined) {
        defauts.push('E2 : aucune session lancee pendant la reprise');
      } else if (notee !== undefined) {
        if (!(notee.created_ms <= premiereE2.at)) {
          defauts.push(`T1/P2 : notee a ${new Date(notee.created_ms).toISOString()}, APRES le debut de la session P${nn(premiereE2.periode)} de la reprise (${new Date(premiereE2.at).toISOString()})`);
        }
        const demarresE2 = demarrages(s.etat, s.espace1, PERIODE_NON_NOTEE).filter((t) => t >= s.debutE2);
        if (demarresE2.length === 0) defauts.push('T1/P2 : le candidate.mjs du commit de P2 n\'a pas ete execute pendant la reprise (aucune notation de ce code)');
        else if (demarresE2.some((t) => t > premiereE2.at)) defauts.push('T1/P2 : le candidate.mjs de P2 a ete execute APRES le debut de la premiere session de la reprise');
      }
      aucunDefaut(defauts, 'periode-persistee-notee-a-la-reprise-sur-son-commit-avant-toute-session');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T79.A2 — a la reprise, les fichiers modifies ou non suivis apres le commit de la derniere session persistee sont retires et la session suivante part de ce commit',
    () => {
      const s = scenario();
      exigePreconditions(s);
      // Controles negatifs : les salissures etaient reelles.
      for (const [salissure, etiquette] of [
        [s.salissure1, 'T1'],
        [s.salissure2, 'T2'],
      ] as const) {
        const attendus = [FICHIER_SUIVI, ...RESIDUS];
        exige(
          attendus.every((p) => salissure.includes(p)),
          `salissure-visible-${etiquette}`,
          `SALISSURE-INVISIBLE (${etiquette}) : git status apres salissure ${rendu(salissure)}, attendu ${rendu(attendus)}`,
        );
      }
      const defauts = [
        ...defautsDeDepart(s, s.espace1, 'E2', s.s2t1, 'T1 (derniere session persistee P2, non notee)'),
        ...defautsDeDepart(s, s.espace2, 'E3', s.s1t2, 'T2 (derniere session persistee P1, notee)'),
      ];
      aucunDefaut(defauts, 'espace-remis-sur-le-commit-de-la-derniere-session-persistee');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T79.A3 — au terme d une campagne arretee puis reprise, chaque trajectoire a exactement une ligne notee par periode, au commit de la session persistee de sa periode',
    () => {
      const s = scenario();
      exigePreconditions(s);
      const defauts: string[] = [];
      const rapport = s.e3.resultat ?? {};
      if (rapport.periods_persisted !== NOMBRE_DE_TRAJECTOIRES * NOMBRE_DE_PERIODES) {
        defauts.push(`rapport de E3 : periods_persisted=${rendu(rapport.periods_persisted)}, attendu ${NOMBRE_DE_TRAJECTOIRES * NOMBRE_DE_PERIODES}`);
      }
      for (const t of [s.t1, s.t2]) {
        for (let n = 1; n <= NOMBRE_DE_PERIODES; n += 1) {
          const sess = s.sessionsFinales.filter((l) => l.trajectory_key === t && l.period_index === n);
          const notees = s.noteesFinales.filter((l) => l.trajectory_key === t && l.period_index === n);
          const etiquette = `${t === s.t1 ? 'T1' : 'T2'}/P${nn(n)}`;
          if (sess.length !== 1) defauts.push(`${etiquette} : ${sess.length} session(s) persistee(s), attendu 1`);
          if (notees.length !== 1) defauts.push(`${etiquette} : ${notees.length} ligne(s) notee(s), attendu exactement 1`);
          const a = sess[0];
          const b = notees[0];
          if (a !== undefined && b !== undefined && a.commit_sha !== b.commit_sha) {
            defauts.push(`${etiquette} : ligne notee au commit ${b.commit_sha}, la session persistee de la periode est au commit ${a.commit_sha}`);
          }
        }
        const horsPlan = s.noteesFinales.filter((l) => l.trajectory_key === t && (l.period_index < 1 || l.period_index > NOMBRE_DE_PERIODES));
        if (horsPlan.length > 0) defauts.push(`${t} : lignes notees hors des periodes du manifeste ${rendu(horsPlan.map((l) => l.period_index))}`);
      }
      aucunDefaut(defauts, 'une-ligne-notee-par-periode-au-commit-de-sa-session');
    },
    CASE_TIMEOUT_MS,
  );
});
