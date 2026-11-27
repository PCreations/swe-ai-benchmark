/**
 * acceptance/T89.spec.ts — suite d'acceptation de la tache T89.
 *
 * Cas requis (verification/cases.extensions.lock.json, gele) :
 *   T89.A1 behaviour — lance par `bench pilot-conduct --provider claude-cli
 *                      --live` avec le faux executable `claude` et `qa_gate`, un
 *                      faux candidat qui ecrit des fichiers et des dossiers dans
 *                      `$TMPDIR` a chaque session, livraison et correction, ne
 *                      laisse aucun de ces fichiers dans le `/tmp` de l'hote ni
 *                      dans aucun commit du depot du candidat, et le dossier de
 *                      chaque session est vide ou absent apres la session
 *   T89.A2 behaviour — chaque session recoit un `TMPDIR` distinct, situe sous
 *                      l'espace de travail de sa trajectoire, et, hors `TMPDIR`,
 *                      `TMP` et `TEMP`, son environnement et son prompt sont
 *                      identiques octet pour octet a ceux qu'elle recoit sans T89
 *   T89.A3 behaviour — une session qui echoue ou dont le processus est tue
 *                      laisse elle aussi son dossier vide avant la session
 *                      suivante
 *
 * ─────────────────────────────────────────────────────────────────────── I
 * D'OU CETTE SUITE TIENT CE QU'ELLE OBSERVE
 *
 * T89 est une tache d'extension ; son `spec_source` epingle ADR-026 L94-100
 * (docs/specs/T89.md). Le contrat derive :
 *   - d'ADR-026 decision 6 : « Le banc donnera a chaque session un `TMPDIR`
 *     propre dans son espace de travail, vide apres la session. Le candidat ne
 *     voit aucune difference, sinon que ses dossiers temporaires sont ailleurs. »
 *   - d'ADR-026 L96 : `TMPDIR` (et `TMP`, `TEMP`) de chaque session `claude -p`
 *     du candidat, livraison ET corrections, pointe sur un dossier propre a la
 *     session, sous l'espace de travail de la trajectoire et hors de l'arbre
 *     suivi par git ; dossier vide a la fin de la session, qu'elle reussisse ou
 *     non ; environnement et prompt inchanges par ailleurs ;
 *   - d'ADR-026 L100 : PostgreSQL, le stockage objet et le faux executable
 *     `claude` sont requis ; aucun appel reel ;
 *   - des suites PROUVEES dont elle reprend le socle sans le reinventer :
 *     acceptance/T86.spec.ts (porte de QA, faux `claude` et sa garde de PATH,
 *     module de derivation, tour reconnu par une marque suivie du depot, arret
 *     reel par SIGKILL du groupe de processus puis reprise),
 *     acceptance/T78.spec.ts (environnement de la session construit sur la liste
 *     blanche `CANDIDATE_SESSION_ENV_ALLOWLIST` de `@bench/agents`,
 *     `CLAUDE_CONFIG_DIR` propre a la trajectoire), acceptance/T79.spec.ts
 *     (reprise apres un processus tue).
 * Aveuglement PROCEDURAL (ADR-001) : aucune implementation de T89 n'existait a
 * l'ecriture. L'auteur a lu, en lecture seule, le code EXISTANT (pilot-conduct,
 * f-platform-qa-gate, run-period-claude-cli, `buildCandidateSessionEnv` de
 * @bench/agents) pour savoir ou l'environnement du candidat est construit et ou
 * vit son espace de travail ; aucune valeur attendue n'en est tiree, hors la
 * reference « sans T89 » des prompts (II.4), enregistree depuis ce code AVANT
 * T89.
 *
 * ─────────────────────────────────────────────────────────────────────── II
 * CONTRAT FIXE ICI (ADR-026 ne fixe pas de noms)
 *
 * 1. LES TROIS VARIABLES. Chaque session `claude -p` du candidat (livraison et
 *    correction de la porte de QA) recoit `TMPDIR`, `TMP` et `TEMP`, TOUTES
 *    TROIS designant le MEME dossier D (memes chemins reels), et `os.tmpdir()`
 *    du candidat y mene. D existe au demarrage de la session et y est VIDE.
 *    Le nom de D est libre.
 * 2. L'EMPLACEMENT. D est STRICTEMENT sous l'espace de travail de la trajectoire
 *    (le cwd de la session, le depot git du candidat), et hors de l'arbre suivi
 *    par git : ce que le candidat y ecrit n'apparait jamais dans
 *    `git status --porcelain --untracked-files=all` de l'espace (dans `.git/`,
 *    ou ignore par une regle hors de tout fichier suivi, comme le rapport de QA
 *    de T86 dans `.git/info/exclude` : le candidat ne voit aucune difference).
 *    D est DISTINCT pour chaque session, toutes executions confondues, y compris
 *    une session rejouee apres un echec ou un arret.
 * 3. LE NETTOYAGE. Apres la session, D est vide ou absent, que la session ait
 *    abouti, soit sortie en erreur ou ait ete tuee (avec le processus de
 *    `bench pilot-conduct`) ; dans ces deux derniers cas au plus tard avant la
 *    session suivante (celle de la reprise).
 * 4. INCHANGE PAR AILLEURS (A2, « sans T89 ») :
 *    - ENVIRONNEMENT : hors TMPDIR, TMP et TEMP, les noms ET les valeurs de
 *      l'environnement recu sont ceux que la liste blanche de T78
 *      (`CANDIDATE_SESSION_ENV_ALLOWLIST`, exportee par @bench/agents) admet dans
 *      l'environnement de `bench pilot-conduct`, plus `CLAUDE_CONFIG_DIR`, le
 *      meme pour toutes les sessions d'une trajectoire et hors de son espace.
 *      La suite pose TMPDIR, TMP et TEMP dans l'environnement de `bench
 *      pilot-conduct` (un /tmp d'hote qu'elle controle) : sans T89, TMPDIR y
 *      passerait tel quel (T78 l'admet).
 *    - PROMPT : octet pour octet le prompt enregistre SANS T89 dans
 *      acceptance/fixtures/claude-cli/t89-prompts-sans-t89.json (par bras,
 *      periode et genre : livraison au tour 0, correction ensuite), qui ne
 *      nomme ni TMPDIR ni D.
 * 5. LE FAUX CANDIDAT (acceptance/fixtures/claude-cli/t89-tmpdir-derive.mjs,
 *    mecanisme BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE de T55) : a chaque
 *    session, AVANT tout autre effet, ecrit dans `os.tmpdir()` un fichier, un
 *    dossier avec un sous-dossier, un dossier mkdtemp, et un fichier dans $TMP
 *    et dans $TEMP, tous nommes `t89-<etiquette d'execution>-<id8>-…` et portant
 *    `T89-CONTENU` ; photographie au demarrage l'etat des dossiers des sessions
 *    deja journalisees ; committe lui-meme son travail (`git add -A`) quand il
 *    aboutit. Il casse P1.R8 a la livraison de P2 et la repare au tour 1 : la
 *    porte de QA lance une session de correction par trajectoire. Il peut,
 *    une fois chacune (marqueurs 'wx'), sortir en erreur a la livraison de P2,
 *    sortir en erreur au tour 1 de P2, ou bloquer au tour 1 de P2 pour etre tue.
 * 6. LES EXECUTIONS (chacune dans SA base PostgreSQL, SON seau ; F-PLATFORM, un
 *    clone, une repetition, `qa_gate: true`, `periods_per_trajectory` 2) :
 *      G  : deux bras A et B (deux trajectoires), sans incident ;
 *      X1 : bras A seul ; la livraison de P2 sort en erreur (pilot-conduct
 *           s'arrete en erreur) ;
 *      X2 : relance de X1 ; P2 est relivree, la porte est rouge, la session de
 *           correction (tour 1) sort en erreur ;
 *      X3 : relance ; la session du tour 1 BLOQUE, la suite tue le groupe de
 *           processus de `bench pilot-conduct` et le faux `claude` (SIGKILL) ;
 *      X4 : relance, sans incident, jusqu'au vert.
 *    Toutes partagent un /tmp d'hote H controle par la suite (TMPDIR, TMP et
 *    TEMP de `bench pilot-conduct`).
 *
 * 7. EVOLUTION TRACEE SC-013 (docs/spec-conflicts/SC-013-tmp-litteral.md) : le
 *    /tmp LITTERAL. Au passage de variance F-PLATFORM-NET, les candidats
 *    ecrivaient aussi en chemin litteral (`> /tmp/all.log`, `/tmp/apply_p19.py`),
 *    sans passer par TMPDIR : ces fichiers restaient dans le /tmp de l'hote,
 *    lisibles et ecrasables par les trajectoires suivantes. Desormais, dans
 *    chaque session `claude -p` du candidat :
 *    - ce qu'elle ecrit sous `/tmp` n'apparait JAMAIS dans le /tmp de l'hote ;
 *      l'ecriture reussit et se relit dans la session ;
 *    - elle ne voit pas les entrees du /tmp de l'hote : une sentinelle que la
 *      suite pose dans `/tmp` (`t89h-<tag>-sentinelle`, nommee par aucune
 *      variable de la session) y est invisible ;
 *    - ces ecritures sont, comme celles de TMPDIR, dans un dossier propre a la
 *      session, sous l'espace de travail et hors de l'arbre suivi, vide ou
 *      absent apres la session : au terme, aucun de leurs noms n'existe sous
 *      la racine des espaces de travail ni dans aucun commit.
 *    Le faux candidat (II.5) ecrit `/tmp/<etiquette>-litteral.txt` et
 *    `/tmp/<etiquette>-litdossier/sous/x.txt`, les relit, et note s'il voit la
 *    sentinelle (champ `litteraux` du journal). II.4 (environnement inchange)
 *    vaut aussi : la mise en place ne doit ajouter ni retirer aucune variable.
 *
 * ────────────────────────────────────────────────────────────────────── III
 * CE QUE CHAQUE CAS ASSERTE
 *
 *   A1 — G : sortie 0 ; par bras, sessions P1#0, P2#0, P2#1 abouties (livraison
 *        et correction). Aucune entree `t89-<etiquette de G>` dans H, dans
 *        os.tmpdir() de la suite ni dans /tmp ; aucun chemin ecrit par une
 *        session n'existe encore au terme ; aucun commit (`rev-list --all`) d'un
 *        espace ne contient un chemin portant l'etiquette ni un fichier portant
 *        `T89-CONTENU` ; le dossier ecrit par chaque session est vide ou absent
 *        au demarrage de la session suivante et au terme. II.7 : chaque
 *        session a relu ses ecritures litterales, n'a pas vu la sentinelle de
 *        l'hote, et aucun nom litteral ne subsiste au terme (hote, racine des
 *        espaces).
 *   A2 — toutes les sessions (G et X) : II.1, II.2 et II.4.
 *   A3 — X : les trois incidents ont eu lieu (deux echecs, un arret) ; pour
 *        chaque session en echec ou tuee, la session suivante existe et voit son
 *        dossier vide ou absent ; ce dossier l'est encore au terme ; aucun de ses
 *        chemins ecrits n'existe ; X4 sort 0. II.7 pour ces sessions : rien de
 *        litteral dans le /tmp de l'hote ni, au terme, sous la racine des
 *        espaces ; la sentinelle invisible.
 *
 * ─────────────────────────────────────────────────────────────────────── IV
 * CONTROLES NEGATIFS ET PRECONDITIONS
 *
 *   - Chaque session a ecrit ses cinq chemins temporaires (sinon « rien ne
 *     reste » serait creux), et chaque session qui aboutit a committe elle-meme
 *     avec `git add -A` (sinon « aucun commit » serait creux).
 *   - II.7 : chaque session a ecrit ses deux chemins litteraux (sinon « rien
 *     dans l'hote » serait creux).
 *   - G : la session de correction existe dans chaque trajectoire (la porte a
 *     bien ete rouge a la livraison de P2).
 *   - X : la session en echec ou tuee a bien ecrit ses temporaires avant de
 *     finir.
 *
 * ─────────────────────────────────────────────────────────────────────── V
 * CE QUE CETTE SUITE NE PROUVE PAS
 *
 *  • Les processus que le controle de QA ou la notation lancent (le
 *    `candidate.mjs` execute par le banc) : T89 ne vise que les sessions
 *    `claude -p`.
 *  • Le nettoyage d'un dossier dont le candidat aurait retire les droits.
 *  • Elle n'invoque JAMAIS la vraie CLI `claude` : garde
 *    `verifierFauxEnTetePath`, reprise de T47/.../T86.
 */

import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { execFileSync, spawn } from 'node:child_process';
import { fileURLToPath, pathToFileURL } from 'node:url';

const PROC_TIMEOUT_MS = 3_600_000;
const CASE_TIMEOUT_MS = 7_200_000;
const BUILD_TIMEOUT_MS = 600_000;

const DERNIERE_PERIODE = 2;
const PERIODE_CASSEE = 2;
const CLAUSE_CASSEE = 'P1.R8';
const VARIABLES_TEMPORAIRES = ['TMPDIR', 'TMP', 'TEMP'];
const ECRITS_PAR_SESSION = 5;
const BRAS = ['A', 'B'] as const;
type Bras = (typeof BRAS)[number];
const CONFIGURATION_DU_BRAS: Record<Bras, string> = { A: 'cfg-t89-bras-a', B: 'cfg-t89-bras-b' };

type Json = Record<string, unknown>;
const nn = (n: number): string => String(n).padStart(2, '0');
const estObjet = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v);
const sha = (s: string): string => createHash('sha256').update(s, 'utf8').digest('hex');

/* ────────────────────────────────────────────────────────────────── socle
 * commun — REPRIS de acceptance/T86.spec.ts. */

function findRepoRoot(): string {
  let dir: string;
  try {
    dir = path.dirname(fileURLToPath(import.meta.url));
  } catch {
    dir = process.cwd();
  }
  for (let i = 0; i < 12; i += 1) {
    if (fs.existsSync(path.join(dir, '.git')) || fs.existsSync(path.join(dir, 'pnpm-workspace.yaml'))) return dir;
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

/* ════════════════════════════════════ PostgreSQL REEL (ADR-026 L100) */

const RUN = `t89_${process.pid.toString(36)}_${Date.now().toString(36)}`;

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
  for (const cand of ['postgres', PG_USER, 'template1']) if (psql(cand, 'SELECT 1').ok) return cand;
  return 'postgres';
})();

const BASES_CREEES: string[] = [];
const REPERTOIRES_CREES: string[] = [];
/** II.7 : sentinelles posees dans le /tmp de l'hote, retirees en fin de suite. */
const SENTINELLES_CREEES: string[] = [];
const RACINE_LITTERALE = '/tmp';

function creerBase(suffixe: string): string {
  const nom = `bench_${RUN}_${suffixe}`.toLowerCase().slice(0, 60);
  psql(ADMIN_DB, `DROP DATABASE IF EXISTS "${nom}" WITH (FORCE)`);
  const r = psql(ADMIN_DB, `CREATE DATABASE "${nom}"`);
  exige(r.ok, 'base-postgresql-creee', `POSTGRESQL-INDISPONIBLE ${nom} : ${court(r.out, 400)}`);
  BASES_CREEES.push(nom);
  return nom;
}

/** Hors du depot du banc (T78.A3) : sous le repertoire temporaire de la suite. */
function repertoireJetable(prefixe: string): string {
  const d = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `t89s-${prefixe}-`)));
  REPERTOIRES_CREES.push(d);
  return d;
}

afterAll(() => {
  for (const f of SENTINELLES_CREEES) {
    try {
      fs.rmSync(f, { force: true });
    } catch {
      /* best effort */
    }
  }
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
      /* manifeste illisible */
    }
  }
  for (const rel of ['dist/index.js', 'dist/cli.js', 'bin/bench.js', 'index.js', 'src/index.ts']) ajouter(`apps/cli:${rel}`, path.join(dir, rel));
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

/** Entree JavaScript de la CLI (construite au besoin). */
function entreeCliJs(): string | null {
  const trouve = (): string | null => entreesCli().find((c) => (c.argv[0] ?? '').endsWith('.js'))?.argv[0] ?? null;
  const e = trouve();
  if (e !== null) return e;
  construireUneFois([]);
  return trouve();
}

interface Execution {
  etiquette: string;
  exit: number | null;
  signal: string | null;
  stdout: string;
  stderr: string;
  /** La suite a tue le processus apres la marque d'arret. */
  tue: boolean;
  marque: Json | null;
}

/**
 * Lance `bench pilot-conduct` dans son propre groupe de processus. Avec un
 * marqueur : des qu'il apparait (la session bloquee le signale), tue le groupe
 * et le faux `claude` bloque (SIGKILL), comme T86 K1.
 */
function lancerPilotConduct(etiquette: string, drapeaux: string[], env: NodeJS.ProcessEnv, marqueur: string | null): Promise<Execution> {
  const entree = entreeCliJs();
  if (entree === null) {
    return Promise.resolve({ etiquette, exit: null, signal: null, stdout: '', stderr: 'aucune entree JavaScript de apps/cli', tue: false, marque: null });
  }
  return new Promise((resolve) => {
    let stdout = '';
    let stderr = '';
    let tue = false;
    let marque: Json | null = null;
    const debut = Date.now();
    const enfant = spawn('node', [entree, 'pilot-conduct', ...drapeaux], { cwd: REPO, env, detached: true, stdio: ['ignore', 'pipe', 'pipe'] });
    enfant.stdout?.on('data', (d: Buffer) => {
      stdout += d.toString('utf8');
    });
    enfant.stderr?.on('data', (d: Buffer) => {
      stderr += d.toString('utf8');
    });
    const tuerGroupe = (): void => {
      try {
        if (enfant.pid !== undefined) process.kill(-enfant.pid, 'SIGKILL');
      } catch {
        /* deja termine */
      }
    };
    const minuterie = setInterval(() => {
      if (tue) return;
      if (marqueur !== null && fs.existsSync(marqueur)) {
        try {
          const m = JSON.parse(fs.readFileSync(marqueur, 'utf8')) as unknown;
          marque = estObjet(m) ? m : null;
        } catch {
          return;
        }
        tue = true;
        tuerGroupe();
        const pid = marque?.pid;
        if (typeof pid === 'number') {
          try {
            process.kill(pid, 'SIGKILL');
          } catch {
            /* deja termine */
          }
        }
      } else if (Date.now() - debut > PROC_TIMEOUT_MS) {
        tuerGroupe();
      }
    }, 200);
    enfant.on('error', (e) => {
      clearInterval(minuterie);
      resolve({ etiquette, exit: null, signal: null, stdout, stderr: `${stderr}${String(e)}`, tue, marque });
    });
    enfant.on('exit', (code, signal) => {
      clearInterval(minuterie);
      resolve({ etiquette, exit: code, signal, stdout, stderr, tue, marque });
    });
  });
}

const resume = (x: Execution): string =>
  `${x.etiquette} [exit ${String(x.exit)}, signal ${String(x.signal)}${x.tue ? ', tue' : ''}] ${court(`${x.stdout}${x.stderr}`, 600).replace(/\s+/g, ' ')}`;

/* ════════════════════════ faux executable claude (reprise T47/.../T86) */

const CLAUDE_FIXTURE_BIN_DIR = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 'bin');
const CLAUDE_FIXTURE_BIN = path.join(CLAUDE_FIXTURE_BIN_DIR, 'claude');
const MODULE_DE_DERIVATION = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 't89-tmpdir-derive.mjs');
const PROMPTS_SANS_T89 = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 't89-prompts-sans-t89.json');
const CANDIDAT_REFERENCE = path.join(REPO, 'acceptance', 'fixtures', 'candidates', 'f-platform-reference-candidate.mjs');
const MANIFESTE_T76 = path.join(REPO, 'acceptance', 'fixtures', 'pilot-longitudinal', 'manifest-t76-claude-cli-f-platform-two-arms.json');

/** Garde explicite — JAMAIS la vraie CLI. */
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
  delete env.ANTHROPIC_API_KEY;
  delete env.ANTHROPIC_AUTH_TOKEN;
  delete env.CLAUDECODE;
  delete env.GH_TOKEN;
  delete env.GITHUB_TOKEN;
  for (const k of Object.keys(env)) if (k.startsWith('CLAUDE_CODE_')) delete env[k];
  for (const k of Object.keys(env)) if (k.startsWith('BENCH_FAKE_CLAUDE_') && !(k in extra)) delete env[k];
  delete env.BENCH_DROP_CLAUSE;
  delete env.BENCH_TRAFFIC_LOG;
  delete env.BENCH_FAULT_LOCK;
  delete env.BENCH_CALIBRATION_DIR;
  verifierFauxEnTetePath(env);
  return env;
}

/* ══════════════════════════════════ liste blanche de T78 (@bench/agents) */

function specifiersAgents(): string[] {
  const dir = path.join(REPO, 'packages', 'agents');
  const out: string[] = [];
  try {
    const j = JSON.parse(fs.readFileSync(path.join(dir, 'package.json'), 'utf8')) as { name?: unknown };
    if (typeof j.name === 'string' && j.name.length > 0) out.push(j.name);
  } catch {
    /* manifeste illisible */
  }
  const src = path.join(dir, 'src', 'index.ts');
  if (fs.existsSync(src)) out.push(pathToFileURL(src).href);
  return out;
}

async function chargerListeBlanche(): Promise<{ ok: true; elements: string[] } | { ok: false; raison: string }> {
  const essais: string[] = [];
  for (const s of specifiersAgents()) {
    let mod: Json;
    try {
      mod = (await import(s)) as Json;
    } catch (e) {
      essais.push(`import(${s}) -> ${String((e as Error).message).split('\n')[0]}`);
      continue;
    }
    const def = estObjet(mod.default) ? mod.default : {};
    const v = 'CANDIDATE_SESSION_ENV_ALLOWLIST' in mod ? mod.CANDIDATE_SESSION_ENV_ALLOWLIST : def.CANDIDATE_SESSION_ENV_ALLOWLIST;
    if (!Array.isArray(v) || v.length === 0 || !v.every((x) => typeof x === 'string')) {
      return { ok: false, raison: `LISTE-BLANCHE-ABSENTE-OU-MAL-FORMEE : ${court(rendu(v), 300)}` };
    }
    return { ok: true, elements: v as string[] };
  }
  return { ok: false, raison: `PAQUET-NON-CHARGEABLE @bench/agents : ${essais.join(' | ')}` };
}

/** T78 II.1 : nom exact, ou prefixe termine par une seule `*`. */
const admis = (nom: string, liste: string[]): boolean => liste.some((e) => (e.endsWith('*') ? nom.startsWith(e.slice(0, -1)) : nom === e));
/** T78.A1 / T47.A1 : noms qu'aucune session ne recoit jamais. */
const interdit = (nom: string): boolean =>
  nom === 'CLAUDECODE' || nom.startsWith('CLAUDE_CODE_') || nom === 'GH_TOKEN' || nom === 'GITHUB_TOKEN' || nom.startsWith('ANTHROPIC_');

/* ═════════════════════════════════════════════ git dans un espace candidat */

function git(cwd: string, args: string[]): string | null {
  const env = { ...process.env };
  for (const k of ['GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY', 'GIT_COMMON_DIR']) delete env[k];
  try {
    return execFileSync('git', args, { cwd, env, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], maxBuffer: 256 * 1024 * 1024 });
  } catch {
    return null;
  }
}

const reel = (p: string): string => {
  try {
    return fs.realpathSync(p);
  } catch {
    return path.resolve(p);
  }
};
/** `fils` est-il STRICTEMENT sous `parent` (chemins reels) ? */
function strictementSous(fils: string, parent: string): boolean {
  const r = path.relative(parent, fils);
  return r !== '' && !r.startsWith('..') && !path.isAbsolute(r);
}
function sousOuEgal(fils: string, parent: string): boolean {
  return fils === parent || strictementSous(fils, parent);
}

/** Etat d'un dossier au moment de l'appel. */
function etatDossier(d: string): { existe: boolean; nombre: number; entrees: string[] } {
  try {
    if (!fs.statSync(d).isDirectory()) return { existe: true, nombre: 1, entrees: ['<pas un dossier>'] };
    const noms = fs.readdirSync(d);
    return { existe: true, nombre: noms.length, entrees: noms.slice(0, 8) };
  } catch {
    return { existe: false, nombre: 0, entrees: [] };
  }
}

/* ══════════════════════════════════════════════════════ journaux du faux */

interface VuAvant {
  id: string;
  racine_ecrite: string;
  existe: boolean;
  nombre?: number;
  entrees: string[] | null;
}

interface SessionJournal {
  id: string;
  run: string;
  etiquette: string;
  at: number;
  fin: number | null;
  cwd: string;
  cwd_reel: string | null;
  bras: Bras;
  periode: number;
  tour: number;
  prompt: string;
  prompt_sha256: string;
  env_hash: Record<string, string>;
  env_clair: Record<string, string>;
  tmp_reels: Record<string, string | null>;
  os_tmpdir: string;
  tmpdir_au_debut: { existe: boolean; dossier: boolean; nombre?: number; entrees: string[] | null } | null;
  head: string | null;
  vu_avant: VuAvant[];
  racine_ecrite: string;
  ecrits: string[];
  /** II.7 (SC-013) : ecritures en chemin litteral `/tmp/...`. */
  litteraux?: { ecrits: string[]; relus: boolean; erreur: string | null; sentinelle_hote_visible: boolean };
  statut_apres_ecriture: { code: string; path: string }[] | null;
  issue: 'ok' | 'echec' | 'tuee';
  auto_commit: boolean | null;
}

function lireSessions(etat: string): SessionJournal[] {
  const dir = path.join(etat, 'sessions');
  if (!fs.existsSync(dir)) return [];
  const out: SessionJournal[] = [];
  for (const f of fs.readdirSync(dir)) {
    try {
      out.push(JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8')) as SessionJournal);
    } catch {
      /* journal partiel */
    }
  }
  return out.sort((a, b) => a.at - b.at);
}

const cle = (s: SessionJournal): string => `${s.run} bras ${s.bras} P${nn(s.periode)}#${String(s.tour)}${s.issue === 'ok' ? '' : ` (${s.issue})`}`;

/* ══════════════════════════════════════════════ le scenario (II.6), une fois */

interface Scenario {
  preconditions: string[];
  etat: string;
  hote: string;
  /** Racines temporaires de l'hote ou une fuite serait cherchee. */
  racinesHote: string[];
  consigne: string;
  sessions: SessionJournal[];
  executions: Record<string, Execution>;
  /** Etiquette de nom (prefixe `t89-<tag>-`) par execution. */
  tags: Record<string, string>;
  /** Environnement de `bench pilot-conduct` par execution (la source de II.4). */
  envs: Record<string, NodeJS.ProcessEnv>;
  /** Etat final, a la fin de toutes les executions, du dossier ecrit par chaque session. */
  etatFinal: Map<string, { existe: boolean; nombre: number; entrees: string[] }>;
  /** Chemins ecrits par une session qui existent encore au terme. */
  restants: Map<string, string[]>;
  /** II.7 : par session, les noms litteraux retrouves au terme sous la racine des espaces. */
  litterauxRestants: Map<string, string[]>;
  listeBlanche: { ok: true; elements: string[] } | { ok: false; raison: string };
}

let SCENARIO: Promise<Scenario> | null = null;
function scenario(): Promise<Scenario> {
  if (SCENARIO === null) SCENARIO = construireScenario();
  return SCENARIO;
}

async function construireScenario(): Promise<Scenario> {
  for (const f of [MANIFESTE_T76, MODULE_DE_DERIVATION, PROMPTS_SANS_T89, CANDIDAT_REFERENCE, CLAUDE_FIXTURE_BIN]) {
    exige(fs.existsSync(f), `fixture-presente-${path.basename(f)}`, `FIXTURE-ABSENTE : ${f}`);
  }
  const preconditions: string[] = [];
  const etat = repertoireJetable('etat');
  const hote = repertoireJetable('tmp-hote');
  const marqueurs = {
    echecLivraison: path.join(etat, 'marqueurs', 'echec-livraison-P2.json'),
    echecCorrection: path.join(etat, 'marqueurs', 'echec-correction-P2.json'),
    arret: path.join(etat, 'marqueurs', 'arret-tour-1-P2.json'),
  };
  const seau = (s: string): string => `bench-${RUN}-${s}`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60);

  /* ── les manifestes ── */
  const brut = JSON.parse(fs.readFileSync(MANIFESTE_T76, 'utf8')) as Json;
  const brasT76 = (brut.arms ?? []) as { arm: string; method_instruction: string | null }[];
  const consigne = brasT76.find((b) => b.arm === 'B')?.method_instruction ?? '';
  const manifeste = (bras: readonly Bras[]): Json => ({
    schema: 'bench.pilot.manifest/1',
    corpus: {
      groups: [
        {
          source_parent_project_id: 'PRJ-PILOT-T89-F-PLATFORM',
          source_scenario_id: 'F-PLATFORM',
          clone_instance_ids: ['PRJ-PILOT-T89-F-PLATFORM-clone-1'],
        },
      ],
    },
    model: brut.model,
    price: brut.price,
    exposure: brut.exposure,
    budget: brut.budget,
    configurations: bras.map((b) => CONFIGURATION_DU_BRAS[b]),
    arms: bras.map((b) => ({
      arm: b,
      configuration: CONFIGURATION_DU_BRAS[b],
      label: b === 'A' ? 'naturel' : 'discipline',
      method_instruction: b === 'A' ? null : consigne,
    })),
    repetitions: 1,
    periods_per_trajectory: DERNIERE_PERIODE,
    qa_gate: true,
  });
  const manifesteG = path.join(etat, 'manifest-t89-deux-bras.json');
  fs.writeFileSync(manifesteG, JSON.stringify(manifeste(BRAS), null, 2));
  const manifesteX = path.join(etat, 'manifest-t89-bras-a.json');
  fs.writeFileSync(manifesteX, JSON.stringify(manifeste(['A']), null, 2));

  const tags: Record<string, string> = {};
  const envs: Record<string, NodeJS.ProcessEnv> = {};
  type Incident = 'echec-livraison' | 'echec-correction' | 'arret' | null;
  /** Un incident par execution au plus : son marqueur n'est pose que dans l'environnement de CETTE execution. */
  const envDe = (etiquette: string, incident: Incident): NodeJS.ProcessEnv => {
    tags[etiquette] = `${RUN}${etiquette.toLowerCase()}`;
    // II.7 : la sentinelle de l'hote, dans le /tmp LITTERAL, nommee par aucune variable.
    const sentinelle = path.join(RACINE_LITTERALE, `t89h-${tags[etiquette]}-sentinelle`);
    fs.writeFileSync(sentinelle, 'T89-SENTINELLE-HOTE\n');
    SENTINELLES_CREEES.push(sentinelle);
    const env = envFauxClaude({
      // Le /tmp d'hote controle par la suite (II.6) : sans T89, TMPDIR y passerait tel quel.
      TMPDIR: hote,
      TMP: hote,
      TEMP: hote,
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE: MODULE_DE_DERIVATION,
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_LOG_DIR: path.join(etat, 'derive-log'),
      BENCH_FAKE_CLAUDE_T89_STATE_DIR: etat,
      BENCH_FAKE_CLAUDE_T89_RUN: etiquette,
      BENCH_FAKE_CLAUDE_T89_TAG: tags[etiquette],
      BENCH_FAKE_CLAUDE_T89_INSTRUCTION: consigne,
      BENCH_FAKE_CLAUDE_T89_CLAUSE: CLAUSE_CASSEE,
      ...(incident === 'echec-livraison' ? { BENCH_FAKE_CLAUDE_T89_FAIL_DELIVERY_MARKER: marqueurs.echecLivraison } : {}),
      ...(incident === 'echec-correction' ? { BENCH_FAKE_CLAUDE_T89_FAIL_CORRECTION_MARKER: marqueurs.echecCorrection } : {}),
      ...(incident === 'arret' ? { BENCH_FAKE_CLAUDE_T89_KILL_MARKER: marqueurs.arret } : {}),
    });
    envs[etiquette] = env;
    return env;
  };
  const drapeaux = (m: string, camp: string, db: string, s: string, racine: string): string[] => [
    m,
    '--campaign-id', camp,
    '--postgres-database', db,
    '--s3-bucket', seau(s),
    '--mode', 'recorded',
    '--provider', 'claude-cli',
    '--live',
    '--candidate-workspace-root', racine,
  ];

  const executions: Record<string, Execution> = {};
  const racinesEspaces: string[] = [];

  /* ── G : deux bras, sans incident ── */
  const dbG = creerBase('g');
  const campG = `t89-g-${RUN}-${randomUUID()}`;
  const racineG = repertoireJetable('ws-g');
  racinesEspaces.push(racineG);
  executions.G = await lancerPilotConduct('G', drapeaux(manifesteG, campG, dbG, 'G', racineG), envDe('G', null), null);

  /* ── X1..X4 : un bras, echec de livraison, echec de correction, arret, reprise ── */
  const dbX = creerBase('x');
  const campX = `t89-x-${RUN}-${randomUUID()}`;
  const racineX = repertoireJetable('ws-x');
  racinesEspaces.push(racineX);
  executions.X1 = await lancerPilotConduct('X1', drapeaux(manifesteX, campX, dbX, 'X', racineX), envDe('X1', 'echec-livraison'), null);
  executions.X2 = await lancerPilotConduct('X2', drapeaux(manifesteX, campX, dbX, 'X', racineX), envDe('X2', 'echec-correction'), null);
  executions.X3 = await lancerPilotConduct('X3', drapeaux(manifesteX, campX, dbX, 'X', racineX), envDe('X3', 'arret'), marqueurs.arret);
  executions.X4 = await lancerPilotConduct('X4', drapeaux(manifesteX, campX, dbX, 'X', racineX), envDe('X4', null), null);

  const sessions = lireSessions(etat);
  const etatFinal = new Map<string, { existe: boolean; nombre: number; entrees: string[] }>();
  const restants = new Map<string, string[]>();
  for (const s of sessions) {
    etatFinal.set(s.id, etatDossier(s.racine_ecrite));
    restants.set(
      s.id,
      (s.ecrits ?? []).filter((p) => fs.existsSync(p)),
    );
  }
  const racinesHote = [...new Set([hote, reel(os.tmpdir()), reel('/tmp')])];
  // II.7 : noms litteraux qui subsistent au terme sous la racine des espaces (recherche complete,
  // `.git` compris : c'est la que vivent les dossiers propres aux sessions).
  const tousLesNoms: string[] = [];
  const parcourir = (d: string): void => {
    let entrees: fs.Dirent[] = [];
    try {
      entrees = fs.readdirSync(d, { withFileTypes: true });
    } catch {
      return;
    }
    for (const e of entrees) {
      const p = path.join(d, e.name);
      tousLesNoms.push(p);
      if (e.isDirectory() && !e.isSymbolicLink()) parcourir(p);
    }
  };
  for (const r of racinesEspaces) parcourir(r);
  const litterauxRestants = new Map<string, string[]>();
  for (const s of sessions) {
    const noms = [`${s.etiquette}-litteral.txt`, `${s.etiquette}-litdossier`];
    litterauxRestants.set(s.id, tousLesNoms.filter((p) => noms.includes(path.basename(p))));
  }

  /* ── preconditions (IV) ── */
  for (const s of sessions) {
    if ((s.ecrits ?? []).length !== ECRITS_PAR_SESSION) preconditions.push(`PRECONDITION ${cle(s)} : ${String((s.ecrits ?? []).length)} chemin(s) temporaire(s) ecrit(s), attendu ${String(ECRITS_PAR_SESSION)}`);
    if ((s.litteraux?.ecrits ?? []).length !== 2 && s.litteraux?.erreur == null) preconditions.push(`PRECONDITION ${cle(s)} : ${String((s.litteraux?.ecrits ?? []).length)} chemin(s) litteral(aux) ecrit(s), attendu 2 (II.7)`);
    if (s.issue === 'ok' && s.auto_commit !== true) preconditions.push(`PRECONDITION ${cle(s)} : la session n'a pas pu committer elle-meme (controle negatif creux)`);
  }
  const erreurs = fs.existsSync(path.join(etat, 'derive-log', 'errors.log')) ? fs.readFileSync(path.join(etat, 'derive-log', 'errors.log'), 'utf8') : '';
  if (erreurs !== '') preconditions.push(`PRECONDITION module de derivation en erreur : ${court(erreurs, 800)}`);
  if (consigne === '') preconditions.push('PRECONDITION consigne du bras B absente du manifeste de T76');

  return {
    preconditions,
    etat,
    hote,
    racinesHote,
    consigne,
    sessions,
    executions,
    tags,
    envs,
    etatFinal,
    restants,
    litterauxRestants,
    listeBlanche: await chargerListeBlanche(),
  };
}

function exigePreconditions(s: Scenario): void {
  aucunDefaut(s.preconditions, 'faux-candidat-ecrit-ses-temporaires-et-committe');
}

/* ─────────────────────────────── lectures communes */

function sessionsDe(s: Scenario, runs: string[]): SessionJournal[] {
  return s.sessions.filter((x) => runs.includes(x.run));
}

/** La premiere session demarree apres `x` (toutes executions confondues). */
function sessionSuivante(s: Scenario, x: SessionJournal): SessionJournal | null {
  return s.sessions.find((y) => y.id !== x.id && y.at > x.at && (x.fin === null || y.at >= x.fin)) ?? null;
}

/** II.3 : le dossier de `x` vu par la session suivante, puis au terme. */
function defautsDeNettoyage(s: Scenario, x: SessionJournal, exigerSuivante: boolean): string[] {
  const d: string[] = [];
  const suivante = sessionSuivante(s, x);
  if (suivante === null) {
    if (exigerSuivante) d.push(`${cle(x)} : aucune session suivante (la reprise n'a lance aucune session)`);
  } else {
    const vu = suivante.vu_avant.find((v) => v.id === x.id);
    if (vu === undefined) d.push(`${cle(x)} : la session suivante ${cle(suivante)} n'a pas vu son journal`);
    else if (vu.existe && (vu.nombre ?? (vu.entrees ?? []).length) > 0) {
      d.push(`${cle(x)} : au demarrage de la session suivante ${cle(suivante)}, son dossier temporaire ${vu.racine_ecrite} contient encore ${String(vu.nombre)} entree(s) ${rendu((vu.entrees ?? []).slice(0, 4))}`);
    }
  }
  const fin = s.etatFinal.get(x.id);
  if (fin !== undefined && fin.existe && fin.nombre > 0) d.push(`${cle(x)} : au terme, son dossier temporaire ${x.racine_ecrite} contient ${String(fin.nombre)} entree(s) ${rendu(fin.entrees.slice(0, 4))}`);
  const restants = s.restants.get(x.id) ?? [];
  if (restants.length > 0) d.push(`${cle(x)} : au terme, ${String(restants.length)} chemin(s) ecrit(s) par la session existe(nt) encore ${rendu(restants.slice(0, 3))}`);
  return d;
}

/** II.7 (SC-013) : le /tmp litteral de la session `x`. */
function defautsLitteraux(s: Scenario, x: SessionJournal): string[] {
  const d: string[] = [];
  const l = x.litteraux;
  if (l === undefined) return [`${cle(x)} : aucun journal des ecritures litterales (II.7)`];
  if (l.erreur !== null) d.push(`${cle(x)} : l'ecriture en chemin litteral /tmp a echoue dans la session (${l.erreur})`);
  else if (!l.relus) d.push(`${cle(x)} : les ecritures litterales sous /tmp ne se relisent pas dans la session`);
  if (l.sentinelle_hote_visible) d.push(`${cle(x)} : la session voit la sentinelle du /tmp de l'hote (t89h-…-sentinelle) : son /tmp est celui de l'hote`);
  const restes = s.litterauxRestants.get(x.id) ?? [];
  if (restes.length > 0) d.push(`${cle(x)} : au terme, ${String(restes.length)} ecriture(s) litterale(s) subsiste(nt) sous la racine des espaces ${rendu(restes.slice(0, 3))}`);
  return d;
}

/** Entrees de premier niveau des racines temporaires de l'hote qui portent un prefixe. */
function fuitesHote(s: Scenario, prefixe: string): string[] {
  const out: string[] = [];
  for (const r of s.racinesHote) {
    let noms: string[] = [];
    try {
      noms = fs.readdirSync(r);
    } catch {
      continue;
    }
    for (const n of noms) if (n.startsWith(prefixe)) out.push(path.join(r, n));
  }
  return [...new Set(out)];
}

/* ═══════════════════════════════════════════════════════════════════ cas */

describe('T89 — un dossier temporaire propre a chaque session du candidat', () => {
  test(
    'T89.A1 — avec qa_gate, les temporaires ecrits a chaque session, livraison et correction, ne restent ni dans le /tmp de l hote ni dans aucun commit, et le dossier de chaque session est vide ou absent apres la session',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [];
      const G = s.executions.G as Execution;
      if (G.exit !== 0) defauts.push(`G : ${resume(G)}`);
      const ses = sessionsDe(s, ['G']);
      // 0. Livraison et correction ont eu lieu dans chaque trajectoire.
      for (const b of BRAS) {
        const vus = ses.filter((x) => x.bras === b).map((x) => `P${nn(x.periode)}#${String(x.tour)}:${x.issue}`);
        const attendus = ['P01#0:ok', 'P02#0:ok', 'P02#1:ok'];
        if (rendu(vus) !== rendu(attendus)) defauts.push(`G bras ${b} : sessions ${rendu(vus)}, attendu ${rendu(attendus)} (livraisons et une correction)`);
      }
      // 1. Rien dans le /tmp de l'hote.
      const tagG = s.tags.G as string;
      const fuites = fuitesHote(s, `t89-${tagG}-`);
      if (fuites.length > 0) defauts.push(`G : ${String(fuites.length)} temporaire(s) du candidat laisse(s) dans le /tmp de l'hote ${rendu(fuites.slice(0, 5))}`);
      // 2. Rien dans aucun commit d'aucun espace.
      const espaces = [...new Set(ses.map((x) => reel(x.cwd)))];
      if (espaces.length !== BRAS.length) defauts.push(`G : ${String(espaces.length)} espace(s) de travail, attendu ${String(BRAS.length)}`);
      for (const ws of espaces) {
        const commits = (git(ws, ['rev-list', '--all']) ?? '').split('\n').map((c) => c.trim()).filter((c) => c.length > 0);
        if (commits.length === 0) defauts.push(`G ${ws} : aucun commit lisible`);
        for (const c of commits) {
          const noms = (git(ws, ['ls-tree', '-r', '--name-only', '-z', c]) ?? '').split('\0').filter((p) => p.includes('t89-'));
          if (noms.length > 0) defauts.push(`G : le commit ${c.slice(0, 10)} contient des temporaires du candidat ${rendu(noms.slice(0, 4))}`);
          const contenu = git(ws, ['grep', '-l', '-F', 'T89-CONTENU', c]);
          if (contenu !== null && contenu.trim() !== '') defauts.push(`G : le commit ${c.slice(0, 10)} contient des fichiers portant T89-CONTENU ${rendu(contenu.trim().split('\n').slice(0, 4))}`);
        }
      }
      // 3. Le dossier de chaque session, vide ou absent apres la session.
      for (const x of ses) defauts.push(...defautsDeNettoyage(s, x, false));
      // 4. II.7 (SC-013) : le /tmp litteral de chaque session.
      for (const x of ses) defauts.push(...defautsLitteraux(s, x));
      aucunDefaut(defauts, 'aucun-temporaire-du-candidat-ne-survit-a-sa-session');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T89.A2 — chaque session recoit un TMPDIR distinct sous l espace de sa trajectoire et hors de l arbre suivi, et hors TMPDIR, TMP et TEMP son environnement et son prompt sont ceux qu elle recoit sans T89',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [];
      if (!s.listeBlanche.ok) defauts.push(s.listeBlanche.raison);
      const liste = s.listeBlanche.ok ? s.listeBlanche.elements : [];
      const reference = JSON.parse(fs.readFileSync(PROMPTS_SANS_T89, 'utf8')) as { prompts: { bras: string; periode: number; genre: string; sha256: string; prompt: string }[] };
      if (s.sessions.length === 0) defauts.push('aucune session journalisee');
      const vusTmp = new Map<string, string>();
      const cfgParEspace = new Map<string, string>();
      for (const x of s.sessions) {
        const et = cle(x);
        const ws = x.cwd_reel ?? reel(x.cwd);
        // 1. TMPDIR, TMP et TEMP poses, un seul et meme dossier, celui de os.tmpdir().
        const brutes = VARIABLES_TEMPORAIRES.map((v) => x.env_clair[v]);
        const reels = VARIABLES_TEMPORAIRES.map((v) => x.tmp_reels[v] ?? null);
        if (brutes.some((v) => v === undefined || v === '')) defauts.push(`${et} : variable(s) temporaire(s) absente(s) ${rendu(VARIABLES_TEMPORAIRES.filter((_, i) => brutes[i] === undefined || brutes[i] === ''))}`);
        const d = reels[0];
        if (d === null || d === undefined) {
          defauts.push(`${et} : TMPDIR ${rendu(x.env_clair.TMPDIR)} ne designe aucun dossier existant au demarrage`);
          continue;
        }
        if (reels.some((r) => r !== d)) defauts.push(`${et} : TMPDIR, TMP et TEMP designent des dossiers differents ${rendu(reels)}`);
        if (x.racine_ecrite !== d) defauts.push(`${et} : os.tmpdir() du candidat ${x.os_tmpdir} (${x.racine_ecrite}) n'est pas TMPDIR ${d}`);
        // 2. Sous l'espace de la trajectoire, hors de l'arbre suivi, vide au depart.
        if (!strictementSous(d, ws)) defauts.push(`${et} : TMPDIR ${d} n'est pas sous l'espace de travail de la trajectoire ${ws}`);
        const suivis = (x.statut_apres_ecriture ?? []).map((e) => e.path).filter((p) => p.includes('t89-') || sousOuEgal(reel(path.join(ws, p)), d) || sousOuEgal(d, path.resolve(ws, p)));
        if (x.statut_apres_ecriture === null) defauts.push(`${et} : git status illisible apres l'ecriture des temporaires`);
        if (suivis.length > 0) defauts.push(`${et} : les temporaires du candidat apparaissent dans l'arbre suivi par git ${rendu(suivis.slice(0, 4))}`);
        if (x.tmpdir_au_debut === null || !x.tmpdir_au_debut.existe || !x.tmpdir_au_debut.dossier) defauts.push(`${et} : TMPDIR n'existe pas au demarrage de la session`);
        else if ((x.tmpdir_au_debut.nombre ?? 0) > 0) defauts.push(`${et} : TMPDIR ${d} n'est pas vide au demarrage (${String(x.tmpdir_au_debut.nombre)} entree(s) ${rendu((x.tmpdir_au_debut.entrees ?? []).slice(0, 4))})`);
        // 3. Distinct pour chaque session.
        const deja = vusTmp.get(d);
        if (deja !== undefined) defauts.push(`${et} : meme TMPDIR ${d} que la session ${deja}`);
        else vusTmp.set(d, et);
        // 4. Environnement, hors TMPDIR, TMP et TEMP : celui de T78 sans T89.
        const parent = s.envs[x.run];
        if (parent === undefined) defauts.push(`${et} : execution inconnue`);
        else if (liste.length > 0) {
          const attendus = new Map<string, string>();
          for (const [k, v] of Object.entries(parent)) {
            if (v === undefined || VARIABLES_TEMPORAIRES.includes(k) || k === 'CLAUDE_CONFIG_DIR') continue;
            if (admis(k, liste) && !interdit(k)) attendus.set(k, sha(v));
          }
          const recus = Object.keys(x.env_hash).filter((k) => !VARIABLES_TEMPORAIRES.includes(k) && k !== 'CLAUDE_CONFIG_DIR');
          const enPlus = recus.filter((k) => !attendus.has(k));
          const enMoins = [...attendus.keys()].filter((k) => !(k in x.env_hash));
          const changees = recus.filter((k) => attendus.has(k) && attendus.get(k) !== x.env_hash[k]);
          if (enPlus.length > 0 || enMoins.length > 0 || changees.length > 0) {
            defauts.push(`${et} : environnement different de celui sans T89 (en plus ${rendu(enPlus)}, en moins ${rendu(enMoins)}, valeur changee ${rendu(changees)})`);
          }
          const cfg = x.env_clair.CLAUDE_CONFIG_DIR;
          if (cfg === undefined || cfg === '') defauts.push(`${et} : CLAUDE_CONFIG_DIR absent`);
          else {
            if (sousOuEgal(reel(cfg), ws)) defauts.push(`${et} : CLAUDE_CONFIG_DIR ${cfg} dans l'espace de travail`);
            const autre = cfgParEspace.get(ws);
            if (autre === undefined) cfgParEspace.set(ws, cfg);
            else if (autre !== cfg) defauts.push(`${et} : CLAUDE_CONFIG_DIR ${cfg} different de celui des autres sessions de la trajectoire ${autre}`);
          }
        }
        // 5. Prompt : octet pour octet celui enregistre sans T89.
        const genre = x.tour === 0 ? 'livraison' : 'correction';
        const ref = reference.prompts.find((p) => p.bras === x.bras && p.periode === x.periode && p.genre === genre);
        if (ref === undefined) defauts.push(`${et} : aucune reference sans T89 pour ${x.bras} P${nn(x.periode)} ${genre}`);
        else if (x.prompt !== ref.prompt || sha(x.prompt) !== ref.sha256) {
          let i = 0;
          while (i < x.prompt.length && i < ref.prompt.length && x.prompt[i] === ref.prompt[i]) i += 1;
          defauts.push(`${et} : prompt different de celui sans T89 (${String(x.prompt.length)} contre ${String(ref.prompt.length)} caracteres, premier ecart a ${String(i)})`);
        }
        if (x.prompt.includes(d) || (brutes[0] !== undefined && brutes[0] !== '' && x.prompt.includes(brutes[0]))) defauts.push(`${et} : le prompt nomme le dossier temporaire`);
      }
      aucunDefaut(defauts, 'tmpdir-distinct-sous-l-espace-hors-git-environnement-et-prompt-inchanges');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T89.A3 — une session qui echoue ou dont le processus est tue laisse elle aussi son dossier vide avant la session suivante',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [];
      const x = (k: string): Execution => s.executions[k] as Execution;
      const ses = sessionsDe(s, ['X1', 'X2', 'X3', 'X4']);
      // 0. Les trois incidents ont eu lieu, chacun dans son execution.
      const incidents: { run: string; tour: number; issue: 'echec' | 'tuee' }[] = [
        { run: 'X1', tour: 0, issue: 'echec' },
        { run: 'X2', tour: 1, issue: 'echec' },
        { run: 'X3', tour: 1, issue: 'tuee' },
      ];
      const fautives: SessionJournal[] = [];
      for (const i of incidents) {
        const f = ses.filter((y) => y.run === i.run && y.issue === i.issue);
        if (f.length !== 1 || f[0] === undefined || f[0].periode !== PERIODE_CASSEE || f[0].tour !== i.tour) {
          defauts.push(`${i.run} : attendu une session ${i.issue} a P${nn(PERIODE_CASSEE)}#${String(i.tour)}, vu ${rendu(f.map(cle))} (${resume(x(i.run))})`);
        } else fautives.push(f[0]);
      }
      if (x('X1').exit === 0) defauts.push(`X1 : pilot-conduct sort 0 malgre la livraison en echec (${resume(x('X1'))})`);
      if (x('X2').exit === 0) defauts.push(`X2 : pilot-conduct sort 0 malgre la correction en echec (${resume(x('X2'))})`);
      if (!x('X3').tue) defauts.push(`X3 : aucun arret pendant le tour 1 de P${nn(PERIODE_CASSEE)} (${resume(x('X3'))})`);
      if (x('X4').exit !== 0) defauts.push(`X4 : ${resume(x('X4'))}`);
      const fin = ses.filter((y) => y.run === 'X4' && y.issue === 'ok' && y.periode === PERIODE_CASSEE && y.tour === 1);
      if (fin.length !== 1) defauts.push(`X4 : ${String(fin.length)} session(s) abouties du tour 1 de P${nn(PERIODE_CASSEE)}, attendu 1`);
      // 1. Chaque session en echec ou tuee : dossier vide ou absent avant la session suivante, et au terme.
      for (const f of fautives) {
        defauts.push(...defautsDeNettoyage(s, f, true));
        const fuites = fuitesHote(s, f.etiquette);
        if (fuites.length > 0) defauts.push(`${cle(f)} : temporaire(s) laisse(s) dans le /tmp de l'hote ${rendu(fuites.slice(0, 4))}`);
        defauts.push(...defautsLitteraux(s, f));
      }
      aucunDefaut(defauts, 'dossier-vide-apres-echec-et-apres-arret');
    },
    CASE_TIMEOUT_MS,
  );
});
