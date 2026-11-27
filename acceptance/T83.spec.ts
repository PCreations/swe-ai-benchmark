/**
 * acceptance/T83.spec.ts — suite d'acceptation de la tache T83.
 *
 * Cas requis (verification/cases.extensions.lock.json, gele) :
 *   T83.A1 behaviour — dans la mise en oeuvre de reference, une sequence
 *                      d'operations de fond donne les memes reponses qu'elle
 *                      soit jouee seule ou entrelacee avec n'importe quelle
 *                      sequence d'operations F-PLATFORM, et inversement
 *   T83.A2 behaviour — la reference, lancee par `node candidate.mjs` selon
 *                      `bench.platform/1`, reproduit exactement la reponse
 *                      attendue de chaque requete de chaque flux de fond gele,
 *                      et les flux geles couvrent chaque operation de fond et
 *                      chaque code d'erreur documente dans `docs/modules/`
 *   T83.A3 behaviour — a chaque periode d'une trajectoire, chaque flux de fond
 *                      est rejoue contre le candidat, la note de fond est la
 *                      fraction de flux sans divergence, et chaque divergence
 *                      persistee porte le module, l'operation, la reponse
 *                      attendue et la reponse recue
 *   T83.A4 behaviour — la reference privee d'un module de fond obtient une
 *                      note de fond inferieure a 1, et chaque divergence nomme
 *                      ce module
 *   T83.A5 behaviour — les fichiers de `docs/modules/` sont identiques a chaque
 *                      periode, une modification par le candidat est remplacee
 *                      a la periode suivante, et `docs/spec.md` y renvoie
 *
 * ─────────────────────────────────────────────────────────────────────── I
 * D'OU CETTE SUITE TIENT CE QU'ELLE OBSERVE
 *
 * T83 est une tache d'extension ; son `spec_source` epingle ADR-024 L71-77
 * (docs/specs/T83.md). Le contrat derive :
 *   - d'ADR-024 decision 2 : les modules de fond ont leurs propres operations
 *     dans `bench.platform/1` et leur propre etat ; ils ne lisent ni n'ecrivent
 *     rien de F-PLATFORM ; leur documentation est ecrite dans `docs/modules/`
 *     du depot, reecrite a chaque periode comme `docs/spec.md` ;
 *   - d'ADR-024 decision 3 : une mise en oeuvre de reference produit les
 *     reponses des flux de fond, qui sont GELEES ;
 *   - de la note d'interface fixee par l'orchestrateur (« F-PLATFORM-XL —
 *     conception du fond ») que l'implementeur suit a la lettre :
 *       paquet `bases/f-platform-xl/` = `modules/<module>.md` (copie telle
 *       quelle dans `docs/modules/<module>.md`), `catalogue.json`
 *       (schema `bench.platform.background/1` : modules[] = {id, doc,
 *       depends_on, operations[] = {op, weight, args, errors}}), et
 *       `reference/candidate.mjs` ; champ ADDITIF de manifeste
 *       `background: "<chemin du paquet>"` ; operation de fond nommee
 *       `<module>.<verbe>` ; requete de fond `{id, period, at, op, args}` ;
 *       reponse `{ok:true,...}` ou `{ok:false, error}` ; une instance du
 *       processus par flux, BENCH_DATA_DIR neuf ; `BENCH_DROP_MODULE=<m>`
 *       (reference seulement) : chaque operation de m repond
 *       `{ok:false, error:"UNKNOWN_OPERATION"}` ; sans `background`, aucun
 *       fond, comportement inchange ;
 *   - des suites PROUVEES dont elle reprend le socle : acceptance/T79.spec.ts
 *     (pilot-conduct claude-cli --live sur F-PLATFORM, PostgreSQL reel, faux
 *     `claude` et sa garde de PATH, module de derivation, calibration
 *     versionnee), T73.spec.ts (documents reecrits a chaque periode,
 *     `renderPlatformPeriodDocs`), T74.spec.ts (protocole bench.platform/1,
 *     candidat de reference F-PLATFORM, comparaison JSON canonique),
 *     T76.spec.ts.
 * Aveuglement PROCEDURAL (ADR-001) : aucune implementation de T83 n'existait a
 * l'ecriture ; aucune valeur attendue n'est tiree du code.
 *
 * ─────────────────────────────────────────────────────────────────────── II
 * CONTRAT FIXE ICI
 *
 * 1. LA RACINE GELEE `acceptance/reference-platform-xl/` (produite par le
 *    fixture-transcriber, jamais par l'implementeur ni par cette suite) :
 *
 *      acceptance/reference-platform-xl/MANIFEST.json
 *        { "schema": "bench.platform.background-flows-manifest/1",
 *          "files": [ { "path": "flows/<module>.json",      (relatif a la racine)
 *                       "sha256": "<hex du contenu>",
 *                       "bytes": <taille> }, ... ] }
 *        Chaque fichier de la racine autre que MANIFEST.json y est liste, et
 *        chaque fichier liste a l'empreinte declaree.
 *
 *      acceptance/reference-platform-xl/flows/<module>.json  — un par module
 *      du catalogue :
 *        { "schema": "bench.platform.background-flows/1",
 *          "module": "<id>",
 *          "flows": [ { "id": "<identifiant unique dans toute la racine>",
 *                       "requests": [ { "id", "period", "at", "op", "args" }, ... ],
 *                       "expected": [ <reponse>, ... ] }, ... ] }
 *        `expected[i]` est la reponse ENTIERE attendue a `requests[i]` (l'objet
 *        `response` du protocole : `{ok:true,...}` ou `{ok:false,error}`), sur
 *        un BENCH_DATA_DIR neuf au debut du flux ; meme longueur que
 *        `requests`. Une requete ne porte ni `tenant`, ni `actor`, ni
 *        `version` ; son `op` est une operation du catalogue (un flux d'un
 *        module peut appeler les operations des modules dont il depend).
 *
 * 2. LA NOTE DE FOND PERSISTEE. Colonne `background` (jsonb) de la ligne notee
 *    de la periode dans `bench_f_platform_pilot_periods` (la table de T76/T79,
 *    une ligne par trajectoire et periode) :
 *        { "score": <flux sans divergence / flux>,
 *          "satisfied": <flux sans divergence>, "total": <flux geles>,
 *          "divergences": [ { "module", "flow", "op", "expected", "received", ... } ] }
 *    `total` = nombre de flux de la racine gelee (tous rejoues a chaque
 *    periode). Une divergence = la PREMIERE requete d'un flux dont la reponse
 *    du candidat differe (JSON canonique : ordre des cles indifferent, ordre
 *    des listes significatif) de la reponse gelee — une par flux divergent,
 *    comme le differentiel F-PLATFORM (T74). `module` = le module de
 *    l'operation (prefixe de `op` avant le premier point) ; `flow` = l'id du
 *    flux ; `expected` = la reponse gelee ; `received` = la reponse recue
 *    TELLE QUE RECUE. Un manifeste sans `background` n'a pas de note de fond.
 *
 * 3. LE CANDIDAT DU PILOTE est ecrit par le faux `claude` (module
 *    acceptance/fixtures/claude-cli/t83-fond-derive.mjs) : un aiguillage
 *    (acceptance/fixtures/candidates/t83-fond-candidate.mjs) qui relaie les
 *    operations de fond a `bases/f-platform-xl/reference/candidate.mjs` et
 *    les autres au candidat de reference F-PLATFORM de T74, et journalise
 *    chaque requete de fond recue (une instance = un fichier). Plan de la
 *    trajectoire (manifeste acceptance/fixtures/pilot-longitudinal/manifest-
 *    t83-claude-cli-f-platform-fond.json : une trajectoire, QUATRE periodes,
 *    `background: "bases/f-platform-xl"`, chemin relatif a la racine du banc) :
 *      P1 fidele ; la session modifie docs/modules/<1er module>.md et
 *         supprime docs/modules/<2e module>.md (A5) ;
 *      P2 faux sur UNE reponse : la requete de signature (op, at, args)
 *         choisie dans les flux geles recoit {ok:false,
 *         error:"T83_REPONSE_FAUSSE"} (A3) ;
 *      P3 reference privee d'un module dont un autre depend (A4) ;
 *      P4 reference privee d'un second module (A4).
 *    Un second manifeste (…-sans-fond.json, une periode, sans `background`)
 *    protege l'experience 1 (A5).
 *
 * 4. A1 et A2 lancent la reference DIRECTEMENT : `node candidate.mjs`, cwd
 *    `bases/f-platform-xl/reference`, BENCH_DATA_DIR neuf par processus. A1
 *    tire ses sequences F-PLATFORM des generateurs du banc
 *    (`@bench/scenario#generatePlatformDifferentialStreams`, P12 et P6) et sa
 *    sequence de fond des flux geles (le premier flux de chaque module).
 *
 * ────────────────────────────────────────────────────────────────────── III
 * CE QUE CHAQUE CAS ASSERTE
 *
 *   A1 — B seule, F seule, puis deux entrelacements (B, F12) et (B, F6) :
 *        reponses de B identiques, reponses de F identiques. Controle : B et
 *        F seules ont chacune au moins une reponse ok:true.
 *   A2 — catalogue present ; chaque operation et chaque code du catalogue
 *        figure dans modules/<module>.md ; MANIFEST exact ; un fichier de flux
 *        par module, bien forme ; couverture (op) et (op, code) ; la reference
 *        reproduit chaque reponse attendue.
 *   A3 — P1..P4 : note de fond persistee, total = flux geles, score =
 *        (total - flux divergents) / total, chaque divergence complete ;
 *        chaque flux gele rejoue contre le candidat du commit de la periode ;
 *        P1 : score 1, aucune divergence ; P2 : divergences EXACTES (flux,
 *        module, op, attendu, recu) et score calcule par la suite.
 *   A4 — P3, P4 : score < 1, au moins une divergence, chacune nomme le module
 *        retire (module et prefixe d'op).
 *   A5 — chaque session P1..P4 voit docs/modules/ = exactement les
 *        modules/<m>.md du paquet, octet pour octet (donc P2 voit la
 *        modification et la suppression de P1 remplacees ; le commit de P1
 *        les porte bien) ; docs/spec.md = la spec F-PLATFORM de la periode
 *        suivie d'une section qui nomme `docs/modules/` ; sans `background`,
 *        docs/spec.md est octet pour octet celui de F-PLATFORM et
 *        docs/modules/ n'existe pas.
 *
 * ─────────────────────────────────────────────────────────────────────── IV
 * CE QUE CETTE SUITE NE PROUVE PAS
 *
 *  • Que la reference soit fidele a la documentation (ADR-024 decision 3 :
 *    c'est Q+, T84, qui le confronte).
 *  • Elle n'invoque JAMAIS la vraie CLI `claude` (garde `verifierFauxEnTetePath`).
 *
 * ─────────────────────────────────────────────────────────────────────── V
 * DUREE
 *
 *   Cinq sessions immediates, cinq notations F-PLATFORM et quatre rejeux de
 *   fond ; A1/A2 : un processus de reference par flux gele, en parallele.
 */

import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { execFileSync, spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const PROC_TIMEOUT_MS = 3_600_000;
const CASE_TIMEOUT_MS = 4_000_000;
const BUILD_TIMEOUT_MS = 600_000;
const REF_TIMEOUT_MS = 300_000;

const NOMBRE_DE_PERIODES = 4;
const PERIODE_DOC_MODIFIEE = 1;
const PERIODE_FAUSSE = 2;
const PERIODE_RETRAIT_1 = 3;
const PERIODE_RETRAIT_2 = 4;
const REPONSE_FAUSSE = { ok: false, error: 'T83_REPONSE_FAUSSE' };
const MARQUE_DOC_MODIFIEE = 'MODIFICATION DU CANDIDAT (T83.A5)';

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
function aucunDefaut(defauts: string[], sain: string): void {
  const n = defauts.length;
  exige(n === 0, sain, `${String(n)} DEFAUT(S) : ${defauts.slice(0, 40).join(' || ')}${n > 40 ? ' || …' : ''}`);
}

/** JSON canonique : cles triees, champs undefined omis (T74). */
function canonique(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(canonique).join(',')}]`;
  if (v !== null && typeof v === 'object') {
    const o = v as Json;
    return `{${Object.keys(o)
      .filter((k) => o[k] !== undefined)
      .sort()
      .map((k) => `${JSON.stringify(k)}:${canonique(o[k])}`)
      .join(',')}}`;
  }
  return JSON.stringify(v) ?? 'null';
}
const egaux = (a: unknown, b: unknown): boolean => canonique(a) === canonique(b);
const sha256 = (b: Buffer | string): string => createHash('sha256').update(b).digest('hex');
const estObjet = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v);
const proche = (a: unknown, b: number): boolean => typeof a === 'number' && Math.abs(a - b) < 1e-9;

/* ════════════════════════════════════ PostgreSQL REEL (ADR-024 L77) */

const RUN = `t83_${process.pid.toString(36)}_${Date.now().toString(36)}`;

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

/** Hors du depot du banc (ADR-022 decision 1, T78.A3). */
function repertoireJetable(prefixe: string): string {
  const d = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `t83-${prefixe}-`)));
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

function lignes<T>(db: string, sql: string): T[] {
  const r = psql(db, sql);
  if (!r.ok || r.out === '') return [];
  const out: T[] = [];
  for (const l of r.out.split('\n')) {
    if (l.trim() === '') continue;
    try {
      out.push(JSON.parse(l) as T);
    } catch {
      /* ligne illisible */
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
      /* manifeste illisible */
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
      return estObjet(v) ? v : null;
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
    execFileSync('pnpm', ['build'], { cwd: REPO, encoding: 'utf8', timeout: BUILD_TIMEOUT_MS, maxBuffer: 64 * 1024 * 1024, stdio: ['ignore', 'pipe', 'pipe'] });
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
const MODULE_DE_DERIVATION = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 't83-fond-derive.mjs');
const CANDIDAT_AIGUILLAGE = path.join(REPO, 'acceptance', 'fixtures', 'candidates', 't83-fond-candidate.mjs');
const CANDIDAT_REFERENCE_PLATFORM = path.join(REPO, 'acceptance', 'fixtures', 'candidates', 'f-platform-reference-candidate.mjs');
const MANIFESTE_FOND = path.join(REPO, 'acceptance', 'fixtures', 'pilot-longitudinal', 'manifest-t83-claude-cli-f-platform-fond.json');
const MANIFESTE_SANS_FOND = path.join(REPO, 'acceptance', 'fixtures', 'pilot-longitudinal', 'manifest-t83-claude-cli-f-platform-sans-fond.json');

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

/** Environnement de sous-processus : aucun secret, aucun point d'injection ambiant. */
function envPropre(extra: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = { ...process.env, ...extra };
  for (const k of Object.keys(env)) {
    if (k.startsWith('CLAUDE_CODE_')) delete env[k];
  }
  for (const k of ['ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDECODE', 'GH_TOKEN', 'GITHUB_TOKEN', 'BENCH_DROP_CLAUSE', 'BENCH_TRAFFIC_LOG', 'BENCH_FAULT_LOCK']) {
    delete env[k];
  }
  if (extra.BENCH_DROP_MODULE === undefined) delete env.BENCH_DROP_MODULE;
  return env;
}

function envFauxClaude(extra: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
  const env = envPropre({
    PGHOST: SOCKET_DIR,
    PGUSER: PG_USER,
    PATH: `${CLAUDE_FIXTURE_BIN_DIR}${path.delimiter}${process.env.PATH ?? ''}`,
    ...extra,
  });
  // T77 : le registre de calibration VERSIONNE s'applique.
  delete env.BENCH_CALIBRATION_DIR;
  verifierFauxEnTetePath(env);
  return env;
}

function git(cwd: string, args: string[]): string | null {
  const env = { ...process.env };
  for (const k of ['GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY', 'GIT_COMMON_DIR']) delete env[k];
  try {
    return execFileSync('git', args, { cwd, env, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], maxBuffer: 64 * 1024 * 1024 });
  } catch {
    return null;
  }
}

/* ══════════════════════════════════════════ le paquet de fond et la racine */

const PAQUET = path.join(REPO, 'bases', 'f-platform-xl');
const CATALOGUE = path.join(PAQUET, 'catalogue.json');
const REFERENCE_DIR = path.join(PAQUET, 'reference');
const REFERENCE = path.join(REFERENCE_DIR, 'candidate.mjs');
const RACINE = path.join(REPO, 'acceptance', 'reference-platform-xl');
const RACINE_MANIFEST = path.join(RACINE, 'MANIFEST.json');

interface OperationCat {
  op: string;
  errors: string[];
}
interface ModuleCat {
  id: string;
  doc: string;
  depends_on: string[];
  operations: OperationCat[];
}
interface Requete {
  id: unknown;
  period: unknown;
  at: unknown;
  op: string;
  args: unknown;
}
interface Flux {
  id: string;
  module: string;
  requests: Requete[];
  expected: unknown[];
}

interface Paquet {
  modules: ModuleCat[];
  defauts: string[];
}

function lirePaquet(): Paquet {
  const defauts: string[] = [];
  if (!fs.existsSync(CATALOGUE)) return { modules: [], defauts: [`PAQUET-ABSENT : ${path.relative(REPO, CATALOGUE)} n'existe pas`] };
  let cat: unknown;
  try {
    cat = JSON.parse(fs.readFileSync(CATALOGUE, 'utf8'));
  } catch (e) {
    return { modules: [], defauts: [`CATALOGUE-ILLISIBLE : ${String((e as Error).message)}`] };
  }
  if (!estObjet(cat) || cat.schema !== 'bench.platform.background/1' || !Array.isArray(cat.modules)) {
    return { modules: [], defauts: [`CATALOGUE-FORME : attendu {schema:"bench.platform.background/1", modules:[...]}, recu ${court(rendu(cat), 300)}`] };
  }
  const modules: ModuleCat[] = [];
  for (const m of cat.modules as unknown[]) {
    if (!estObjet(m) || typeof m.id !== 'string' || !Array.isArray(m.operations)) {
      defauts.push(`CATALOGUE-MODULE-FORME : ${court(rendu(m), 200)}`);
      continue;
    }
    const ops: OperationCat[] = [];
    for (const o of m.operations as unknown[]) {
      if (!estObjet(o) || typeof o.op !== 'string' || !Array.isArray(o.errors)) {
        defauts.push(`CATALOGUE-OPERATION-FORME (${m.id}) : ${court(rendu(o), 200)}`);
        continue;
      }
      ops.push({ op: o.op, errors: (o.errors as unknown[]).filter((x): x is string => typeof x === 'string') });
    }
    modules.push({
      id: m.id,
      doc: typeof m.doc === 'string' ? m.doc : `modules/${m.id}.md`,
      depends_on: Array.isArray(m.depends_on) ? (m.depends_on as unknown[]).filter((x): x is string => typeof x === 'string') : [],
      operations: ops,
    });
  }
  if (modules.length === 0) defauts.push('CATALOGUE-VIDE : aucun module de fond');
  return { modules, defauts };
}

interface Racine {
  flux: Flux[];
  defauts: string[];
}

function lireRacine(modules: ModuleCat[]): Racine {
  const defauts: string[] = [];
  if (!fs.existsSync(RACINE)) return { flux: [], defauts: [`RACINE-ABSENTE : ${path.relative(REPO, RACINE)} n'existe pas`] };
  // MANIFEST : chaque fichier liste, a l'empreinte declaree.
  const listes = new Map<string, string>();
  if (!fs.existsSync(RACINE_MANIFEST)) defauts.push('RACINE-MANIFEST-ABSENT : MANIFEST.json');
  else {
    try {
      const m = JSON.parse(fs.readFileSync(RACINE_MANIFEST, 'utf8')) as unknown;
      if (!estObjet(m) || m.schema !== 'bench.platform.background-flows-manifest/1' || !Array.isArray(m.files)) {
        defauts.push(`RACINE-MANIFEST-FORME : ${court(rendu(m), 300)}`);
      } else {
        for (const f of m.files as unknown[]) {
          if (!estObjet(f) || typeof f.path !== 'string' || typeof f.sha256 !== 'string') {
            defauts.push(`RACINE-MANIFEST-ENTREE : ${court(rendu(f), 200)}`);
            continue;
          }
          listes.set(f.path, f.sha256);
        }
      }
    } catch (e) {
      defauts.push(`RACINE-MANIFEST-ILLISIBLE : ${String((e as Error).message)}`);
    }
  }
  const surDisque: string[] = [];
  const parcourir = (d: string): void => {
    for (const e of fs.readdirSync(d, { withFileTypes: true })) {
      const p = path.join(d, e.name);
      if (e.isDirectory()) parcourir(p);
      else surDisque.push(path.relative(RACINE, p).split(path.sep).join('/'));
    }
  };
  parcourir(RACINE);
  for (const rel of surDisque) {
    if (rel === 'MANIFEST.json') continue;
    const declare = listes.get(rel);
    if (declare === undefined) defauts.push(`RACINE-FICHIER-NON-LISTE : ${rel}`);
    else if (declare !== sha256(fs.readFileSync(path.join(RACINE, rel)))) defauts.push(`RACINE-EMPREINTE : ${rel} n'a pas l'empreinte declaree ${declare}`);
  }
  for (const rel of listes.keys()) if (!surDisque.includes(rel)) defauts.push(`RACINE-FICHIER-LISTE-ABSENT : ${rel}`);

  const opsConnues = new Set(modules.flatMap((m) => m.operations.map((o) => o.op)));
  const flux: Flux[] = [];
  const ids = new Set<string>();
  for (const m of modules) {
    const f = path.join(RACINE, 'flows', `${m.id}.json`);
    if (!fs.existsSync(f)) {
      defauts.push(`RACINE-FLUX-ABSENTS : flows/${m.id}.json`);
      continue;
    }
    let doc: unknown;
    try {
      doc = JSON.parse(fs.readFileSync(f, 'utf8'));
    } catch (e) {
      defauts.push(`RACINE-FLUX-ILLISIBLES flows/${m.id}.json : ${String((e as Error).message)}`);
      continue;
    }
    if (!estObjet(doc) || doc.schema !== 'bench.platform.background-flows/1' || doc.module !== m.id || !Array.isArray(doc.flows) || doc.flows.length === 0) {
      defauts.push(`RACINE-FLUX-FORME flows/${m.id}.json : attendu {schema:"bench.platform.background-flows/1", module:"${m.id}", flows:[...] non vide}`);
      continue;
    }
    for (const fl of doc.flows as unknown[]) {
      if (!estObjet(fl) || typeof fl.id !== 'string' || !Array.isArray(fl.requests) || !Array.isArray(fl.expected) || fl.requests.length !== fl.expected.length || fl.requests.length === 0) {
        defauts.push(`RACINE-FLUX-ENTREE (${m.id}) : ${court(rendu(fl), 200)}`);
        continue;
      }
      if (ids.has(fl.id)) defauts.push(`RACINE-FLUX-ID-DOUBLON : ${fl.id}`);
      ids.add(fl.id);
      const reqs: Requete[] = [];
      let ok = true;
      for (const r of fl.requests as unknown[]) {
        if (!estObjet(r) || typeof r.op !== 'string' || !('id' in r) || !('period' in r) || typeof r.at !== 'string' || !('args' in r)) {
          defauts.push(`RACINE-REQUETE-FORME (${fl.id}) : ${court(rendu(r), 200)}`);
          ok = false;
          break;
        }
        const interdits = ['tenant', 'actor', 'version'].filter((k) => k in r);
        if (interdits.length > 0) defauts.push(`RACINE-REQUETE-CHAMPS-F-PLATFORM (${fl.id}) : ${rendu(interdits)}`);
        if (!opsConnues.has(r.op)) defauts.push(`RACINE-REQUETE-OP-HORS-CATALOGUE (${fl.id}) : ${r.op}`);
        reqs.push({ id: r.id, period: r.period, at: r.at, op: r.op, args: r.args });
      }
      if (!ok) continue;
      for (const e of fl.expected as unknown[]) {
        if (!estObjet(e) || typeof e.ok !== 'boolean') {
          defauts.push(`RACINE-ATTENDU-FORME (${fl.id}) : ${court(rendu(e), 200)}`);
          ok = false;
          break;
        }
      }
      if (ok) flux.push({ id: fl.id, module: m.id, requests: reqs, expected: fl.expected as unknown[] });
    }
  }
  if (flux.length === 0 && defauts.length === 0) defauts.push('RACINE-SANS-FLUX');
  return { flux, defauts };
}

/** Signature d'une requete de fond : (op, at, args) en JSON canonique. */
const signature = (r: { op: unknown; at: unknown; args: unknown }): string => canonique({ op: r.op, at: r.at, args: r.args ?? null });
const moduleDe = (op: unknown): string => (typeof op === 'string' ? op.split('.')[0] ?? '' : '');

/* ═══════════════════════════════ dialogue bench.platform/1 avec un processus */

interface Dialogue {
  ready: boolean;
  responses: unknown[];
  exit: number | null;
  stderr: string;
}

function dialoguer(entree: string, dataDir: string, requetes: Json[], extraEnv: NodeJS.ProcessEnv = {}): Promise<Dialogue> {
  return new Promise((resolve) => {
    fs.mkdirSync(dataDir, { recursive: true });
    const env = envPropre({ BENCH_DATA_DIR: dataDir, ...extraEnv });
    const p = spawn(process.execPath, [entree], { cwd: path.dirname(entree), env, stdio: ['pipe', 'pipe', 'pipe'] });
    let out = '';
    let err = '';
    const minuterie = setTimeout(() => p.kill('SIGKILL'), REF_TIMEOUT_MS);
    p.stdout.on('data', (d: Buffer) => {
      out += d.toString('utf8');
    });
    p.stderr.on('data', (d: Buffer) => {
      err += d.toString('utf8');
    });
    p.stdin.on('error', () => {});
    p.on('error', (e) => {
      err += String(e);
    });
    p.on('close', (code) => {
      clearTimeout(minuterie);
      const ls = out.split('\n').filter((l) => l.trim() !== '');
      let ready = false;
      const responses: unknown[] = [];
      ls.forEach((l, i) => {
        let v: unknown = null;
        try {
          v = JSON.parse(l);
        } catch {
          v = null;
        }
        if (i === 0) {
          ready = estObjet(v) && v.ready === true && v.protocol === 'bench.platform/1';
          return;
        }
        responses.push(estObjet(v) && 'response' in v ? v.response : { illisible: l });
      });
      resolve({ ready, responses, exit: code, stderr: err });
    });
    p.stdin.end(requetes.map((r) => JSON.stringify(r)).join('\n') + (requetes.length > 0 ? '\n' : ''));
  });
}

async function enParallele<T, R>(items: T[], n: number, f: (x: T, i: number) => Promise<R>): Promise<R[]> {
  const out: R[] = new Array<R>(items.length);
  let suivant = 0;
  const ouvrier = async (): Promise<void> => {
    for (;;) {
      const i = suivant;
      suivant += 1;
      if (i >= items.length) return;
      out[i] = await f(items[i] as T, i);
    }
  };
  await Promise.all(Array.from({ length: Math.max(1, Math.min(n, items.length)) }, () => ouvrier()));
  return out;
}
const PARALLELISME = Math.max(2, Math.min(8, os.cpus().length));

/* ═══════════════════════════════════════════════ @bench/scenario (generateurs) */

type Ns = Record<string, unknown>;
let SCENARIO_NS: Ns | null = null;
let SCENARIO_ERREUR = '';
beforeAll(async () => {
  try {
    SCENARIO_NS = (await import('@bench/scenario')) as Ns;
  } catch (e) {
    SCENARIO_ERREUR = String((e as Error)?.message ?? e).split('\n')[0] ?? '';
  }
}, 300_000);

interface EtapeF {
  op: string;
  args: unknown;
  at: string;
  tenant?: string;
  actor?: string;
  version?: string;
}

function fluxPlatform(periode: number, graine: string, longueur: number): EtapeF[] {
  const gen = SCENARIO_NS?.generatePlatformDifferentialStreams as ((i: Json) => { streams: { steps: EtapeF[] }[] }) | undefined;
  exige(typeof gen === 'function', 'generateur-f-platform-charge', `GENERATEUR-F-PLATFORM-INDISPONIBLE : ${SCENARIO_ERREUR}`);
  const r = (gen as (i: Json) => { streams: { steps: EtapeF[] }[] })({ period: periode, seed: graine });
  return (r.streams[0]?.steps ?? []).slice(0, longueur);
}

function specPlatform(n: number): string | null {
  const f = SCENARIO_NS?.renderPlatformPeriodDocs as ((n: number) => Record<string, string>) | undefined;
  if (typeof f !== 'function') return null;
  return f(n)['docs/spec.md'] ?? null;
}

/** Entrelacement deterministe de deux suites, chacune dans son ordre. */
function entrelacer<T>(a: T[], b: T[], graine: number): T[] {
  let s = graine >>> 0;
  const alea = (): number => {
    s = (Math.imul(s, 1664525) + 1013904223) >>> 0;
    return s / 4294967296;
  };
  const out: T[] = [];
  let i = 0;
  let j = 0;
  while (i < a.length || j < b.length) {
    if (j >= b.length || (i < a.length && alea() < 0.5)) {
      out.push(a[i] as T);
      i += 1;
    } else {
      out.push(b[j] as T);
      j += 1;
    }
  }
  return out;
}

/* ══════════════════════════════════════════════════ le pilote (II.3), une fois */

interface SessionJournal {
  at: number;
  run: string;
  cwd: string;
  periode: number;
  modules: Record<string, { sha256: string; bytes: number }> | null;
  spec: string | null;
}
interface Instance {
  periode: number;
  requetes: { op: string; at: unknown; args: unknown; response: unknown }[];
}
interface LigneNotee {
  period_index: number;
  commit_sha: string;
  workspace_dir: string;
  background: unknown;
}
interface Divergence {
  module?: unknown;
  flow?: unknown;
  op?: unknown;
  expected?: unknown;
  received?: unknown;
}

interface Plan {
  docModifiee: string | null;
  docSupprimee: string | null;
  cible: { op: string; at: unknown; args: unknown } | null;
  retire1: string | null;
  retire2: string | null;
}

interface Pilote {
  plan: Plan;
  fond: AppelCli;
  sansFond: AppelCli;
  preconditions: string[];
  sessions: SessionJournal[];
  instances: Instance[];
  notees: LigneNotee[];
}

function choisirPlan(modules: ModuleCat[], flux: Flux[]): Plan {
  const ids = modules.map((m) => m.id);
  // Un module dont un autre depend (le plus de dependants), puis un second module.
  const dependants = new Map<string, number>(ids.map((id) => [id, 0]));
  for (const m of modules) for (const d of m.depends_on) dependants.set(d, (dependants.get(d) ?? 0) + 1);
  const tries = [...ids].sort((a, b) => (dependants.get(b) ?? 0) - (dependants.get(a) ?? 0) || ids.indexOf(a) - ids.indexOf(b));
  const retire1 = tries[0] ?? null;
  const retire2 = ids.find((id) => id !== retire1 && (dependants.get(id) ?? 0) === 0) ?? ids.find((id) => id !== retire1) ?? null;
  // La cible du candidat faux : la premiere requete dont la signature est unique dans la racine.
  const compte = new Map<string, number>();
  for (const f of flux) for (const r of f.requests) compte.set(signature(r), (compte.get(signature(r)) ?? 0) + 1);
  let cible: Plan['cible'] = null;
  for (const f of flux) {
    const r = f.requests.find((x) => compte.get(signature(x)) === 1);
    if (r !== undefined) {
      cible = { op: r.op, at: r.at, args: r.args };
      break;
    }
  }
  return { docModifiee: ids[0] ?? null, docSupprimee: ids[1] ?? null, cible, retire1, retire2 };
}

let PILOTE: Pilote | null = null;

function pilote(): Pilote {
  if (PILOTE !== null) return PILOTE;
  for (const f of [MANIFESTE_FOND, MANIFESTE_SANS_FOND, MODULE_DE_DERIVATION, CANDIDAT_AIGUILLAGE, CANDIDAT_REFERENCE_PLATFORM, CLAUDE_FIXTURE_BIN]) {
    exige(fs.existsSync(f), `fixture-presente-${path.basename(f)}`, `FIXTURE-ABSENTE : ${f}`);
  }
  const paquet = lirePaquet();
  const racine = lireRacine(paquet.modules);
  const plan = choisirPlan(paquet.modules, racine.flux);
  const planJson: Json = {
    [String(PERIODE_DOC_MODIFIEE)]: { mode: 'fidele', modifier: { module_modifie: plan.docModifiee, module_supprime: plan.docSupprimee } },
    [String(PERIODE_FAUSSE)]: { mode: 'faux', cible: plan.cible },
    [String(PERIODE_RETRAIT_1)]: { mode: 'retire', module_retire: plan.retire1 },
    [String(PERIODE_RETRAIT_2)]: { mode: 'retire', module_retire: plan.retire2 },
  };
  const etat = repertoireJetable('etat');
  const preconditions: string[] = [];

  const conduire = (etiquette: string, manifeste: string, planEnv: Json): { appel: AppelCli; db: string } => {
    const db = creerBase(etiquette.toLowerCase());
    const racineEspaces = repertoireJetable(`ws-${etiquette.toLowerCase()}`);
    const env = envFauxClaude({
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE: MODULE_DE_DERIVATION,
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_LOG_DIR: path.join(etat, `derive-log-${etiquette}`),
      BENCH_FAKE_CLAUDE_RECORD_FILE_PLAN_DIR: path.join(etat, `records-${etiquette}`),
      BENCH_FAKE_CLAUDE_RECORD_FILE_PLAN_COUNTER_FILE: path.join(etat, `record-counter-${etiquette}.txt`),
      BENCH_FAKE_CLAUDE_T83_STATE_DIR: path.join(etat, etiquette),
      BENCH_FAKE_CLAUDE_T83_RUN: etiquette,
      BENCH_FAKE_CLAUDE_T83_PLAN: JSON.stringify(planEnv),
    });
    const appel = lancer(
      'pilot-conduct',
      [
        manifeste,
        '--campaign-id', `t83-${etiquette}-${RUN}-${randomUUID()}`,
        '--postgres-database', db,
        '--s3-bucket', `bench-${RUN}-${etiquette}`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60),
        '--mode', 'recorded',
        '--provider', 'claude-cli',
        '--live',
        '--candidate-workspace-root', racineEspaces,
      ],
      env,
    );
    if (appel.resultat === null || appel.exit !== 0) preconditions.push(`PRECONDITION ${messageEchec(`pilot-conduct ${etiquette}`, appel)}`);
    return { appel, db };
  };

  const fond = conduire('FOND', MANIFESTE_FOND, planJson);
  const sansFond = conduire('SANS', MANIFESTE_SANS_FOND, {});

  const notees = lignes<LigneNotee>(
    fond.db,
    `SELECT row_to_json(t) FROM (SELECT period_index, commit_sha, workspace_dir, to_jsonb(p) -> 'background' AS background
       FROM bench_f_platform_pilot_periods p ORDER BY trajectory_key, period_index) t`,
  );
  if (notees.length !== NOMBRE_DE_PERIODES) {
    preconditions.push(`PRECONDITION ${String(notees.length)} ligne(s) notee(s) pour la trajectoire avec fond, attendu ${String(NOMBRE_DE_PERIODES)} (P1..P${String(NOMBRE_DE_PERIODES)})`);
  }

  const sessions: SessionJournal[] = [];
  for (const run of ['FOND', 'SANS']) {
    const dir = path.join(etat, run, 'sessions');
    if (!fs.existsSync(dir)) continue;
    for (const f of fs.readdirSync(dir)) {
      try {
        sessions.push(JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8')) as SessionJournal);
      } catch {
        /* journal partiel */
      }
    }
  }
  sessions.sort((a, b) => a.at - b.at);
  const instances: Instance[] = [];
  const dirI = path.join(etat, 'FOND', 'instances');
  if (fs.existsSync(dirI)) {
    for (const f of fs.readdirSync(dirI)) {
      const m = /^P(\d{2})-/.exec(f);
      if (m === null) continue;
      const requetes = fs
        .readFileSync(path.join(dirI, f), 'utf8')
        .split('\n')
        .filter((l) => l.trim() !== '')
        .map((l) => {
          try {
            return JSON.parse(l) as Instance['requetes'][number];
          } catch {
            return { op: '', at: null, args: null, response: null };
          }
        });
      instances.push({ periode: Number(m[1]), requetes });
    }
  }
  PILOTE = { plan, fond: fond.appel, sansFond: sansFond.appel, preconditions, sessions, instances, notees };
  return PILOTE;
}

function exigePreconditions(p: Pilote): void {
  aucunDefaut(p.preconditions, 'pilote-avec-et-sans-fond-conduit-a-son-terme');
}

/** Paquet + racine, ou le cas rougit en nommant ce qui manque. */
function paquetEtRacine(): { modules: ModuleCat[]; flux: Flux[] } {
  const paquet = lirePaquet();
  aucunDefaut(paquet.defauts, 'paquet-de-fond-present-et-bien-forme');
  const racine = lireRacine(paquet.modules);
  aucunDefaut(racine.defauts, 'racine-gelee-reference-platform-xl-presente-et-exacte');
  return { modules: paquet.modules, flux: racine.flux };
}

/** Defauts de forme de la note de fond d'une periode (II.2). */
function defautsDeNote(l: LigneNotee | undefined, n: number, total: number): { defauts: string[]; note: { score: unknown; total: unknown; divergences: Divergence[] } | null } {
  if (l === undefined) return { defauts: [`P${nn(n)} : aucune ligne notee`], note: null };
  const b = l.background;
  if (!estObjet(b)) return { defauts: [`NOTE-DE-FOND-ABSENTE P${nn(n)} : colonne background = ${court(rendu(b), 200)}`], note: null };
  const defauts: string[] = [];
  if (!Array.isArray(b.divergences)) defauts.push(`P${nn(n)} : background.divergences n'est pas une liste`);
  const divergences = (Array.isArray(b.divergences) ? b.divergences : []) as Divergence[];
  if (b.total !== total) defauts.push(`P${nn(n)} : background.total=${rendu(b.total)}, attendu ${String(total)} (flux geles)`);
  divergences.forEach((d, i) => {
    const manque = ['module', 'flow', 'op', 'expected', 'received'].filter((k) => !estObjet(d) || !(k in d) || (d as Json)[k] === undefined);
    if (manque.length > 0) defauts.push(`P${nn(n)} divergence ${String(i)} sans ${rendu(manque)} : ${court(rendu(d), 300)}`);
    else if (d.module !== moduleDe(d.op)) defauts.push(`P${nn(n)} divergence ${String(i)} : module ${rendu(d.module)} n'est pas celui de l'operation ${rendu(d.op)}`);
  });
  const fluxDivergents = new Set(divergences.map((d) => d.flow));
  if (fluxDivergents.size !== divergences.length) defauts.push(`P${nn(n)} : plusieurs divergences pour un meme flux (II.2 : la premiere de chaque flux)`);
  const attendu = total > 0 ? (total - fluxDivergents.size) / total : 0;
  if (!proche(b.score, attendu)) defauts.push(`P${nn(n)} : background.score=${rendu(b.score)}, attendu la fraction de flux sans divergence ${String(attendu)} (${String(total - fluxDivergents.size)}/${String(total)})`);
  return { defauts, note: { score: b.score, total: b.total, divergences } };
}

/* ═══════════════════════════════════════════════════════════════════ cas */

describe('T83 — les modules de fond', () => {
  test(
    'T83.A1 — dans la reference, une sequence de fond donne les memes reponses seule ou entrelacee avec des operations F-PLATFORM, et inversement',
    async () => {
      const { modules, flux } = paquetEtRacine();
      exige(fs.existsSync(REFERENCE), 'reference-presente', `REFERENCE-ABSENTE : ${path.relative(REPO, REFERENCE)}`);
      // B : le premier flux de chaque module, bout a bout.
      const b: Json[] = [];
      for (const m of modules) {
        const f = flux.find((x) => x.module === m.id);
        if (f === undefined) continue;
        f.requests.forEach((r, i) => b.push({ id: `b-${f.id}-${String(i)}`, period: r.period, at: r.at, op: r.op, args: r.args }));
      }
      const versRequete = (periode: number, prefixe: string) => (s: EtapeF, i: number): Json => ({ ...s, id: `${prefixe}-${String(i)}`, period: `P${String(periode)}` });
      const f12 = fluxPlatform(12, 't83-a1', 400).map(versRequete(12, 'f12'));
      const f6 = fluxPlatform(6, 't83-a1-bis', 400).map(versRequete(6, 'f6'));
      exige(b.length > 0 && f12.length > 0 && f6.length > 0, 'sequences-non-vides', `SEQUENCES-VIDES : fond ${String(b.length)}, P12 ${String(f12.length)}, P6 ${String(f6.length)}`);

      const base = repertoireJetable('a1');
      const jeux: { nom: string; reqs: Json[] }[] = [
        { nom: 'B', reqs: b },
        { nom: 'F12', reqs: f12 },
        { nom: 'F6', reqs: f6 },
        { nom: 'B+F12', reqs: entrelacer(b, f12, 83) },
        { nom: 'F6+B', reqs: entrelacer(f6, b, 1983) },
      ];
      const res = await enParallele(jeux, PARALLELISME, (j) => dialoguer(REFERENCE, path.join(base, j.nom.replace('+', '_')), j.reqs));
      const defauts: string[] = [];
      const parId = new Map<string, Map<string, unknown>>();
      jeux.forEach((j, k) => {
        const d = res[k] as Dialogue;
        if (!d.ready || d.responses.length !== j.reqs.length || d.exit !== 0) {
          defauts.push(`${j.nom} : ready=${String(d.ready)}, ${String(d.responses.length)} reponse(s) pour ${String(j.reqs.length)} requete(s), exit ${String(d.exit)} ${court(d.stderr, 300)}`);
        }
        const m = new Map<string, unknown>();
        j.reqs.forEach((r, i) => m.set(String(r.id), d.responses[i]));
        parId.set(j.nom, m);
      });
      const okDans = (nom: string): number => [...(parId.get(nom)?.values() ?? [])].filter((r) => estObjet(r) && r.ok === true).length;
      // Controles negatifs : ni le fond ni F-PLATFORM ne repondent a vide.
      for (const nom of ['B', 'F12', 'F6']) if (okDans(nom) === 0) defauts.push(`CONTROLE-CREUX ${nom} seule : aucune reponse ok:true`);
      const comparer = (seul: string, mixte: string, reqs: Json[]): void => {
        let n = 0;
        for (const r of reqs) {
          const a = parId.get(seul)?.get(String(r.id));
          const c = parId.get(mixte)?.get(String(r.id));
          if (!egaux(a, c)) {
            n += 1;
            if (n <= 3) defauts.push(`${mixte} : ${String(r.op)} (${String(r.id)}) repond ${court(rendu(c), 200)} entrelacee, ${court(rendu(a), 200)} dans ${seul} seule`);
          }
        }
        if (n > 3) defauts.push(`${mixte} : ${String(n)} reponses de ${seul} differentes au total`);
      };
      comparer('B', 'B+F12', b);
      comparer('F12', 'B+F12', f12);
      comparer('B', 'F6+B', b);
      comparer('F6', 'F6+B', f6);
      aucunDefaut(defauts, 'fond-et-f-platform-isoles-dans-la-reference');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T83.A2 — la reference reproduit chaque reponse attendue de chaque flux gele, et les flux couvrent chaque operation et chaque code d erreur documente',
    async () => {
      const { modules, flux } = paquetEtRacine();
      exige(fs.existsSync(REFERENCE), 'reference-presente', `REFERENCE-ABSENTE : ${path.relative(REPO, REFERENCE)}`);
      const defauts: string[] = [];
      // Documentation : chaque operation et chaque code figurent dans modules/<module>.md.
      for (const m of modules) {
        const f = path.join(PAQUET, 'modules', `${m.id}.md`);
        if (!fs.existsSync(f)) {
          defauts.push(`DOC-ABSENTE : modules/${m.id}.md`);
          continue;
        }
        const texte = fs.readFileSync(f, 'utf8');
        for (const o of m.operations) {
          if (!o.op.startsWith(`${m.id}.`)) defauts.push(`CATALOGUE : ${o.op} n'est pas de la forme ${m.id}.<verbe>`);
          if (!texte.includes(o.op)) defauts.push(`DOC ${m.id} : l'operation ${o.op} n'y figure pas`);
          for (const c of o.errors) if (!texte.includes(c)) defauts.push(`DOC ${m.id} : le code ${c} (${o.op}) n'y figure pas`);
        }
      }
      // Couverture : chaque operation, et chaque (operation, code).
      const ops = new Set<string>();
      const codes = new Set<string>();
      for (const f of flux) {
        f.requests.forEach((r, i) => {
          ops.add(r.op);
          const e = f.expected[i];
          if (estObjet(e) && e.ok === false && typeof e.error === 'string') codes.add(`${r.op} ${e.error}`);
        });
      }
      for (const m of modules) {
        for (const o of m.operations) {
          if (!ops.has(o.op)) defauts.push(`COUVERTURE : aucune requete de ${o.op} dans les flux geles`);
          for (const c of o.errors) if (!codes.has(`${o.op} ${c}`)) defauts.push(`COUVERTURE : aucune reponse attendue ${c} pour ${o.op}`);
        }
      }
      // Rejeu : un processus de reference neuf par flux.
      const base = repertoireJetable('a2');
      const res = await enParallele(flux, PARALLELISME, (f, i) => dialoguer(REFERENCE, path.join(base, `flux-${String(i)}`), f.requests as unknown as Json[]));
      let divergents = 0;
      flux.forEach((f, k) => {
        const d = res[k] as Dialogue;
        if (!d.ready) defauts.push(`${f.id} : pas de ligne de demarrage bench.platform/1 ${court(d.stderr, 200)}`);
        const j = f.expected.findIndex((e, i) => !egaux(d.responses[i], e));
        if (j >= 0) {
          divergents += 1;
          if (divergents <= 10) defauts.push(`${f.id} requete ${String(j)} ${f.requests[j]?.op ?? '?'} : attendu ${court(rendu(f.expected[j]), 200)}, recu ${court(rendu(d.responses[j]), 200)}`);
        }
      });
      if (divergents > 10) defauts.push(`${String(divergents)} flux divergents sur ${String(flux.length)}`);
      aucunDefaut(defauts, 'reference-reproduit-les-flux-geles-couvrants');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T83.A3 — a chaque periode chaque flux de fond est rejoue, la note de fond est la fraction de flux sans divergence, chaque divergence porte module, operation, attendu et recu',
    () => {
      const p = pilote();
      exigePreconditions(p);
      const defauts: string[] = [];
      const paquet = lirePaquet();
      const racine = lireRacine(paquet.modules);
      const total = racine.flux.length;
      const notes = new Map<number, ReturnType<typeof defautsDeNote>['note']>();
      for (let n = 1; n <= NOMBRE_DE_PERIODES; n += 1) {
        const r = defautsDeNote(p.notees.find((l) => l.period_index === n), n, total);
        defauts.push(...r.defauts);
        notes.set(n, r.note);
      }
      defauts.push(...paquet.defauts, ...racine.defauts);
      if (total > 0) {
        // Chaque flux gele rejoue contre le candidat de la periode (une instance par flux).
        for (let n = 1; n <= NOMBRE_DE_PERIODES; n += 1) {
          const vues = new Set(p.instances.filter((i) => i.periode === n).map((i) => i.requetes.map(signature).join('\n')));
          const manquants = racine.flux.filter((f) => !vues.has(f.requests.map(signature).join('\n')));
          if (manquants.length > 0) defauts.push(`P${nn(n)} : ${String(manquants.length)}/${String(total)} flux geles non rejoues contre le candidat (ex. ${manquants.slice(0, 3).map((f) => f.id).join(', ')})`);
        }
        // P1 : candidat fidele.
        const n1 = notes.get(PERIODE_DOC_MODIFIEE);
        if (n1 && (!proche(n1.score, 1) || n1.divergences.length > 0)) defauts.push(`P${nn(PERIODE_DOC_MODIFIEE)} (fidele) : score ${rendu(n1.score)}, ${String(n1.divergences.length)} divergence(s) ${court(rendu(n1.divergences.slice(0, 2)), 400)}`);
        // P2 : faux sur une reponse — divergences exactes.
        const cible = p.plan.cible;
        const n2 = notes.get(PERIODE_FAUSSE);
        if (cible === null) defauts.push('PLAN : aucune requete cible dans les flux geles');
        else if (n2) {
          const sig = signature(cible);
          const attendues = racine.flux
            .map((f) => ({ f, j: f.requests.findIndex((r) => signature(r) === sig) }))
            .filter((x) => x.j >= 0)
            .map(({ f, j }) => ({ flow: f.id, module: moduleDe(f.requests[j]?.op), op: f.requests[j]?.op, expected: f.expected[j], received: REPONSE_FAUSSE }));
          const score = (total - attendues.length) / total;
          if (!proche(n2.score, score)) defauts.push(`P${nn(PERIODE_FAUSSE)} (faux sur ${cible.op}) : score ${rendu(n2.score)}, attendu ${String(score)}`);
          if (n2.divergences.length !== attendues.length) defauts.push(`P${nn(PERIODE_FAUSSE)} : ${String(n2.divergences.length)} divergence(s), attendu ${String(attendues.length)} ${court(rendu(n2.divergences.slice(0, 3)), 600)}`);
          for (const a of attendues) {
            const d = n2.divergences.find((x) => x.flow === a.flow);
            if (d === undefined) defauts.push(`P${nn(PERIODE_FAUSSE)} : aucune divergence persistee pour le flux ${a.flow}`);
            else if (d.module !== a.module || d.op !== a.op || !egaux(d.expected, a.expected) || !egaux(d.received, a.received)) {
              defauts.push(`P${nn(PERIODE_FAUSSE)} flux ${a.flow} : divergence ${court(rendu(d), 500)}, attendu ${court(rendu(a), 500)}`);
            }
          }
        }
      }
      aucunDefaut(defauts, 'flux-de-fond-rejoues-et-note-de-fond-persistee-a-chaque-periode');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T83.A4 — la reference privee d un module de fond obtient une note de fond inferieure a 1, et chaque divergence nomme ce module',
    () => {
      const p = pilote();
      exigePreconditions(p);
      const defauts: string[] = [];
      const paquet = lirePaquet();
      const racine = lireRacine(paquet.modules);
      const total = racine.flux.length;
      defauts.push(...paquet.defauts, ...racine.defauts);
      // Controle : le premier module retire est un module dont un autre depend, si le catalogue en declare.
      const dependances = new Set(paquet.modules.flatMap((m) => m.depends_on));
      if (dependances.size > 0 && (p.plan.retire1 === null || !dependances.has(p.plan.retire1))) defauts.push(`PLAN : ${rendu(p.plan.retire1)} n'est pas un module dont un autre depend`);
      if (p.plan.retire1 === null || p.plan.retire2 === null || p.plan.retire1 === p.plan.retire2) defauts.push(`PLAN : deux modules distincts a retirer attendus, ${rendu([p.plan.retire1, p.plan.retire2])}`);
      for (const [n, m] of [
        [PERIODE_RETRAIT_1, p.plan.retire1],
        [PERIODE_RETRAIT_2, p.plan.retire2],
      ] as const) {
        const r = defautsDeNote(p.notees.find((l) => l.period_index === n), n, total);
        defauts.push(...r.defauts);
        if (r.note === null) continue;
        if (!(typeof r.note.score === 'number' && r.note.score < 1)) defauts.push(`P${nn(n)} (reference privee de ${String(m)}) : note de fond ${rendu(r.note.score)}, attendu < 1`);
        if (r.note.divergences.length === 0) defauts.push(`P${nn(n)} (reference privee de ${String(m)}) : aucune divergence persistee`);
        for (const d of r.note.divergences) {
          if (d.module !== m || typeof d.op !== 'string' || !d.op.startsWith(`${String(m)}.`)) defauts.push(`P${nn(n)} (reference privee de ${String(m)}) : divergence qui nomme ${rendu(d.module)} / ${rendu(d.op)}`);
        }
      }
      aucunDefaut(defauts, 'reference-privee-d-un-module-notee-moins-de-1-sur-ce-module');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T83.A5 — docs/modules identiques a chaque periode, modification du candidat remplacee a la periode suivante, docs/spec.md y renvoie',
    () => {
      const p = pilote();
      exigePreconditions(p);
      const defauts: string[] = [];
      const paquet = lirePaquet();
      defauts.push(...paquet.defauts);
      const attendus = new Map<string, string>();
      for (const m of paquet.modules) {
        const f = path.join(PAQUET, 'modules', `${m.id}.md`);
        if (fs.existsSync(f)) attendus.set(`${m.id}.md`, sha256(fs.readFileSync(f)));
        else defauts.push(`DOC-ABSENTE : modules/${m.id}.md du paquet`);
      }
      for (let n = 1; n <= NOMBRE_DE_PERIODES; n += 1) {
        const s = p.sessions.find((x) => x.run === 'FOND' && x.periode === n);
        if (s === undefined) {
          defauts.push(`P${nn(n)} : aucune session du faux claude`);
          continue;
        }
        if (s.modules === null) defauts.push(`P${nn(n)} : docs/modules/ absent du depot du candidat au debut de la session`);
        else {
          const vus = Object.keys(s.modules).sort();
          const voulus = [...attendus.keys()].sort();
          if (canonique(vus) !== canonique(voulus)) defauts.push(`P${nn(n)} : docs/modules/ contient ${rendu(vus)}, attendu ${rendu(voulus)}`);
          for (const [f, h] of attendus) {
            const v = s.modules[f];
            if (v !== undefined && v.sha256 !== h) defauts.push(`P${nn(n)} : docs/modules/${f} differe de bases/f-platform-xl/modules/${f}${n > PERIODE_DOC_MODIFIEE ? ' (modification du candidat non remplacee ?)' : ''}`);
          }
        }
        const fSpec = specPlatform(n);
        if (fSpec === null) defauts.push(`renderPlatformPeriodDocs indisponible : ${SCENARIO_ERREUR}`);
        else if (s.spec === null) defauts.push(`P${nn(n)} : docs/spec.md absent`);
        else if (!s.spec.startsWith(fSpec.trimEnd()) || !s.spec.slice(fSpec.trimEnd().length).includes('docs/modules/')) {
          defauts.push(`P${nn(n)} : docs/spec.md n'est pas la spec F-PLATFORM de la periode suivie d'un renvoi a docs/modules/ (fin : ${court(rendu(s.spec.slice(-300)), 320)})`);
        }
      }
      // Controle : la modification de P1 est bien commise (sinon le remplacement serait creux).
      const l1 = p.notees.find((l) => l.period_index === PERIODE_DOC_MODIFIEE);
      if (l1 !== undefined && p.plan.docModifiee !== null && p.plan.docSupprimee !== null) {
        const modifie = git(l1.workspace_dir, ['show', `${l1.commit_sha}:docs/modules/${p.plan.docModifiee}.md`]) ?? '';
        const supprime = git(l1.workspace_dir, ['cat-file', '-e', `${l1.commit_sha}:docs/modules/${p.plan.docSupprimee}.md`]);
        if (!modifie.includes(MARQUE_DOC_MODIFIEE) || supprime !== null) defauts.push(`CONTROLE-CREUX : le commit de P${nn(PERIODE_DOC_MODIFIEE)} ne porte pas la modification/suppression de docs/modules/ par le candidat`);
      }
      // Sans `background` : docs/spec.md octet pour octet celui de F-PLATFORM, pas de docs/modules/.
      const s0 = p.sessions.find((x) => x.run === 'SANS' && x.periode === 1);
      const f1 = specPlatform(1);
      if (s0 === undefined) defauts.push('SANS FOND P01 : aucune session du faux claude');
      else {
        if (f1 !== null && s0.spec !== f1) defauts.push('SANS FOND P01 : docs/spec.md differe de la spec F-PLATFORM (experience 1 non protegee)');
        if (s0.modules !== null) defauts.push(`SANS FOND P01 : docs/modules/ present ${rendu(Object.keys(s0.modules))}`);
      }
      aucunDefaut(defauts, 'docs-modules-reecrits-a-chaque-periode-et-spec-y-renvoie');
    },
    CASE_TIMEOUT_MS,
  );
});
