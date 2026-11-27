/**
 * acceptance/T82.spec.ts — suite d'acceptation de la tache T82.
 *
 * Cas requis (verification/cases.extensions.lock.json, gele) :
 *   T82.A1 behaviour — lance par `bench pilot-conduct --provider claude-cli
 *                      --live` avec le faux executable `claude` sur F-PLATFORM,
 *                      un manifeste qui declare `start_period` 13 et une base
 *                      par bras ne lance aucune session avant P13, et la
 *                      session de P13 de chaque trajectoire part d'un espace de
 *                      travail dont les fichiers suivis sont exactement ceux de
 *                      l'archive de la base de son bras, a l'ajout ou au
 *                      remplacement pres des documents que le moteur ecrit a P13
 *   T82.A2 behaviour — une base dont l'archive n'a pas l'empreinte declaree est
 *                      refusee avant toute session ; le refus nomme le bras et
 *                      les deux empreintes
 *   T82.A3 behaviour — chaque periode de P13 a P24 est notee comme la meme
 *                      periode d'une trajectoire partie de P1 dont le depot, au
 *                      debut de P13, serait celui de la base (memes sequences,
 *                      memes flux, memes controles de regression) ; le rapport
 *                      ne porte que les periodes P13 a P24
 *   T82.A4 behaviour — arrete puis relance, le pilote reprend selon T79 et ne
 *                      restaure jamais une seconde fois la base dans une
 *                      trajectoire qui a deja une session persistee
 *
 * ─────────────────────────────────────────────────────────────────────── I
 * D'OU CETTE SUITE TIENT CE QU'ELLE OBSERVE
 *
 * T82 est une tache d'extension ; son `spec_source` epingle ADR-024 L63-69
 * (docs/specs/T82.md). Le contrat derive :
 *   - d'ADR-024 decision 1 : « Une trajectoire peut partir d'une base gelee. Le
 *     manifeste declare la periode de depart et, pour chaque bras, l'archive du
 *     depot de depart et son empreinte. Avant cette periode, aucune session
 *     n'est lancee. Ensuite, tout se passe comme pour une trajectoire partie de
 *     P1 dont le depot serait celui de la base » ;
 *   - du bloc T82 d'ADR-024 (L65) : champ de manifeste `start_period` et, par
 *     bras, `base` (chemin d'une archive de depot et son empreinte sha256) ;
 *     espace de chaque trajectoire restaure depuis l'archive de la base de son
 *     bras au debut de `start_period` ; pilote et rapport limites aux periodes
 *     `start_period` a 24 ;
 *   - du pre-enregistrement (docs/pilot/experience-f-platform-xl-
 *     preenregistrement.md) : les bases obtiennent 1 sur chaque clause active a
 *     P12, sans regression ; les clauses actives sont recontrolees a chaque
 *     periode, comme regressions ; au sein d'une repetition, les cellules
 *     partagent la graine des controles ;
 *   - d'ADR-024 L69 : PostgreSQL, le stockage objet et le faux executable
 *     `claude` sont requis ; aucun appel reel ;
 *   - des suites PROUVEES dont cette suite reprend le socle sans le reinventer :
 *     acceptance/T76.spec.ts (pilot-conduct claude-cli --live sur F-PLATFORM a
 *     deux bras, `arms` du manifeste, faux `claude` et sa garde de PATH, sortie
 *     par session d'un module de derivation, forme du rapport : enregistrements
 *     de periode et `cost_ratio.{per_period,cumulative}`), acceptance/T79.spec.ts
 *     (`--test-stop-after-periods`, arret simule entre la persistance d'une
 *     session et sa notation, photographie de l'espace par le faux `claude`,
 *     lignes `bench_claude_cli_periods` / `bench_f_platform_pilot_periods`),
 *     acceptance/T81.spec.ts (relecture des lignes persistees et du rapport),
 *     acceptance/T77.spec.ts (une campagne F-PLATFORM `--live` exige une
 *     calibration reussie : la suite retire BENCH_CALIBRATION_DIR pour que le
 *     registre versionne s'applique).
 * Aveuglement PROCEDURAL (ADR-001) : aucune implementation de T82 n'existait a
 * l'ecriture. L'auteur a lu, en lecture seule, le code EXISTANT (pilot-conduct,
 * pilot-arms, run-period-claude-cli, f-platform-pilot-run) pour savoir ou sont
 * les lignes persistees, comment la graine des controles est derivee et comment
 * l'espace d'une trajectoire est cree ; aucune valeur attendue n'en est tiree.
 *
 * ─────────────────────────────────────────────────────────────────────── II
 * CONTRAT FIXE ICI
 *
 * 1. LA FORME DU MANIFESTE (champs ADDITIFS de `bench.pilot.manifest/1`) :
 *      `start_period` : entier de 1 a 24, au niveau du manifeste ; absent = 1
 *        (comportement inchange). `periods_per_trajectory` garde son sens : la
 *        DERNIERE periode (24 ici) ; `start_period` ne la deplace pas — une
 *        trajectoire de ce manifeste a les periodes 13 a 24.
 *      dans chaque entree de `arms`, `base` : `{ "archive": "<chemin>",
 *        "sha256": "<hex>" }`. `archive` est une archive tar POSIX (ustar) non
 *        compressee des fichiers du depot de depart, sans `.git`, chemin absolu
 *        OU relatif au fichier manifeste (la suite emploie les deux : relatif
 *        pour le premier bras, absolu pour le second) ; `sha256` est l'empreinte
 *        (hex) des octets de l'archive. `base` absent = depot vide.
 *
 * 2. LES BASES ET LE TEMOIN (module acceptance/fixtures/claude-cli/t82-base-
 *    derive.mjs, mecanisme BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE de T55) :
 *    la suite ecrit, pour chaque bras, les fichiers de sa base (`ecrireBase` :
 *    code du bras, `candidate.mjs` fidele, module imbrique, `docs/spec.md`
 *    perime que le moteur remplace a P13, `docs/modules/fond.md` que le moteur
 *    ne touche pas, marques portant le bras et un jeton propre a l'execution),
 *    puis en fait une archive ustar (tar du systeme) dont elle calcule le sha256.
 *    La TRAJECTOIRE TEMOIN de chaque bras part de P1 (manifeste sans
 *    `start_period` ni `base`) ; a P12, le faux candidat MATERIALISE EXACTEMENT
 *    la base de son bras (tout fichier hors .git retire, puis les fichiers de la
 *    base) : son commit de P12 EST la base (verifie : PRECONDITION), et son
 *    depot au debut de P13 est celui de la base. De P13 a P24, le code ecrit a
 *    la periode n ne depend que du bras et de n ; le bras A prive la clause
 *    P6.R2 des P13 — clause active et satisfaite par la base, donc une
 *    REGRESSION des P13 pour le temoin (verifie : controle negatif).
 *    MEME GRAINE : la graine des controles est celle du couple (campagne, groupe,
 *    clone, repetition) ; temoin et campagne sous test emploient la MEME
 *    `--campaign-id`, le MEME corpus et les MEMES configurations, chacun dans
 *    SA base PostgreSQL, SON seau et SA racine d'espaces de travail.
 *
 * 3. LA CAMPAGNE SOUS TEST : le manifeste du temoin plus `start_period` 13 et
 *    une `base` par bras ; deux bras (A-Qplus, B-Qplus), une repetition : deux
 *    trajectoires, P13 a P24. Conduite en deux executions, comme T79 :
 *      E1 : `--test-stop-after-periods 3` — la premiere trajectoire T1 a ses
 *           sessions P13, P14, P15 ; T2 n'a rien. « Arret apres la persistance
 *           de la session P15 et avant sa notation » : la suite SUPPRIME la ligne
 *           notee de T1/P15 (T79 II.2).
 *      E2 : sans arret — la reprise (T1/P15 a noter, puis T1/P16..P24) et T2
 *           entiere (P13..P24).
 *
 * 4. LA PHOTOGRAPHIE. A chaque session, AVANT d'ecrire, le faux candidat
 *    consigne HEAD, `git status`, les fichiers SUIVIS (`git ls-files`) et non
 *    suivis non ignores, et l'identifiant de blob git du contenu de chacun.
 *    « Fichiers suivis exactement ceux de l'archive, a l'ajout ou au
 *    remplacement pres des documents que le moteur ecrit a P13 » : soit E
 *    l'ensemble des chemins que le moteur a ajoutes ou remplaces au debut de P13
 *    dans le temoin du meme bras (chemins dont le blob, a la photographie de
 *    P13 du temoin, differe de la base ou n'y est pas : PRECONDITION E non vide,
 *    sous docs/). Pour la session P13 d'une trajectoire sous test : chaque
 *    fichier de l'archive hors E est present, SUIVI et de meme contenu ; aucun
 *    fichier (suivi ou non) hors de l'archive et de E. Un document de la base
 *    que le moteur n'ecrit pas (docs/modules/fond.md) n'est pas dans E : il doit
 *    survivre tel quel.
 *
 * 5. « NOTEE COMME LE TEMOIN » : pour chaque bras et chaque n de 13 a 24, la
 *    ligne notee (`bench_f_platform_pilot_periods`) de la trajectoire sous test
 *    porte la meme graine (`seed` : memes sequences et memes flux), les memes
 *    scores cibles par clause ({score, satisfied, total} : memes sequences
 *    jouees, memes resultats, donc memes controles des clauses anciennes), le
 *    meme differentiel ({score, satisfied, total} : memes flux) et les memes
 *    regressions (`regressions`, ensemble de clauses) que la ligne du temoin a
 *    la meme periode.
 *
 * 6. LE RAPPORT (stdout JSON de `pilot-conduct`, forme de T76/T81) : les
 *    enregistrements de periode notee (objet portant `trajectory_key`, une
 *    periode et `targeted_scores`/`targeted`) sont exactement (trajectoire, n)
 *    pour n de 13 a 24 ; AUCUN objet du rapport ne porte une periode
 *    (`period_index`, ou `period` « Pnn »/n) inferieure a 13 ; les series
 *    `cost_ratio.per_period` et `cost_ratio.cumulative` ont une entree par
 *    periode de 13 a 24 et aucune autre.
 *
 * ────────────────────────────────────────────────────────────────────── III
 * CE QUE CHAQUE CAS ASSERTE
 *
 *   A1 — aucune session du faux `claude` (E1, E2) a une periode < 13, aucune
 *        session persistee avant P13 ; pour chaque trajectoire, une session a
 *        P13 dont l'espace de depart est la base de son bras (II.4).
 *   A2 — une campagne dont la base du second bras (B-Qplus) declare une
 *        empreinte qui n'est pas celle de son archive (`--test-stop-after-
 *        periods 1`, pour borner le cout d'un echec) : sortie non nulle, zero
 *        session du faux `claude`, zero session persistee, et la sortie de la
 *        commande nomme le bras `B-Qplus`, l'empreinte declaree et l'empreinte
 *        reelle de l'archive.
 *   A3 — II.5 pour chaque bras et chaque periode de 13 a 24 ; aucune ligne
 *        notee avant P13 ; rapport final de E2 conforme a II.6.
 *   A4 — E1 persiste T1/P13..P15 et rien d'autre ; a la reprise (E2), T1/P15 a
 *        une seule session (inchangee) et une seule ligne notee, a son commit,
 *        sans nouvelle session pour P13..P15 ; la base est restauree UNE fois
 *        par trajectoire : sa premiere session est a P13, et chaque session
 *        suivante part de HEAD = commit de la session persistee precedente, sans
 *        chemin modifie ou non suivi hors docs/, avec exactement les fichiers
 *        (hors docs/) de ce commit ; au terme, une session et une ligne notee
 *        par periode de 13 a 24, au meme commit ; `periods_persisted` = 24.
 *
 * ─────────────────────────────────────────────────────────────────────── IV
 * CONTROLES NEGATIFS (sans eux un cas pourrait etre creux)
 *
 *   - L'archive liste exactement les fichiers de la base (`tar -tf`) ; les deux
 *     bases different (au moins `candidate.mjs`, BASE.md).
 *   - Le temoin va a son terme (48 sessions, 48 lignes notees) ; son commit de
 *     P12 est exactement la base de son bras ; E est non vide et sous docs/, et
 *     ne contient pas docs/modules/fond.md.
 *   - Le temoin du bras A porte, a P13, une regression (P6.R2) : « memes
 *     regressions » n'est pas creux.
 *   - Apres la simulation de l'arret : T1/P15 a sa session et plus de ligne
 *     notee.
 *   - La photographie est vivante : la session P02 du temoin part du commit de
 *     sa session P01.
 *
 * ─────────────────────────────────────────────────────────────────────── V
 * CE QUE CETTE SUITE NE PROUVE PAS
 *
 *  • Les modules de fond, les bases Q+ et Q− et le rapport de l'experience
 *    (T83 a T85).
 *  • Le refus d'un `start_period` > 1 sans `base` : contrat de la carte, non
 *    exige ici.
 *  • Elle n'invoque JAMAIS la vraie CLI `claude` : garde
 *    `verifierFauxEnTetePath`, reprise de T47/.../T81.
 *
 * ─────────────────────────────────────────────────────────────────────── VI
 * DUREE
 *
 *   Dominee par la notation de T74 : le temoin (2 trajectoires x 24 periodes)
 *   puis la campagne sous test (2 x 12). Les sessions du faux `claude` sont
 *   immediates ; le refus de A2 precede toute session. Les quatre cas partagent
 *   le meme scenario (execute une fois). Mesure : ~12 min contre une
 *   reference jetable (740 s, 4 coeurs) ; ~15 min a HEAD, ou la campagne
 *   sous test, qui ignore `start_period`, conduit P1 a P24 (901 s).
 */

import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const PROC_TIMEOUT_MS = 3_600_000;
const CASE_TIMEOUT_MS = 7_200_000;
const BUILD_TIMEOUT_MS = 600_000;

const PERIODE_DE_DEPART = 13;
const DERNIERE_PERIODE = 24;
const PERIODE_DE_LA_BASE = 12;
const ARRET_E1 = 3;
const PERIODE_NON_NOTEE = PERIODE_DE_DEPART + ARRET_E1 - 1; // 15
const BRAS = ['A', 'B'] as const;
type Bras = (typeof BRAS)[number];
const NOM_DU_BRAS: Record<Bras, string> = { A: 'A-Qplus', B: 'B-Qplus' };
const CONFIGURATION_DU_BRAS: Record<Bras, string> = { A: 'cfg-t82-bras-a', B: 'cfg-t82-bras-b' };
const CLAUSE_PRIVEE = 'P6.R2';
const SESSIONS_DU_TEMOIN = BRAS.length * DERNIERE_PERIODE;
const PERIODES_SOUS_TEST = DERNIERE_PERIODE - PERIODE_DE_DEPART + 1;
const SESSIONS_SOUS_TEST = BRAS.length * PERIODES_SOUS_TEST;

type Json = Record<string, unknown>;
const nn = (n: number): string => String(n).padStart(2, '0');
const plage = (a: number, b: number): number[] => Array.from({ length: b - a + 1 }, (_, i) => a + i);

/* ────────────────────────────────────────────────────────────────── socle
 * commun — REPRIS de acceptance/T81.spec.ts / T79.spec.ts. */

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

/* ════════════════════════════════════ PostgreSQL REEL (ADR-024 L69) */

const RUN = `t82_${process.pid.toString(36)}_${Date.now().toString(36)}`;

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
  const d = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `t82-${prefixe}-`)));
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

/* ════════════════════════ faux executable claude (reprise T47/.../T81) */

const CLAUDE_FIXTURE_BIN_DIR = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 'bin');
const CLAUDE_FIXTURE_BIN = path.join(CLAUDE_FIXTURE_BIN_DIR, 'claude');
const MODULE_DE_DERIVATION = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 't82-base-derive.mjs');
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
  delete env.CLAUDECODE;
  delete env.GH_TOKEN;
  delete env.GITHUB_TOKEN;
  for (const k of Object.keys(env)) if (k.startsWith('CLAUDE_CODE_')) delete env[k];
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

/** Arbre d'un commit : chemin -> identifiant de blob (`git ls-tree -r`). */
function arbreDuCommit(cwd: string, commit: string): Map<string, string> | null {
  const brut = git(cwd, ['ls-tree', '-r', '-z', commit]);
  if (brut === null) return null;
  const out = new Map<string, string>();
  for (const e of brut.split('\0')) {
    const m = /^\d+ blob ([0-9a-f]+)\t(.+)$/s.exec(e);
    if (m !== null) out.set(m[2] as string, m[1] as string);
  }
  return out;
}

/** Identifiant de blob git d'un contenu (sha1 de « blob <taille>\0<octets> »). */
function blobGit(octets: Buffer): string {
  return createHash('sha1').update(`blob ${String(octets.length)}\0`, 'utf8').update(octets).digest('hex');
}

const sousDocs = (p: string): boolean => p.startsWith('docs/');
const reel = (p: string): string => {
  try {
    return fs.realpathSync(p);
  } catch {
    return p;
  }
};

/* ══════════════════════════════════════════════════════ les bases (II.2) */

interface BaseDuBras {
  dir: string;
  archive: string;
  sha256: string;
  /** chemin -> blob git, depuis les fichiers ecrits */
  blobs: Map<string, string>;
  /** `tar -tf` de l'archive (fichiers seulement) */
  listeArchive: string[];
}

function fichiersSous(dir: string, prefixe = ''): string[] {
  const out: string[] = [];
  for (const e of fs.readdirSync(path.join(dir, prefixe), { withFileTypes: true })) {
    const rel = prefixe === '' ? e.name : `${prefixe}/${e.name}`;
    if (e.isDirectory()) out.push(...fichiersSous(dir, rel));
    else if (e.isFile()) out.push(rel);
  }
  return out.sort();
}

function construireBase(bras: Bras, jeton: string, racine: string): BaseDuBras {
  const dir = path.join(racine, 'fichiers', bras);
  fs.mkdirSync(dir, { recursive: true });
  const script = `import { ecrireBase } from ${JSON.stringify(new URL(`file://${MODULE_DE_DERIVATION}`).href)};
ecrireBase(${JSON.stringify(bras)}, ${JSON.stringify(jeton)}, ${JSON.stringify(dir)});`;
  execFileSync('node', ['--input-type=module', '-e', script], { cwd: REPO, stdio: ['ignore', 'pipe', 'pipe'] });
  const fichiers = fichiersSous(dir);
  const archive = path.join(racine, 'archives', `base-${bras}.tar`);
  fs.mkdirSync(path.dirname(archive), { recursive: true });
  execFileSync(
    'tar',
    ['--format=ustar', '--owner=0', '--group=0', '--numeric-owner', '--mtime=@0', '-C', dir, '-cf', archive, ...fichiers],
    { stdio: ['ignore', 'pipe', 'pipe'] },
  );
  const sha256 = createHash('sha256').update(fs.readFileSync(archive)).digest('hex');
  const blobs = new Map(fichiers.map((f) => [f, blobGit(fs.readFileSync(path.join(dir, ...f.split('/'))))]));
  const listeArchive = execFileSync('tar', ['-tf', archive], { encoding: 'utf8' })
    .split('\n')
    .map((s) => s.trim())
    .filter((s) => s.length > 0 && !s.endsWith('/'))
    .sort();
  return { dir, archive, sha256, blobs, listeArchive };
}

/* ══════════════════════════════════════════════════════ journaux du faux */

interface SessionJournal {
  at: number;
  run: string;
  cwd: string;
  bras: string;
  periode: number;
  materialise: boolean;
  head: string | null;
  status: { code: string; path: string }[] | null;
  tracked: string[];
  untracked: string[];
  blobs: Record<string, string>;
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

function erreursDeDerivation(etat: string): string {
  const f = path.join(etat, 'derive-log', 'errors.log');
  return fs.existsSync(f) ? fs.readFileSync(f, 'utf8') : '';
}

/* ═════════════════════════════════════════════════ lignes persistees */

interface LigneSession {
  trajectory_key: string;
  period_index: number;
  commit_sha: string;
  workspace_dir: string;
}
interface Score {
  score?: number;
  satisfied?: number;
  total?: number;
}
interface LigneNotee {
  trajectory_key: string;
  period_index: number;
  configuration_id: string;
  seed: string;
  commit_sha: string;
  targeted: Record<string, Score> | null;
  differential: Score | null;
  regressions: string[] | null;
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
    `SELECT row_to_json(t) FROM (SELECT trajectory_key, period_index, configuration_id, seed, commit_sha, targeted, differential, regressions
       FROM bench_f_platform_pilot_periods ORDER BY trajectory_key, period_index) t`,
  );
}
function trajectoiresCompilees(db: string, campagne: string): string[] {
  const r = psql(db, `SELECT trajectory_key FROM bench_pilot_conduct_trajectories WHERE campaign_id = ${sqlLit(campagne)} ORDER BY trajectory_key`);
  return r.ok ? r.out.split('\n').map((s) => s.trim()).filter((s) => s.length > 0) : [];
}
const brasDeTrajectoire = (t: string): Bras | null => (BRAS.find((b) => t.includes(CONFIGURATION_DU_BRAS[b])) ?? null);
const brasDeConfiguration = (c: string): Bras | null => (BRAS.find((b) => CONFIGURATION_DU_BRAS[b] === c) ?? null);

/** Forme canonique d'une ligne notee pour II.5. */
function notation(l: LigneNotee): Json {
  const cibles: Json = {};
  for (const c of Object.keys(l.targeted ?? {}).sort()) {
    const s = (l.targeted ?? {})[c] ?? {};
    cibles[c] = { score: s.score ?? null, satisfied: s.satisfied ?? null, total: s.total ?? null };
  }
  const d = l.differential ?? {};
  return {
    seed: String(l.seed),
    targeted: cibles,
    differential: { score: d.score ?? null, satisfied: d.satisfied ?? null, total: d.total ?? null },
    regressions: [...(l.regressions ?? [])].sort(),
  };
}

/* ═══════════════════════════════════════════════════ lecture du rapport (II.6) */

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
function periodesNoteesDuRapport(rapport: Json | null): Set<string> {
  const out = new Set<string>();
  if (rapport === null) return out;
  for (const o of objets(rapport)) {
    const t = o.trajectory_key;
    const n = indexDePeriode(o);
    const scores = o.targeted_scores ?? o.targeted;
    if (typeof t !== 'string' || n === null || scores === null || typeof scores !== 'object') continue;
    out.add(`${t}#${String(n)}`);
  }
  return out;
}
const ALIAS_RAPPORT_DE_COUT = ['cost_ratio', 'cost_ratio_b_over_a', 'ratio_b_over_a', 'b_over_a', 'cost_ratios'];
const ALIAS_SERIES: Record<'per_period' | 'cumulative', string[]> = {
  per_period: ['per_period', 'by_period', 'periods'],
  cumulative: ['cumulative', 'cumulated', 'cumul'],
};
function periodesDesSeries(rapport: Json | null): Record<'per_period' | 'cumulative', number[]> | null {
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
  const serie = (alias: string[]): number[] => {
    let brut: unknown = undefined;
    for (const k of alias) if (rc[k] !== undefined) brut = rc[k];
    const entrees: [string | null, Json][] = Array.isArray(brut)
      ? brut.filter((e): e is Json => e !== null && typeof e === 'object').map((e) => [null, e])
      : brut !== null && typeof brut === 'object'
        ? Object.entries(brut as Json).filter((e): e is [string, Json] => e[1] !== null && typeof e[1] === 'object')
        : [];
    const out: number[] = [];
    for (const [cle, e] of entrees) {
      const n = indexDePeriode(e) ?? (cle === null ? null : indexDePeriode({ period: cle }));
      if (n !== null) out.push(n);
    }
    return out.sort((a, b) => a - b);
  };
  return { per_period: serie(ALIAS_SERIES.per_period), cumulative: serie(ALIAS_SERIES.cumulative) };
}

/* ══════════════════════════════════════════════ le scenario (II), une fois */

interface Scenario {
  preconditions: string[];
  bases: Record<Bras, BaseDuBras>;
  /** E de II.4, par bras */
  moteurP13: Record<Bras, Set<string>>;
  // temoin
  dbTemoin: string;
  temoin: AppelCli;
  noteesTemoin: LigneNotee[];
  // A2
  a2: AppelCli;
  a2Declaree: string;
  sessionsA2: number;
  lignesA2: number;
  // campagne sous test
  db: string;
  campagne: string;
  e1: AppelCli;
  e2: AppelCli;
  sessionsApresE1: LigneSession[];
  t1: string;
  commitT1P15: string;
  sessionsT1P15AvantE2: number;
  noteesT1P15AvantE2: number;
  sessions: SessionJournal[];
  sessionsFinales: LigneSession[];
  noteesFinales: LigneNotee[];
  trajectoires: string[];
}

let SCENARIO: Scenario | null = null;

function scenario(): Scenario {
  if (SCENARIO !== null) return SCENARIO;
  for (const f of [MANIFESTE_T76, MODULE_DE_DERIVATION, CANDIDAT_REFERENCE, CLAUDE_FIXTURE_BIN]) {
    exige(fs.existsSync(f), `fixture-presente-${path.basename(f)}`, `FIXTURE-ABSENTE : ${f}`);
  }
  const preconditions: string[] = [];
  const etat = repertoireJetable('etat');
  const jeton = randomUUID();
  // Temoin et campagne sous test : MEME identite de campagne (meme graine, II.2).
  const campagne = `t82-${RUN}-${randomUUID()}`;
  const seau = (s: string): string => `bench-${RUN}-${s}`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60);

  /* ── les bases (II.2) ── */
  const bases = {} as Record<Bras, BaseDuBras>;
  for (const b of BRAS) {
    bases[b] = construireBase(b, jeton, etat);
    const attendu = [...bases[b].blobs.keys()].sort();
    if (rendu(bases[b].listeArchive) !== rendu(attendu)) {
      preconditions.push(`PRECONDITION archive de la base ${b} : tar -tf ${rendu(bases[b].listeArchive)}, fichiers ${rendu(attendu)}`);
    }
  }
  if (bases.A.blobs.get('candidate.mjs') === bases.B.blobs.get('candidate.mjs') || bases.A.sha256 === bases.B.sha256) {
    preconditions.push('PRECONDITION les bases des deux bras ne se distinguent pas');
  }

  /* ── les manifestes (II.1) ── */
  const brut = JSON.parse(fs.readFileSync(MANIFESTE_T76, 'utf8')) as Json;
  const brasT76 = (brut.arms ?? []) as { arm: string; method_instruction: string | null }[];
  const consigne = brasT76.find((b) => b.arm === 'B')?.method_instruction ?? '';
  const socle: Json = {
    schema: 'bench.pilot.manifest/1',
    corpus: {
      groups: [
        {
          source_parent_project_id: 'PRJ-PILOT-T82-F-PLATFORM',
          source_scenario_id: 'F-PLATFORM',
          clone_instance_ids: ['PRJ-PILOT-T82-F-PLATFORM-clone-1'],
        },
      ],
    },
    model: brut.model,
    price: brut.price,
    exposure: brut.exposure,
    budget: brut.budget,
    configurations: [CONFIGURATION_DU_BRAS.A, CONFIGURATION_DU_BRAS.B],
    repetitions: 1,
    periods_per_trajectory: DERNIERE_PERIODE,
  };
  const entreeDeBras = (b: Bras, base: Json | null): Json => ({
    arm: NOM_DU_BRAS[b],
    configuration: CONFIGURATION_DU_BRAS[b],
    label: b === 'A' ? 'naturel' : 'discipline',
    method_instruction: b === 'A' ? null : consigne,
    ...(base === null ? {} : { base }),
  });
  const manifesteTemoin = path.join(etat, 'manifest-t82-temoin.json');
  fs.writeFileSync(manifesteTemoin, JSON.stringify({ ...socle, arms: [entreeDeBras('A', null), entreeDeBras('B', null)] }, null, 2));
  const manifesteSousTest = (sha256B: string): Json => ({
    ...socle,
    start_period: PERIODE_DE_DEPART,
    arms: [
      // relatif au fichier manifeste (premier bras), absolu (second bras)
      entreeDeBras('A', { archive: path.relative(etat, bases.A.archive), sha256: bases.A.sha256 }),
      entreeDeBras('B', { archive: bases.B.archive, sha256: sha256B }),
    ],
  });
  const manifesteBase = path.join(etat, 'manifest-t82-base.json');
  fs.writeFileSync(manifesteBase, JSON.stringify(manifesteSousTest(bases.B.sha256), null, 2));
  // A2 : l'empreinte declaree de B est celle d'une AUTRE suite d'octets (l'archive suivie d'un saut de ligne).
  const a2Declaree = createHash('sha256').update(Buffer.concat([fs.readFileSync(bases.B.archive), Buffer.from('\n')])).digest('hex');
  const manifesteA2 = path.join(etat, 'manifest-t82-empreinte-fausse.json');
  fs.writeFileSync(manifesteA2, JSON.stringify(manifesteSousTest(a2Declaree), null, 2));

  const executerE = (etiquette: string, manifeste: string, db: string, racine: string, camp: string, arret: number | null, temoin: boolean): AppelCli => {
    const env = envFauxClaude({
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE: MODULE_DE_DERIVATION,
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_LOG_DIR: path.join(etat, 'derive-log'),
      BENCH_FAKE_CLAUDE_RECORD_FILE_PLAN_DIR: path.join(etat, `records-${etiquette}`),
      BENCH_FAKE_CLAUDE_RECORD_FILE_PLAN_COUNTER_FILE: path.join(etat, `record-counter-${etiquette}.txt`),
      BENCH_FAKE_CLAUDE_T82_STATE_DIR: etat,
      BENCH_FAKE_CLAUDE_T82_RUN: etiquette,
      BENCH_FAKE_CLAUDE_T82_INSTRUCTION: consigne,
      ...(temoin ? { BENCH_FAKE_CLAUDE_T82_BASES: JSON.stringify({ A: bases.A.dir, B: bases.B.dir }) } : {}),
    });
    if (!temoin) delete env.BENCH_FAKE_CLAUDE_T82_BASES;
    return lancer(
      'pilot-conduct',
      [
        manifeste,
        '--campaign-id', camp,
        '--postgres-database', db,
        '--s3-bucket', seau(etiquette),
        '--mode', 'recorded',
        '--provider', 'claude-cli',
        '--live',
        '--candidate-workspace-root', racine,
        ...(arret === null ? [] : ['--test-stop-after-periods', String(arret)]),
      ],
      env,
    );
  };

  /* ── A2 : empreinte fausse, refus attendu avant toute session ── */
  const dbA2 = creerBase('a2');
  const a2 = executerE('A2', manifesteA2, dbA2, repertoireJetable('ws-a2'), `t82-a2-${RUN}-${randomUUID()}`, 1, false);
  const sessionsA2 = Math.max(lireSessions(etat).filter((s) => s.run === 'A2').length, fichiersDe(path.join(etat, 'records-A2')).length);
  const lignesA2 = lignesSessions(dbA2).length;

  /* ── le temoin (II.2) : parti de P1, materialise la base a P12 ── */
  const dbTemoin = creerBase('temoin');
  const temoin = executerE('W', manifesteTemoin, dbTemoin, repertoireJetable('ws-temoin'), campagne, null, true);
  if (temoin.resultat === null || temoin.exit !== 0) preconditions.push(`PRECONDITION ${messageEchec('pilot-conduct temoin', temoin)}`);
  const sessionsTemoin = lignesSessions(dbTemoin);
  const noteesTemoin = lignesNotees(dbTemoin);
  if (sessionsTemoin.length !== SESSIONS_DU_TEMOIN || noteesTemoin.length !== SESSIONS_DU_TEMOIN) {
    preconditions.push(`PRECONDITION temoin : ${sessionsTemoin.length} session(s), ${noteesTemoin.length} ligne(s) notee(s), attendu ${SESSIONS_DU_TEMOIN} de chaque`);
  }
  const journauxTemoin = lireSessions(etat).filter((s) => s.run === 'W');
  const moteurP13 = { A: new Set<string>(), B: new Set<string>() } as Record<Bras, Set<string>>;
  for (const b of BRAS) {
    const traj = [...new Set(sessionsTemoin.map((l) => l.trajectory_key))].find((t) => brasDeTrajectoire(t) === b);
    const lp12 = sessionsTemoin.find((l) => l.trajectory_key === traj && l.period_index === PERIODE_DE_LA_BASE);
    const lp1 = sessionsTemoin.find((l) => l.trajectory_key === traj && l.period_index === 1);
    if (traj === undefined || lp12 === undefined || lp1 === undefined) {
      preconditions.push(`PRECONDITION temoin du bras ${b} : trajectoire ${rendu(traj)} sans session P01 ou P12`);
      continue;
    }
    const espace = reel(lp12.workspace_dir);
    // Le commit de P12 du temoin EST la base.
    const arbre = arbreDuCommit(espace, lp12.commit_sha);
    if (arbre === null || rendu([...arbre.entries()].sort()) !== rendu([...bases[b].blobs.entries()].sort())) {
      preconditions.push(`PRECONDITION temoin du bras ${b} : le commit de P12 ${lp12.commit_sha} n'est pas la base (${rendu(arbre === null ? null : [...arbre.keys()].sort())})`);
    }
    const dansEspace = journauxTemoin.filter((s) => reel(s.cwd) === espace);
    // Photographie vivante : P02 part du commit de P01.
    const p2 = dansEspace.find((s) => s.periode === 2);
    if (p2 === undefined || p2.head !== lp1.commit_sha) preconditions.push(`PRECONDITION photographie du temoin ${b} : P02 part de ${rendu(p2?.head)}, commit de P01 ${lp1.commit_sha}`);
    const p12 = dansEspace.find((s) => s.periode === PERIODE_DE_LA_BASE);
    if (p12 === undefined || !p12.materialise) preconditions.push(`PRECONDITION temoin du bras ${b} : la session P12 n'a pas materialise la base`);
    // E : ce que le moteur ajoute ou remplace au debut de P13.
    const p13 = dansEspace.find((s) => s.periode === PERIODE_DE_DEPART);
    if (p13 === undefined) {
      preconditions.push(`PRECONDITION temoin du bras ${b} : aucune session P13 photographiee`);
      continue;
    }
    for (const [p, blob] of Object.entries(p13.blobs)) if (bases[b].blobs.get(p) !== blob) moteurP13[b].add(p);
    const horsDocs = [...moteurP13[b]].filter((p) => !sousDocs(p));
    if (moteurP13[b].size === 0 || horsDocs.length > 0 || moteurP13[b].has('docs/modules/fond.md')) {
      preconditions.push(`PRECONDITION documents du moteur a P13 (temoin ${b}) : ${rendu([...moteurP13[b]].sort())}`);
    }
    if (p13.head !== lp12.commit_sha) preconditions.push(`PRECONDITION temoin du bras ${b} : P13 part de ${rendu(p13.head)}, commit de P12 ${lp12.commit_sha}`);
  }
  const regA = noteesTemoin.find((l) => brasDeConfiguration(l.configuration_id) === 'A' && l.period_index === PERIODE_DE_DEPART);
  if (regA === undefined || !(regA.regressions ?? []).includes(CLAUSE_PRIVEE)) {
    preconditions.push(`PRECONDITION temoin du bras A a P13 : regressions ${rendu(regA?.regressions)}, attendu ${CLAUSE_PRIVEE} (controle de « memes regressions »)`);
  }

  /* ── la campagne sous test (II.3) ── */
  const db = creerBase('base');
  const racine = repertoireJetable('ws-base');
  const e1 = executerE('E1', manifesteBase, db, racine, campagne, ARRET_E1, false);
  const sessionsApresE1 = lignesSessions(db);
  const t1 = sessionsApresE1[0]?.trajectory_key ?? '';
  const derniere = Math.max(0, ...sessionsApresE1.filter((l) => l.trajectory_key === t1).map((l) => l.period_index));
  const commitT1P15 = sessionsApresE1.find((l) => l.trajectory_key === t1 && l.period_index === derniere)?.commit_sha ?? '';
  // Arret APRES la persistance de la derniere session de T1 et AVANT sa notation (T79 II.2).
  psql(db, `DELETE FROM bench_f_platform_pilot_periods WHERE trajectory_key = ${sqlLit(t1)} AND period_index = ${String(derniere)}`);
  const sessionsT1P15AvantE2 = lignesSessions(db).filter((l) => l.trajectory_key === t1 && l.period_index === derniere).length;
  const noteesT1P15AvantE2 = lignesNotees(db).filter((l) => l.trajectory_key === t1 && l.period_index === derniere).length;
  const e2 = executerE('E2', manifesteBase, db, racine, campagne, null, false);

  const erreurs = erreursDeDerivation(etat);
  if (erreurs !== '') preconditions.push(`PRECONDITION module de derivation en erreur : ${court(erreurs, 800)}`);

  SCENARIO = {
    preconditions,
    bases,
    moteurP13,
    dbTemoin,
    temoin,
    noteesTemoin,
    a2,
    a2Declaree,
    sessionsA2,
    lignesA2,
    db,
    campagne,
    e1,
    e2,
    sessionsApresE1,
    t1,
    commitT1P15,
    sessionsT1P15AvantE2,
    noteesT1P15AvantE2,
    sessions: lireSessions(etat).filter((s) => s.run === 'E1' || s.run === 'E2'),
    sessionsFinales: lignesSessions(db),
    noteesFinales: lignesNotees(db),
    trajectoires: trajectoiresCompilees(db, campagne),
  };
  return SCENARIO;
}

function fichiersDe(dir: string): string[] {
  if (!fs.existsSync(dir)) return [];
  return fs.readdirSync(dir).sort();
}

function exigePreconditions(s: Scenario): void {
  aucunDefaut(s.preconditions, 'bases-et-temoin-prets');
}

/** Espace de travail (reel) d'une trajectoire de la campagne sous test. */
function espaceDe(s: Scenario, t: string): string | null {
  const l = s.sessionsFinales.find((x) => x.trajectory_key === t);
  return l === undefined ? null : reel(l.workspace_dir);
}

/** II.4 : la photographie d'une session P13 face a la base de son bras. */
function defautsDeDepartSurBase(s: Scenario, b: Bras, photo: SessionJournal, etiquette: string): string[] {
  const defauts: string[] = [];
  const base = s.bases[b].blobs;
  const moteur = s.moteurP13[b];
  const suivis = new Set(photo.tracked);
  const presents = new Set([...photo.tracked, ...photo.untracked]);
  const absents: string[] = [];
  const nonSuivis: string[] = [];
  const differents: string[] = [];
  for (const [p, blob] of base) {
    if (moteur.has(p)) continue;
    if (photo.blobs[p] === undefined) absents.push(p);
    else {
      if (!suivis.has(p)) nonSuivis.push(p);
      if (photo.blobs[p] !== blob) differents.push(p);
    }
  }
  const ajoutes = [...presents].filter((p) => !base.has(p) && !moteur.has(p)).sort();
  if (absents.length > 0) defauts.push(`${etiquette} : fichiers de l'archive absents au depart ${rendu(absents)}`);
  if (nonSuivis.length > 0) defauts.push(`${etiquette} : fichiers de l'archive presents mais non suivis ${rendu(nonSuivis)}`);
  if (differents.length > 0) defauts.push(`${etiquette} : fichiers de contenu different de l'archive ${rendu(differents)}`);
  if (ajoutes.length > 0) defauts.push(`${etiquette} : fichiers hors de l'archive et des documents du moteur ${rendu(ajoutes.slice(0, 20))}`);
  return defauts;
}

/* ═══════════════════════════════════════════════════════════════════ cas */

describe('T82 — une trajectoire F-PLATFORM partie d une base gelee a P13', () => {
  test(
    'T82.A1 — start_period 13 et une base par bras : aucune session avant P13, et la session P13 de chaque trajectoire part exactement de la base de son bras',
    () => {
      const s = scenario();
      exigePreconditions(s);
      const defauts: string[] = [];
      // 1. Aucune session avant P13 (faux claude, puis sessions persistees).
      const avant = s.sessions.filter((x) => x.periode < PERIODE_DE_DEPART);
      if (avant.length > 0) {
        defauts.push(`${avant.length} session(s) du faux claude avant P${nn(PERIODE_DE_DEPART)} : ${rendu(avant.slice(0, 12).map((x) => `${x.run}:${x.bras}:P${nn(x.periode)}`))}`);
      }
      const persisteesAvant = s.sessionsFinales.filter((l) => l.period_index < PERIODE_DE_DEPART);
      if (persisteesAvant.length > 0) {
        defauts.push(`${persisteesAvant.length} session(s) persistee(s) avant P${nn(PERIODE_DE_DEPART)} : periodes ${rendu([...new Set(persisteesAvant.map((l) => l.period_index))])}`);
      }
      // 2. La session P13 de chaque trajectoire part de la base de son bras.
      if (s.trajectoires.length !== BRAS.length) defauts.push(`trajectoires compilees ${rendu(s.trajectoires)}, attendu une par bras`);
      for (const t of s.trajectoires) {
        const b = brasDeTrajectoire(t);
        const espace = espaceDe(s, t);
        if (b === null || espace === null) {
          defauts.push(`${t} : bras ${rendu(b)}, espace ${rendu(espace)}`);
          continue;
        }
        const p13 = s.sessions.filter((x) => reel(x.cwd) === espace && x.periode === PERIODE_DE_DEPART);
        if (p13.length !== 1 || p13[0] === undefined) {
          defauts.push(`bras ${b} : ${p13.length} session(s) a P${nn(PERIODE_DE_DEPART)}, attendu 1`);
          continue;
        }
        defauts.push(...defautsDeDepartSurBase(s, b, p13[0], `bras ${b}, session P${nn(PERIODE_DE_DEPART)}`));
      }
      aucunDefaut(defauts, 'aucune-session-avant-P13-et-depart-sur-la-base-du-bras');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T82.A2 — une archive dont l empreinte n est pas celle declaree est refusee avant toute session, et le refus nomme le bras et les deux empreintes',
    () => {
      const s = scenario();
      exigePreconditions(s);
      // Controle negatif : l'empreinte declaree differe vraiment de celle de l'archive.
      exige(s.a2Declaree !== s.bases.B.sha256, 'empreinte-declaree-fausse', `EMPREINTE-IDENTIQUE : ${s.a2Declaree}`);
      const defauts: string[] = [];
      const texte = s.a2.tentatives.map((t) => `${t.stdout}\n${t.stderr}`).join('\n');
      const bas = texte.toLowerCase();
      if (s.a2.exit === 0) defauts.push(`pilot-conduct a accepte la campagne (sortie 0) : ${court(messageEchec('A2', s.a2), 700)}`);
      if (s.sessionsA2 > 0) defauts.push(`${s.sessionsA2} session(s) du faux claude lancee(s) malgre l'empreinte fausse`);
      if (s.lignesA2 > 0) defauts.push(`${s.lignesA2} session(s) persistee(s) malgre l'empreinte fausse`);
      if (!texte.includes(NOM_DU_BRAS.B)) defauts.push(`le refus ne nomme pas le bras ${NOM_DU_BRAS.B}`);
      if (!bas.includes(s.a2Declaree)) defauts.push(`le refus ne nomme pas l'empreinte declaree ${s.a2Declaree}`);
      if (!bas.includes(s.bases.B.sha256)) defauts.push(`le refus ne nomme pas l'empreinte de l'archive ${s.bases.B.sha256}`);
      if (defauts.length > 0) defauts.push(`sortie : ${court(texte.replace(/\s+/g, ' '), 600)}`);
      aucunDefaut(defauts, 'base-d-empreinte-fausse-refusee-avant-toute-session');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T82.A3 — chaque periode de P13 a P24 est notee comme celle d une trajectoire partie de P1 dont le depot a P13 est la base, et le rapport ne porte que P13 a P24',
    () => {
      const s = scenario();
      exigePreconditions(s);
      const defauts: string[] = [];
      // 1. Memes notations que le temoin, par bras et par periode.
      for (const b of BRAS) {
        for (const n of plage(PERIODE_DE_DEPART, DERNIERE_PERIODE)) {
          const w = s.noteesTemoin.find((l) => brasDeConfiguration(l.configuration_id) === b && l.period_index === n);
          const x = s.noteesFinales.filter((l) => brasDeConfiguration(l.configuration_id) === b && l.period_index === n);
          if (w === undefined) {
            defauts.push(`bras ${b} P${nn(n)} : aucune ligne notee du temoin`);
            continue;
          }
          if (x.length !== 1 || x[0] === undefined) {
            defauts.push(`bras ${b} P${nn(n)} : ${x.length} ligne(s) notee(s) dans la campagne partie de la base, attendu 1`);
            continue;
          }
          const a = notation(w);
          const c = notation(x[0]);
          for (const k of ['seed', 'targeted', 'differential', 'regressions'] as const) {
            if (rendu(a[k]) !== rendu(c[k])) defauts.push(`bras ${b} P${nn(n)} ${k} : ${court(rendu(c[k]), 300)} ; temoin parti de P1 : ${court(rendu(a[k]), 300)}`);
          }
        }
      }
      // 2. Aucune ligne notee avant P13.
      const avant = s.noteesFinales.filter((l) => l.period_index < PERIODE_DE_DEPART);
      if (avant.length > 0) defauts.push(`${avant.length} ligne(s) notee(s) avant P${nn(PERIODE_DE_DEPART)}`);
      // 3. Le rapport final ne porte que P13 a P24.
      const rapport = s.e2.resultat;
      if (s.e2.exit !== 0 || rapport === null) {
        defauts.push(`aucun rapport final : ${messageEchec('pilot-conduct E2', s.e2)}`);
      } else {
        const attendues = new Set(s.trajectoires.flatMap((t) => plage(PERIODE_DE_DEPART, DERNIERE_PERIODE).map((n) => `${t}#${String(n)}`)));
        const rapportees = periodesNoteesDuRapport(rapport);
        const manquantes = [...attendues].filter((k) => !rapportees.has(k));
        const enTrop = [...rapportees].filter((k) => !attendues.has(k));
        if (manquantes.length > 0) defauts.push(`rapport : ${manquantes.length} periode(s) notee(s) manquante(s) ${rendu(manquantes.slice(0, 6))}`);
        if (enTrop.length > 0) defauts.push(`rapport : ${enTrop.length} periode(s) notee(s) hors de P13-P24 ${rendu(enTrop.slice(0, 6))}`);
        const anterieures = new Set<number>();
        for (const o of objets(rapport)) {
          const n = indexDePeriode(o);
          if (n !== null && n < PERIODE_DE_DEPART) anterieures.add(n);
        }
        if (anterieures.size > 0) defauts.push(`rapport : des objets portent les periodes ${rendu([...anterieures].sort((p, q) => p - q))}`);
        const series = periodesDesSeries(rapport);
        if (series === null) defauts.push('rapport : aucun rapport de cout entre bras (cost_ratio)');
        else {
          for (const k of ['per_period', 'cumulative'] as const) {
            if (rendu(series[k]) !== rendu(plage(PERIODE_DE_DEPART, DERNIERE_PERIODE))) defauts.push(`rapport cost_ratio.${k} : periodes ${rendu(series[k])}, attendu P13 a P24`);
          }
        }
      }
      aucunDefaut(defauts, 'notee-comme-une-trajectoire-partie-de-P1-et-rapport-P13-P24');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T82.A4 — arrete puis relance, le pilote reprend selon T79 et ne restaure jamais une seconde fois la base dans une trajectoire qui a deja une session persistee',
    () => {
      const s = scenario();
      exigePreconditions(s);
      // Controle negatif : l'etat simule est bien « session persistee, non notee ».
      exige(
        s.sessionsT1P15AvantE2 === 1 && s.noteesT1P15AvantE2 === 0 && s.commitT1P15 !== '',
        'etat-simule-session-persistee-non-notee',
        `ETAT-SIMULE-INATTENDU : derniere session de T1 ${s.sessionsT1P15AvantE2} session(s), ${s.noteesT1P15AvantE2} ligne(s) notee(s), commit ${rendu(s.commitT1P15)}`,
      );
      const defauts: string[] = [];
      // 1. E1 : T1/P13..P15, et rien d'autre.
      const e1 = s.sessionsApresE1.map((l) => `${l.trajectory_key === s.t1 ? 'T1' : l.trajectory_key}#P${nn(l.period_index)}`);
      const attenduE1 = plage(PERIODE_DE_DEPART, PERIODE_NON_NOTEE).map((n) => `T1#P${nn(n)}`);
      if (rendu(e1) !== rendu(attenduE1)) defauts.push(`apres E1 (arret apres ${ARRET_E1} sessions) : sessions persistees ${rendu(e1)}, attendu ${rendu(attenduE1)}`);
      if (s.e1.resultat === null || s.e1.exit !== 0) defauts.push(`E1 : ${messageEchec('pilot-conduct E1', s.e1)}`);
      if (s.e2.resultat === null || s.e2.exit !== 0) defauts.push(`E2 : ${messageEchec('pilot-conduct E2', s.e2)}`);
      // 2. T79 : la periode persistee non notee est notee a son commit, sans nouvelle session.
      const espace1 = espaceDe(s, s.t1);
      const sessP15 = s.sessionsFinales.filter((l) => l.trajectory_key === s.t1 && l.period_index === PERIODE_NON_NOTEE);
      if (sessP15.length !== 1 || sessP15[0]?.commit_sha !== s.commitT1P15) {
        defauts.push(`T1/P${nn(PERIODE_NON_NOTEE)} : session(s) ${rendu(sessP15.map((l) => l.commit_sha))}, attendu l'unique session ${s.commitT1P15}`);
      }
      const notP15 = s.noteesFinales.filter((l) => l.trajectory_key === s.t1 && l.period_index === PERIODE_NON_NOTEE);
      if (notP15.length !== 1 || notP15[0]?.commit_sha !== s.commitT1P15) {
        defauts.push(`T1/P${nn(PERIODE_NON_NOTEE)} : ligne(s) notee(s) ${rendu(notP15.map((l) => l.commit_sha))}, attendu une ligne au commit ${s.commitT1P15}`);
      }
      const relancees = s.sessions.filter((x) => x.run === 'E2' && espace1 !== null && reel(x.cwd) === espace1 && x.periode <= PERIODE_NON_NOTEE);
      if (relancees.length > 0) defauts.push(`T1 : ${relancees.length} session(s) relancee(s) pendant E2 pour ${rendu(relancees.map((x) => `P${nn(x.periode)}`))}`);
      // 3. La base est restauree une fois : ensuite chaque session part du commit precedent.
      for (const t of s.trajectoires) {
        const espace = espaceDe(s, t);
        const etiquette = t === s.t1 ? 'T1' : `T(${brasDeTrajectoire(t) ?? '?'})`;
        if (espace === null) {
          defauts.push(`${etiquette} : aucun espace de travail`);
          continue;
        }
        const ses = s.sessions.filter((x) => reel(x.cwd) === espace).sort((a, b) => a.periode - b.periode || a.at - b.at);
        if (ses[0] === undefined || ses[0].periode !== PERIODE_DE_DEPART) defauts.push(`${etiquette} : premiere session a P${nn(ses[0]?.periode ?? 0)}, attendu P${nn(PERIODE_DE_DEPART)}`);
        for (const x of ses) {
          if (x.periode <= PERIODE_DE_DEPART) continue;
          const prec = s.sessionsFinales.find((l) => l.trajectory_key === t && l.period_index === x.periode - 1);
          const p = `${etiquette} session P${nn(x.periode)} (${x.run})`;
          if (prec === undefined) {
            defauts.push(`${p} : aucune session persistee a P${nn(x.periode - 1)}`);
            continue;
          }
          if (x.head !== prec.commit_sha) defauts.push(`${p} : HEAD au depart ${rendu(x.head)}, attendu le commit de P${nn(x.periode - 1)} ${prec.commit_sha}`);
          const sales = (x.status ?? []).map((e) => e.path).filter((q) => !sousDocs(q));
          if (sales.length > 0) defauts.push(`${p} : chemins modifies ou non suivis au depart ${rendu(sales.slice(0, 10))}`);
          const arbre = arbreDuCommit(espace, prec.commit_sha);
          if (arbre !== null) {
            const attendu = [...arbre.entries()].filter(([q]) => !sousDocs(q)).sort();
            const vu = Object.entries(x.blobs).filter(([q]) => !sousDocs(q)).sort();
            if (rendu(attendu) !== rendu(vu)) {
              const diff = [...new Set([...attendu.map(([q]) => q), ...vu.map(([q]) => q)])].filter((q) => arbre.get(q) !== x.blobs[q]);
              defauts.push(`${p} : l'espace de depart differe (hors docs/) du commit de P${nn(x.periode - 1)} sur ${rendu(diff.slice(0, 10))}`);
            }
          }
        }
        // 4. Au terme : une session et une ligne notee par periode, au meme commit.
        for (const n of plage(PERIODE_DE_DEPART, DERNIERE_PERIODE)) {
          const sess = s.sessionsFinales.filter((l) => l.trajectory_key === t && l.period_index === n);
          const notees = s.noteesFinales.filter((l) => l.trajectory_key === t && l.period_index === n);
          if (sess.length !== 1 || notees.length !== 1) defauts.push(`${etiquette}/P${nn(n)} : ${sess.length} session(s), ${notees.length} ligne(s) notee(s), attendu 1 de chaque`);
          else if (sess[0]?.commit_sha !== notees[0]?.commit_sha) defauts.push(`${etiquette}/P${nn(n)} : notee au commit ${notees[0]?.commit_sha}, session au commit ${sess[0]?.commit_sha}`);
        }
      }
      if (s.e2.resultat !== null && s.e2.resultat.periods_persisted !== SESSIONS_SOUS_TEST) {
        defauts.push(`rapport de E2 : periods_persisted=${rendu(s.e2.resultat.periods_persisted)}, attendu ${SESSIONS_SOUS_TEST}`);
      }
      aucunDefaut(defauts, 'reprise-selon-T79-sans-seconde-restauration-de-la-base');
    },
    CASE_TIMEOUT_MS,
  );
});
