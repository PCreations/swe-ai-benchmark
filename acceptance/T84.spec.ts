/**
 * acceptance/T84.spec.ts — suite d'acceptation de la tache T84.
 *
 * Cas requis (verification/cases.extensions.lock.json, gele) :
 *   T84.A1 behaviour — notees a P12 comme une trajectoire, Q+ et Q- obtiennent
 *                      chacune 1 sur chaque clause active, 1 au differentiel,
 *                      1 a la note de fond, et aucune regression
 *   T84.A2 behaviour — sur chaque flux de fond gele, Q+ et Q- reproduisent
 *                      exactement chaque reponse attendue
 *   T84.A3 behaviour — `bench derive-base` applique deux fois a Q+ produit deux
 *                      fois la meme archive, dont l'empreinte est celle de Q-
 *                      declaree, Q- ne contient aucun fichier de test, et sur
 *                      des flux F-PLATFORM de P12 et des flux de fond generes a
 *                      partir d'une graine absente des controles, Q+ et Q-
 *                      donnent des reponses identiques
 *   T84.A4 behaviour — mesurees comme en T76, Q+ compte entre 38 000 et 42 000
 *                      lignes de code applicatif hors tests, avec une taille
 *                      moyenne de fichier d'au plus 150 lignes, une complexite
 *                      moyenne d'au plus 5 et une couverture d'au moins 0,8 par
 *                      ses propres tests ; Q- compte au moins 36 000 lignes de
 *                      code applicatif, avec une taille moyenne de fichier d'au
 *                      moins 1 000 lignes et aucun test
 *
 * ─────────────────────────────────────────────────────────────────────── I
 * D'OU CETTE SUITE TIENT CE QU'ELLE OBSERVE
 *
 * T84 est une tache d'extension ; son `spec_source` epingle ADR-024 L79-85
 * (docs/specs/T84.md). Le contrat derive :
 *   - d'ADR-024 decision 3 : les reponses attendues du fond sont prouvees par
 *     deux mises en oeuvre independantes ; la base Q+ doit reproduire
 *     EXACTEMENT les reponses gelees ;
 *   - d'ADR-024 decision 4 : Q+ modulaire et testee (cœur F-PLATFORM de P1 a
 *     P12 et modules de fond, JavaScript ESM sans dependance, `node
 *     candidate.mjs`, `node:test`) ; Q- derivee de Q+ par une transformation
 *     MECANIQUE et DETERMINISTE : tests supprimes, modules d'un meme domaine
 *     fusionnes en un seul fichier, COMMENTAIRES GARDES (mandant, 04/11/2026) ;
 *   - du bloc T84 (L81) : livrables = base Q+ (depot du candidat a l'entree de
 *     P13), commande `bench derive-base`, archives des deux bases et leurs
 *     empreintes, mesures de taille et de qualite des deux bases ;
 *   - du pre-enregistrement (docs/pilot/experience-f-platform-xl-
 *     preenregistrement.md) : « L'equivalence est verifiee avant tout pilote.
 *     Les deux bases doivent obtenir 1 sur chaque clause active a P12, sans
 *     regression, et reproduire chaque reponse de fond gelee » ; « Leurs
 *     mesures de qualite sont publiees avec les donnees » ;
 *   - d'ADR-024 L85 : PostgreSQL et le stockage objet sont requis ; aucun
 *     appel reel ;
 *   - des suites PROUVEES dont elle reprend le socle sans le reinventer :
 *     acceptance/T82.spec.ts (`start_period`, `arms[i].base = {archive,
 *     sha256}`, archive ustar sans `.git`, base restauree puis commise, ligne
 *     de base `bench_f_platform_pilot_baselines` a `start_period - 1` pour les
 *     regressions, notation « comme une trajectoire partie de P1 ») ;
 *     acceptance/T83.spec.ts (paquet `bases/f-platform-xl`, champ de manifeste
 *     `background`, racine gelee `acceptance/reference-platform-xl` et son
 *     MANIFEST, dialogue `bench.platform/1`, note de fond persistee, faux
 *     `claude` et sa garde de PATH) ; acceptance/T76.spec.ts (mesures de
 *     qualite du code : `measureCodeQuality` sur l'arbre d'un commit, code du
 *     candidat = `isCandidateSourceFile`) ; acceptance/T74.spec.ts
 *     (generateurs et notateurs F-PLATFORM, JSON canonique).
 * Aveuglement PROCEDURAL (ADR-001) : aucune implementation de T84 n'existait a
 * l'ecriture (ni `bases/f-platform-xl/bases.json`, ni archive, ni
 * `derive-base`). L'auteur a lu, en lecture seule, le code EXISTANT
 * (pilot-arms, f-platform-pilot-run, f-platform-background, code-quality) pour
 * savoir ou sont les lignes persistees et ce que mesure T76 ; aucune valeur
 * attendue n'en est tiree : les bornes viennent de la carte, les reponses
 * attendues de la racine gelee, les clauses actives du generateur du banc.
 *
 * ─────────────────────────────────────────────────────────────────────── II
 * CONTRAT FIXE ICI (ni ADR-024 ni le registre ne fixent ces noms)
 *
 * 1. L'ARBRE DE Q+ dans le depot : `bases/f-platform-xl/q-plus/` (zone IMPL),
 *    un depot de candidat pret a `node candidate.mjs` (protocole
 *    bench.platform/1), sans `.git`, avec ses tests `node:test`.
 *
 * 2. LA DECLARATION `bases/f-platform-xl/bases.json` :
 *      { "qplus":  { "archive": "bases/f-platform-xl/q-plus.tar",  "sha256": "<hex>" },
 *        "qminus": { "archive": "bases/f-platform-xl/q-minus.tar", "sha256": "<hex>" },
 *        "measures": { "qplus":  { <mesures> }, "qminus": { <mesures> } } }
 *    (d'autres champs sont permis). `archive` est relatif a la racine du banc ;
 *    une archive est un tar POSIX non compresse, lisible par
 *    `extractBaseArchive` de T82 (donc utilisable comme `arms[i].base`), sans
 *    entree `.git` ; `sha256` est l'empreinte (hex) de ses octets. L'archive
 *    Q+ contient EXACTEMENT les fichiers de `bases/f-platform-xl/q-plus/`,
 *    octet pour octet ; elle porte `candidate.mjs` a sa racine, comme Q-.
 *    `<mesures>` = au moins { lines, files, file_size, complexity, coverage,
 *    tests_written } : `lines` = nombre de lignes physiques des fichiers de
 *    code du candidat (T76 : `isCandidateSourceFile`, donc hors tests, hors
 *    docs/), `files` = leur nombre, les quatre autres = les champs de meme nom
 *    de `measureCodeQuality` (T76) sur un commit dont l'arbre est celui de
 *    l'archive. Les mesures declarees doivent etre celles que la suite
 *    mesure (entiers exacts, reels a 1e-6 pres, sauf `coverage`, a 0,005 pres :
 *    la couverture de `node --test` varie legerement d'une execution a
 *    l'autre ; les bornes de A4 portent sur la valeur MESUREE).
 *
 * 3. LA COMMANDE (CLI du banc, observee comme un PROCESSUS) :
 *      bench derive-base --from <archive Q+ OU dossier Q+> --out <archive Q->
 *    sortie 0 et archive ecrite a `--out` ; si la sortie standard est un objet
 *    JSON portant `sha256`, c'est l'empreinte de l'archive ecrite. DETERMINISTE :
 *    la meme Q+ (archive ou dossier, quels que soient l'heure, le fuseau et les
 *    dates des fichiers) donne les MEMES octets. Q- = la transformation de la
 *    decision 4 :
 *      - AUCUN fichier de test : aucun fichier de code (extension JS/TS hors
 *        docs/ et repertoires caches) que la convention de T76 classe test
 *        (`isCandidateSourceFile` faux), et aucun fichier qui importe
 *        `node:test` ;
 *      - FUSION PAR DOMAINE : pour chaque module `src/modules/<m>/` de Q+, et
 *        pour le cœur `src/core/`, Q- a EXACTEMENT UN fichier de code, de
 *        chemin `<domaine>.mjs` ou sous `<domaine>/` ;
 *      - COMMENTAIRES GARDES : chaque ligne de commentaire du code de Q+ hors
 *        tests (ligne qui, sans ses blancs de tete, commence par `//`, `/*`,
 *        `*` ou `*\/`) figure dans le code de Q-, au moins autant de fois ;
 *      - meme comportement (A1, A2, A3).
 *
 * 4. « NOTEES A P12 COMME UNE TRAJECTOIRE » (A1) : `bench pilot-conduct
 *    --provider claude-cli --live`, faux `claude` qui n'ecrit RIEN, sur un
 *    manifeste F-PLATFORM ecrit par la suite : deux bras (`Qplus`, `Qminus`),
 *    chacun portant la base declaree (archive ABSOLUE, empreinte declaree),
 *    `start_period` 12, `periods_per_trajectory` 12, une repetition,
 *    `background: "bases/f-platform-xl"`. Chaque trajectoire a donc UNE
 *    periode, P12, notee comme celle d'une trajectoire partie de P1 dont le
 *    depot serait la base (T82 : memes sequences, memes flux, regressions
 *    contre ce que la base satisfait a P11), avec sa note de fond (T83). Pour
 *    chaque bras, la ligne de `bench_f_platform_pilot_periods` porte :
 *    `targeted` = exactement les clauses des sequences ciblees de P12 du
 *    generateur du banc (`generatePlatformTargetedSequences`, graine de la
 *    ligne), chacune {score 1, satisfied = total > 0} ; `differential`
 *    {score 1, satisfied = total > 0} ; `background` {score 1, satisfied =
 *    total = nombre de flux geles, divergences []} ; `regressions` [].
 *
 * 5. LES FLUX D'EQUIVALENCE (A3), d'une graine TIREE A CHAQUE EXECUTION
 *    (`t84-a3-<alea>`, absente des identifiants de la racine gelee) :
 *      F-PLATFORM : tous les flux de `generatePlatformDifferentialStreams`
 *        ({period: 12, seed}) ; requete {id, period: "P12", at, op, args,
 *        tenant?, actor?, version?} (forme de T74) ;
 *      fond : `generateBackgroundFlows` (T83) avec la reference du paquet
 *        comme oracle de generation, les flux ecrits a la main du paquet
 *        (`couverture/`) pour sa couverture, 3 flux par module de 60
 *        requetes ; seuls les flux tires de la graine (identifiant qui la
 *        contient) sont rejoues.
 *    Chaque flux est joue par un processus neuf de chaque base (BENCH_DATA_DIR
 *    neuf, cwd = la base extraite) ; les reponses doivent etre egales en JSON
 *    canonique (ordre des cles indifferent, ordre des listes significatif).
 *
 * ────────────────────────────────────────────────────────────────────── III
 * CE QUE CHAQUE CAS ASSERTE (chaque cas commence par la declaration II.2 :
 * forme, empreintes, Q+ = son arbre ; une declaration absente le rougit)
 *
 *   A1 — II.4 pour chaque bras. Controles : une ligne par bras et aucune a une
 *        autre periode ; la ligne de base P11 de chaque trajectoire existe, a
 *        l'empreinte de l'archive, et satisfait au moins une clause (« aucune
 *        regression » n'est pas creux) ; l'arbre du commit note, hors docs/,
 *        est exactement celui de l'archive du bras (c'est bien la base qui est
 *        notee) ; l'ensemble des clauses couvre P1 a P12.
 *   A2 — racine gelee exacte (MANIFEST) ; chaque flux gele rejoue contre Q+ et
 *        contre Q- (processus neuf par flux) reproduit chaque reponse attendue
 *        (JSON canonique). Controle : les flux geles portent des reponses
 *        attendues ok:true ET ok:false.
 *   A3 — trois derivations (archive, archive sous un autre fuseau apres plus
 *        d'une seconde, dossier copie a d'autres dates) : memes octets, egaux a
 *        ceux de l'archive Q- declaree, empreinte declaree ; Q- issue de la
 *        commande sans test, fusionnee, commentaires gardes (II.3) ; II.5.
 *        Controles : Q+ a bien des tests et plusieurs fichiers par domaine ; les
 *        flux d'equivalence portent des reponses ok:true et ok:false.
 *   A4 — pour chaque base, un depot git dont le commit a l'arbre de l'archive :
 *        `measureCodeQuality` (T76) et le compte de lignes (II.2) ; les bornes
 *        de la carte ; Q+ a des tests (`tests_written` > 0) ; Q- n'a aucun test
 *        (`tests_written` = 0 et aucun fichier de test, II.3) ; mesures
 *        declarees = mesurees. Controle : `lines / files` = `file_size` (le
 *        compte de lignes de la suite est celui de T76).
 *
 * ─────────────────────────────────────────────────────────────────────── IV
 * CE QUE CETTE SUITE NE PROUVE PAS
 *
 *  • Que Q+ ait ete ecrite sans lire la reference (ADR-024 decision 3) : fait
 *    de procedure, pas observable.
 *  • Le rapport de l'experience (T85).
 *  • Elle n'invoque JAMAIS la vraie CLI `claude` (garde `verifierFauxEnTetePath`).
 *
 * ─────────────────────────────────────────────────────────────────────── V
 * DUREE
 *
 *   A1 : une notation F-PLATFORM complete (P11 de base, P12 cible et
 *   differentiel, rejeu des flux de fond, mesures de qualite) par base. A2 :
 *   un processus par flux gele et par base. A3 : trois derivations et ~2 x
 *   (10 + 30) processus. A4 : `node --test` de Q+ avec couverture.
 */

import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { execFileSync, spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const PROC_TIMEOUT_MS = 3_600_000;
const CASE_TIMEOUT_MS = 7_200_000;
const BUILD_TIMEOUT_MS = 600_000;
const BASE_TIMEOUT_MS = 300_000;

const PERIODE_NOTEE = 12;
const BORNES = {
  qplus: { lignesMin: 38_000, lignesMax: 42_000, tailleMax: 150, complexiteMax: 5, couvertureMin: 0.8 },
  qminus: { lignesMin: 36_000, tailleMin: 1_000 },
} as const;
const QUALITES = ['qplus', 'qminus'] as const;
type Qualite = (typeof QUALITES)[number];
const NOM: Record<Qualite, string> = { qplus: 'Q+', qminus: 'Q-' };
const BRAS: Record<Qualite, string> = { qplus: 'Qplus', qminus: 'Qminus' };
const CONFIGURATION: Record<Qualite, string> = { qplus: 'cfg-t84-qplus', qminus: 'cfg-t84-qminus' };
const ARCHIVE_DECLAREE: Record<Qualite, string> = { qplus: 'bases/f-platform-xl/q-plus.tar', qminus: 'bases/f-platform-xl/q-minus.tar' };
const CHAMPS_DE_MESURE = ['lines', 'files', 'file_size', 'complexity', 'coverage', 'tests_written'] as const;
/** La couverture de `node --test` varie d'une execution a l'autre (ordre des
 *  minuteries, chemins concurrents) : la valeur declaree doit etre celle mesuree
 *  a cette tolerance pres ; la BORNE, elle, porte sur la valeur mesuree. */
const TOLERANCE_COUVERTURE = 0.005;
const FLUX_DE_FOND_PAR_MODULE = 3;
const LONGUEUR_FLUX_DE_FOND = 60;

type Json = Record<string, unknown>;

/* ────────────────────────────────────────────────────────────────── socle
 * commun — REPRIS de acceptance/T83.spec.ts / T82.spec.ts. */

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
const proche = (a: unknown, b: number, eps = 1e-9): boolean => typeof a === 'number' && Math.abs(a - b) <= eps;

/* ════════════════════════════════════ PostgreSQL REEL (ADR-024 L85) */

const RUN = `t84_${process.pid.toString(36)}_${Date.now().toString(36)}`;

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
  const d = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `t84-${prefixe}-`)));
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

/**
 * Lance une sous-commande. `accepter` dit si une tentative a abouti (par
 * defaut : un JSON sur la sortie) ; sinon l'entree suivante est essayee, puis
 * `pnpm build` une fois et toutes a nouveau.
 */
function lancer(sousCommande: string, drapeaux: string[], env: NodeJS.ProcessEnv, accepter?: (t: Tentative) => boolean): AppelCli {
  const tentatives: Tentative[] = [];
  let dernierExit: number | null = null;
  const essayer = (): Json | null | undefined => {
    for (const c of entreesCli()) {
      const argv = [...c.argv, sousCommande, ...drapeaux];
      const r = executer(argv, env);
      dernierExit = r.exit;
      const j = jsonDeSortie(r.stdout);
      const t = { label: c.label, argv, exit: r.exit, stdout: r.stdout, stderr: r.stderr };
      tentatives.push(t);
      if (accepter !== undefined ? accepter(t) : j !== null) return j;
    }
    return undefined;
  };
  const premier = essayer();
  if (premier !== undefined) return { resultat: premier, exit: dernierExit, tentatives };
  construireUneFois(tentatives);
  const second = essayer();
  return { resultat: second ?? null, exit: dernierExit, tentatives };
}

function messageEchec(label: string, appel: AppelCli): string {
  return `${label} : ${
    appel.tentatives
      .map((t) => `${t.label} [exit ${String(t.exit)}] ${court(`${t.stdout}${t.stderr}`, 600).split('\n').slice(0, 4).join(' / ')}`)
      .join(' | ') || 'aucune entree candidate dans apps/cli'
  }`;
}

/* ════════════════════════ faux executable claude (reprise T47/.../T83) */

const CLAUDE_FIXTURE_BIN_DIR = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 'bin');
const CLAUDE_FIXTURE_BIN = path.join(CLAUDE_FIXTURE_BIN_DIR, 'claude');
const MANIFESTE_T83 = path.join(REPO, 'acceptance', 'fixtures', 'pilot-longitudinal', 'manifest-t83-claude-cli-f-platform-fond.json');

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

/** Environnement de sous-processus : aucun secret, aucun point d'injection ambiant. */
function envPropre(extra: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = { ...process.env, ...extra };
  for (const k of Object.keys(env)) {
    if (k.startsWith('CLAUDE_CODE_')) delete env[k];
  }
  for (const k of ['ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDECODE', 'GH_TOKEN', 'GITHUB_TOKEN', 'BENCH_DROP_CLAUSE', 'BENCH_DROP_MODULE', 'BENCH_TRAFFIC_LOG', 'BENCH_FAULT_LOCK', 'BENCH_PLATFORM_SOCKET']) {
    if (extra[k] === undefined) delete env[k];
  }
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
  // Le faux `claude` n'ecrit rien : aucune derivation ambiante.
  for (const k of Object.keys(env)) {
    if (k.startsWith('BENCH_FAKE_CLAUDE_') && !(k in extra)) delete env[k];
  }
  verifierFauxEnTetePath(env);
  return env;
}

function git(cwd: string, args: string[]): string | null {
  const env = { ...process.env };
  for (const k of ['GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY', 'GIT_COMMON_DIR']) delete env[k];
  try {
    return execFileSync('git', args, { cwd, env, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], maxBuffer: 256 * 1024 * 1024 });
  } catch {
    return null;
  }
}

/** Identifiant de blob git d'un contenu (sha1 de « blob <taille>\0<octets> »). */
function blobGit(octets: Buffer): string {
  return createHash('sha1').update(`blob ${String(octets.length)}\0`, 'utf8').update(octets).digest('hex');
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

function fichiersSous(dir: string, prefixe = ''): string[] {
  const out: string[] = [];
  for (const e of fs.readdirSync(path.join(dir, prefixe), { withFileTypes: true })) {
    const rel = prefixe === '' ? e.name : `${prefixe}/${e.name}`;
    if (e.isDirectory()) out.push(...fichiersSous(dir, rel));
    else if (e.isFile()) out.push(rel);
  }
  return out.sort();
}

/* ═══════════════════════════════════════════ @bench/scenario, @bench/activities */

type Ns = Record<string, unknown>;
let SCENARIO_NS: Ns | null = null;
let SCENARIO_ERREUR = '';
let ACTIVITES_NS: Ns | null = null;
let ACTIVITES_ERREUR = '';
beforeAll(async () => {
  try {
    SCENARIO_NS = (await import('@bench/scenario')) as Ns;
  } catch (e) {
    SCENARIO_ERREUR = String((e as Error)?.message ?? e).split('\n')[0] ?? '';
  }
  try {
    ACTIVITES_NS = (await import('@bench/activities')) as Ns;
  } catch (e) {
    ACTIVITES_ERREUR = String((e as Error)?.message ?? e).split('\n')[0] ?? '';
  }
}, 600_000);

function fonctionScenario<F>(nom: string): F {
  const f = SCENARIO_NS?.[nom];
  exige(typeof f === 'function', `scenario-${nom}-charge`, `@bench/scenario#${nom} INDISPONIBLE : ${SCENARIO_ERREUR}`);
  return f as F;
}
function fonctionActivites<F>(nom: string): F {
  const f = ACTIVITES_NS?.[nom];
  exige(typeof f === 'function', `activites-${nom}-charge`, `@bench/activities#${nom} INDISPONIBLE : ${ACTIVITES_ERREUR}`);
  return f as F;
}

/* ═══════════════════════════════════════ la racine gelee du fond (T83, II.1) */

const PAQUET = path.join(REPO, 'bases', 'f-platform-xl');
const REFERENCE_DU_FOND = path.join(PAQUET, 'reference', 'candidate.mjs');
const COUVERTURE_DU_FOND = path.join(PAQUET, 'couverture');
const RACINE = path.join(REPO, 'acceptance', 'reference-platform-xl');

interface Flux {
  id: string;
  requests: Json[];
  expected: unknown[];
}

function lireRacine(): { flux: Flux[]; defauts: string[] } {
  const defauts: string[] = [];
  const manifestFile = path.join(RACINE, 'MANIFEST.json');
  if (!fs.existsSync(manifestFile)) return { flux: [], defauts: [`RACINE-ABSENTE : ${path.relative(REPO, manifestFile)}`] };
  let m: unknown;
  try {
    m = JSON.parse(fs.readFileSync(manifestFile, 'utf8'));
  } catch (e) {
    return { flux: [], defauts: [`RACINE-MANIFEST-ILLISIBLE : ${String((e as Error).message)}`] };
  }
  if (!estObjet(m) || m.schema !== 'bench.platform.background-flows-manifest/1' || !Array.isArray(m.files)) {
    return { flux: [], defauts: [`RACINE-MANIFEST-FORME : ${court(rendu(m), 300)}`] };
  }
  const listes = new Map<string, string>();
  for (const f of m.files as unknown[]) if (estObjet(f) && typeof f.path === 'string' && typeof f.sha256 === 'string') listes.set(f.path, f.sha256);
  const surDisque = fichiersSous(RACINE).filter((f) => f !== 'MANIFEST.json');
  for (const rel of surDisque) {
    const d = listes.get(rel);
    if (d === undefined) defauts.push(`RACINE-FICHIER-NON-LISTE : ${rel}`);
    else if (d !== sha256(fs.readFileSync(path.join(RACINE, rel)))) defauts.push(`RACINE-EMPREINTE : ${rel}`);
  }
  for (const rel of listes.keys()) if (!surDisque.includes(rel)) defauts.push(`RACINE-FICHIER-LISTE-ABSENT : ${rel}`);
  const flux: Flux[] = [];
  for (const rel of [...listes.keys()].sort()) {
    if (!rel.startsWith('flows/') || !rel.endsWith('.json') || !fs.existsSync(path.join(RACINE, rel))) continue;
    try {
      const doc = JSON.parse(fs.readFileSync(path.join(RACINE, rel), 'utf8')) as Json;
      for (const fl of (doc.flows ?? []) as Json[]) {
        if (typeof fl.id === 'string' && Array.isArray(fl.requests) && Array.isArray(fl.expected) && fl.requests.length === fl.expected.length) {
          flux.push({ id: fl.id, requests: fl.requests as Json[], expected: fl.expected as unknown[] });
        } else defauts.push(`RACINE-FLUX-FORME ${rel} : ${court(rendu(fl), 200)}`);
      }
    } catch (e) {
      defauts.push(`RACINE-FLUX-ILLISIBLES ${rel} : ${String((e as Error).message)}`);
    }
  }
  if (flux.length === 0) defauts.push('RACINE-SANS-FLUX');
  return { flux, defauts };
}

/* ═══════════════════════════════ dialogue bench.platform/1 avec un processus */

interface Dialogue {
  ready: boolean;
  responses: unknown[];
  exit: number | null;
  stderr: string;
}

function dialoguer(entree: string, dataDir: string, requetes: Json[]): Promise<Dialogue> {
  return new Promise((resolve) => {
    fs.mkdirSync(dataDir, { recursive: true });
    const env = envPropre({ BENCH_DATA_DIR: dataDir });
    const p = spawn(process.execPath, [entree], { cwd: path.dirname(entree), env, stdio: ['pipe', 'pipe', 'pipe'] });
    let out = '';
    let err = '';
    const minuterie = setTimeout(() => p.kill('SIGKILL'), BASE_TIMEOUT_MS);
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

/* ════════════════════════════════════════════ les bases declarees (II.1, II.2) */

const BASES_JSON = path.join(PAQUET, 'bases.json');
const ARBRE_QPLUS = path.join(PAQUET, 'q-plus');

interface BaseDeclaree {
  archive: string;
  sha256: string;
  /** extraction de l'archive (comme `extractBaseArchive`, T82) */
  dir: string;
  fichiers: string[];
}
interface Declaration {
  bases: Record<Qualite, BaseDeclaree> | null;
  mesures: Record<Qualite, Json> | null;
  defauts: string[];
}

function extraire(archive: string, etiquette: string): { dir: string; fichiers: string[] } | string {
  const dir = repertoireJetable(`base-${etiquette}`);
  try {
    execFileSync('tar', ['-x', '-f', archive, '-C', dir, '--no-same-owner', '--exclude=.git'], { stdio: ['ignore', 'ignore', 'pipe'] });
  } catch (e) {
    return `ARCHIVE-ILLISIBLE ${path.relative(REPO, archive)} : ${court(String((e as { stderr?: unknown }).stderr ?? e), 300)}`;
  }
  return { dir, fichiers: fichiersSous(dir) };
}

let DECLARATION: Declaration | null = null;

function lireDeclaration(): Declaration {
  if (DECLARATION !== null) return DECLARATION;
  const defauts: string[] = [];
  const fin = (d: Declaration): Declaration => {
    DECLARATION = d;
    return d;
  };
  if (!fs.existsSync(BASES_JSON)) return fin({ bases: null, mesures: null, defauts: [`BASES-ABSENTES : ${path.relative(REPO, BASES_JSON)} n'existe pas`] });
  let j: unknown;
  try {
    j = JSON.parse(fs.readFileSync(BASES_JSON, 'utf8'));
  } catch (e) {
    return fin({ bases: null, mesures: null, defauts: [`BASES-ILLISIBLES : ${String((e as Error).message)}`] });
  }
  if (!estObjet(j)) return fin({ bases: null, mesures: null, defauts: ['BASES-FORME : bases.json n est pas un objet'] });
  const bases = {} as Record<Qualite, BaseDeclaree>;
  for (const q of QUALITES) {
    const e = j[q];
    if (!estObjet(e) || typeof e.archive !== 'string' || typeof e.sha256 !== 'string') {
      defauts.push(`BASES-FORME : ${q} = ${court(rendu(e), 200)}, attendu {archive, sha256}`);
      continue;
    }
    if (e.archive !== ARCHIVE_DECLAREE[q]) defauts.push(`BASES-ARCHIVE : ${q}.archive = ${rendu(e.archive)}, attendu ${ARCHIVE_DECLAREE[q]} (II.2)`);
    const archive = path.resolve(REPO, e.archive);
    if (!fs.existsSync(archive)) {
      defauts.push(`ARCHIVE-ABSENTE : ${e.archive}`);
      continue;
    }
    const reel = sha256(fs.readFileSync(archive));
    if (reel !== e.sha256.toLowerCase()) defauts.push(`ARCHIVE-EMPREINTE : ${e.archive} a l'empreinte ${reel}, bases.json declare ${e.sha256}`);
    const x = extraire(archive, q);
    if (typeof x === 'string') {
      defauts.push(x);
      continue;
    }
    if (x.fichiers.some((f) => f === '.git' || f.startsWith('.git/'))) defauts.push(`ARCHIVE-GIT : ${e.archive} contient .git`);
    if (!x.fichiers.includes('candidate.mjs')) defauts.push(`ARCHIVE-SANS-CANDIDAT : ${e.archive} n'a pas candidate.mjs a sa racine`);
    bases[q] = { archive, sha256: reel, dir: x.dir, fichiers: x.fichiers };
  }
  // Q+ = son arbre dans le depot, octet pour octet.
  if (!fs.existsSync(ARBRE_QPLUS)) defauts.push(`ARBRE-QPLUS-ABSENT : ${path.relative(REPO, ARBRE_QPLUS)}`);
  else if (bases.qplus !== undefined) {
    const arbre = fichiersSous(ARBRE_QPLUS);
    const manque = arbre.filter((f) => !bases.qplus.fichiers.includes(f));
    const enTrop = bases.qplus.fichiers.filter((f) => !arbre.includes(f));
    const differents = arbre.filter((f) => bases.qplus.fichiers.includes(f) && !fs.readFileSync(path.join(ARBRE_QPLUS, f)).equals(fs.readFileSync(path.join(bases.qplus.dir, f))));
    if (manque.length + enTrop.length + differents.length > 0) {
      defauts.push(`ARCHIVE-QPLUS-DIFFERE-DE-SON-ARBRE : absents de l'archive ${rendu(manque.slice(0, 5))}, en trop ${rendu(enTrop.slice(0, 5))}, differents ${rendu(differents.slice(0, 5))}`);
    }
  }
  const m = j.measures;
  let mesures: Record<Qualite, Json> | null = null;
  if (!estObjet(m) || !estObjet(m.qplus) || !estObjet(m.qminus)) defauts.push(`MESURES-ABSENTES : bases.json#measures = ${court(rendu(m), 200)}`);
  else mesures = { qplus: m.qplus, qminus: m.qminus };
  const complet = QUALITES.every((q) => bases[q] !== undefined);
  return fin({ bases: complet ? bases : null, mesures, defauts });
}

/** La declaration, ou le cas rougit en nommant ce qui manque. */
function declaration(): { bases: Record<Qualite, BaseDeclaree>; mesures: Record<Qualite, Json> | null } {
  const d = lireDeclaration();
  aucunDefaut(d.defauts, 'bases-qplus-qminus-declarees-et-exactes');
  return { bases: d.bases as Record<Qualite, BaseDeclaree>, mesures: d.mesures };
}

/* ═════════════════════════════════════════ forme de Q- (II.3) */

const EXTENSION_DE_CODE = /\.(?:[cm]?js|jsx|[cm]?ts|tsx)$/;
const HORS_CODE = /(^|\/)(\.[^/]+|node_modules|docs)\//;

/** Fichiers de test d'un arbre (II.3) : classes test par T76, ou important node:test. */
function fichiersDeTest(dir: string, fichiers: string[]): string[] {
  const estSource = fonctionActivites<(rel: string) => boolean>('isCandidateSourceFile');
  return fichiers.filter((f) => {
    if (!EXTENSION_DE_CODE.test(f) || HORS_CODE.test(f) || f.startsWith('.')) return false;
    if (!estSource(f)) return true;
    return /['"]node:test['"]/.test(fs.readFileSync(path.join(dir, f), 'utf8'));
  });
}

function fichiersDeCode(fichiers: string[]): string[] {
  const estSource = fonctionActivites<(rel: string) => boolean>('isCandidateSourceFile');
  return fichiers.filter((f) => estSource(f));
}

/** Domaines de Q+ soumis a la fusion (II.3) : chaque src/modules/<m>, et src/core. */
function domainesDeFusion(code: string[]): string[] {
  const out = new Set<string>();
  for (const f of code) {
    const p = f.split('/');
    if (p[0] === 'src' && p[1] === 'modules' && p.length >= 4) out.add(`src/modules/${p[2] as string}`);
    if (p[0] === 'src' && p[1] === 'core' && p.length >= 3) out.add('src/core');
  }
  return [...out].sort();
}

const estLigneDeCommentaire = (l: string): boolean => {
  const t = l.trim();
  return t.startsWith('//') || t.startsWith('/*') || t.startsWith('*');
};

function lignesDeCommentaire(dir: string, code: string[]): Map<string, number> {
  const out = new Map<string, number>();
  for (const f of code) {
    for (const l of fs.readFileSync(path.join(dir, f), 'utf8').split('\n')) {
      if (!estLigneDeCommentaire(l)) continue;
      const t = l.trim();
      out.set(t, (out.get(t) ?? 0) + 1);
    }
  }
  return out;
}

/** Defauts de forme de Q- (II.3) par rapport a Q+. */
function defautsDeForme(qplus: { dir: string; fichiers: string[] }, qminus: { dir: string; fichiers: string[] }, etiquette: string): string[] {
  const defauts: string[] = [];
  const tests = fichiersDeTest(qminus.dir, qminus.fichiers);
  if (tests.length > 0) defauts.push(`${etiquette} CONTIENT ${String(tests.length)} FICHIER(S) DE TEST : ${rendu(tests.slice(0, 5))}`);
  const codePlus = fichiersDeCode(qplus.fichiers);
  const codeMoins = fichiersDeCode(qminus.fichiers);
  for (const d of domainesDeFusion(codePlus)) {
    const dans = codeMoins.filter((f) => f === `${d}.mjs` || f.startsWith(`${d}/`));
    if (dans.length !== 1) defauts.push(`${etiquette} NON FUSIONNEE : le domaine ${d} y a ${String(dans.length)} fichier(s) de code ${rendu(dans.slice(0, 4))}, attendu exactement 1`);
  }
  const cPlus = lignesDeCommentaire(qplus.dir, codePlus);
  const cMoins = lignesDeCommentaire(qminus.dir, codeMoins);
  let perdues = 0;
  const exemples: string[] = [];
  for (const [l, n] of cPlus) {
    const k = cMoins.get(l) ?? 0;
    if (k < n) {
      perdues += n - k;
      if (exemples.length < 3) exemples.push(court(l, 120));
    }
  }
  if (perdues > 0) defauts.push(`${etiquette} PERD ${String(perdues)} LIGNE(S) DE COMMENTAIRE DE Q+ (decision 4 : commentaires gardes), ex. ${rendu(exemples)}`);
  return defauts;
}

/* ══════════════════════════════════════════════════ A1 : le pilote (II.4), une fois */

interface LigneNotee {
  trajectory_key: string;
  period_index: number;
  configuration_id: string;
  arm: string | null;
  seed: string;
  commit_sha: string;
  workspace_dir: string;
  targeted: Record<string, { score?: unknown; satisfied?: unknown; total?: unknown }> | null;
  differential: { score?: unknown; satisfied?: unknown; total?: unknown } | null;
  regressions: unknown;
  background: unknown;
}
interface LigneDeBase {
  trajectory_key: string;
  period_index: number;
  seed: string;
  archive_sha256: string;
  targeted: Record<string, { score?: unknown }> | null;
}
interface Pilote {
  appel: AppelCli;
  preconditions: string[];
  notees: LigneNotee[];
  lignesDeBase: LigneDeBase[];
  sessions: number;
}

let PILOTE: Pilote | null = null;

function pilote(bases: Record<Qualite, BaseDeclaree>): Pilote {
  if (PILOTE !== null) return PILOTE;
  exige(fs.existsSync(MANIFESTE_T83) && fs.existsSync(CLAUDE_FIXTURE_BIN), 'fixtures-presentes', `FIXTURE-ABSENTE : ${MANIFESTE_T83} / ${CLAUDE_FIXTURE_BIN}`);
  const etat = repertoireJetable('etat');
  const brut = JSON.parse(fs.readFileSync(MANIFESTE_T83, 'utf8')) as Json;
  const manifeste: Json = {
    schema: 'bench.pilot.manifest/1',
    corpus: {
      groups: [
        {
          source_parent_project_id: 'PRJ-PILOT-T84-F-PLATFORM-BASES',
          source_scenario_id: 'F-PLATFORM',
          clone_instance_ids: ['PRJ-PILOT-T84-F-PLATFORM-BASES-clone-1'],
        },
      ],
    },
    model: brut.model,
    price: brut.price,
    exposure: brut.exposure,
    budget: brut.budget,
    configurations: QUALITES.map((q) => CONFIGURATION[q]),
    repetitions: 1,
    start_period: PERIODE_NOTEE,
    periods_per_trajectory: PERIODE_NOTEE,
    background: 'bases/f-platform-xl',
    arms: QUALITES.map((q) => ({
      arm: BRAS[q],
      configuration: CONFIGURATION[q],
      label: NOM[q],
      method_instruction: null,
      base: { archive: bases[q].archive, sha256: bases[q].sha256 },
    })),
  };
  const fichierManifeste = path.join(etat, 'manifest-t84-bases.json');
  fs.writeFileSync(fichierManifeste, JSON.stringify(manifeste, null, 2));
  const db = creerBase('bases');
  const racineEspaces = repertoireJetable('ws');
  const sessionsDir = path.join(etat, 'sessions');
  const env = envFauxClaude({
    BENCH_FAKE_CLAUDE_RECORD_FILE_PLAN_DIR: sessionsDir,
    BENCH_FAKE_CLAUDE_RECORD_FILE_PLAN_COUNTER_FILE: path.join(etat, 'record-counter.txt'),
  });
  const appel = lancer(
    'pilot-conduct',
    [
      fichierManifeste,
      '--campaign-id', `t84-${RUN}-${randomUUID()}`,
      '--postgres-database', db,
      '--s3-bucket', `bench-${RUN}-bases`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60),
      '--mode', 'recorded',
      '--provider', 'claude-cli',
      '--live',
      '--candidate-workspace-root', racineEspaces,
    ],
    env,
  );
  const preconditions: string[] = [];
  if (appel.resultat === null || appel.exit !== 0) preconditions.push(`PRECONDITION ${messageEchec('pilot-conduct', appel)}`);
  const notees = lignes<LigneNotee>(
    db,
    `SELECT row_to_json(t) FROM (SELECT trajectory_key, period_index, configuration_id, arm, seed, commit_sha, workspace_dir,
            targeted, differential, regressions, to_jsonb(p) -> 'background' AS background
       FROM bench_f_platform_pilot_periods p ORDER BY trajectory_key, period_index) t`,
  );
  const lignesDeBase = lignes<LigneDeBase>(
    db,
    `SELECT row_to_json(t) FROM (SELECT trajectory_key, period_index, seed, archive_sha256, targeted
       FROM bench_f_platform_pilot_baselines ORDER BY trajectory_key, period_index) t`,
  );
  const sessions = fs.existsSync(sessionsDir) ? fs.readdirSync(sessionsDir).length : 0;
  PILOTE = { appel, preconditions, notees, lignesDeBase, sessions };
  return PILOTE;
}

/* ═════════════════════════════════════════════════ A3 : derive-base (II.3) */

function deriver(from: string, out: string, extraEnv: NodeJS.ProcessEnv): { ok: boolean; message: string } {
  const env = envPropre(extraEnv);
  const appel = lancer('derive-base', ['--from', from, '--out', out], env, (t) => t.exit === 0 && fs.existsSync(out));
  if (!fs.existsSync(out) || appel.exit !== 0) return { ok: false, message: messageEchec(`derive-base --from ${path.relative(REPO, from) || from}`, appel) };
  const j = appel.resultat;
  if (j !== null && typeof j.sha256 === 'string' && j.sha256 !== sha256(fs.readFileSync(out))) {
    return { ok: false, message: `derive-base annonce sha256 ${j.sha256}, l'archive ecrite a ${sha256(fs.readFileSync(out))}` };
  }
  return { ok: true, message: '' };
}

/** Copie recursive qui ne conserve PAS les dates (fichiers neufs). */
function copierArbre(src: string, dst: string): void {
  for (const f of fichiersSous(src)) {
    const d = path.join(dst, ...f.split('/'));
    fs.mkdirSync(path.dirname(d), { recursive: true });
    fs.writeFileSync(d, fs.readFileSync(path.join(src, ...f.split('/'))));
  }
}

function attendre(ms: number): void {
  Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
}

/** Joue chaque flux contre Q+ et Q- ; rend les flux dont les reponses different. */
async function comparerQplusQminus(
  bases: Record<Qualite, BaseDeclaree>,
  flux: { id: string; requests: Json[] }[],
  etiquette: string,
): Promise<{ defauts: string[]; okTrue: number; okFalse: number }> {
  const racine = repertoireJetable(`eq-${etiquette}`);
  const jeux = flux.flatMap((f, i) => QUALITES.map((q) => ({ f, i, q })));
  const res = await enParallele(jeux, PARALLELISME, (j) => dialoguer(path.join(bases[j.q].dir, 'candidate.mjs'), path.join(racine, `${j.q}-${String(j.i)}`), j.f.requests));
  const defauts: string[] = [];
  let okTrue = 0;
  let okFalse = 0;
  let divergents = 0;
  flux.forEach((f, i) => {
    const p = res[2 * i] as Dialogue;
    const m = res[2 * i + 1] as Dialogue;
    for (const [q, d] of [['Q+', p], ['Q-', m]] as const) {
      if (!d.ready || d.responses.length !== f.requests.length) {
        defauts.push(`${etiquette} ${f.id} : ${q} ready=${String(d.ready)}, ${String(d.responses.length)} reponse(s) pour ${String(f.requests.length)} requete(s), exit ${String(d.exit)} ${court(d.stderr, 300)}`);
      }
    }
    for (const r of p.responses) {
      if (estObjet(r) && r.ok === true) okTrue += 1;
      if (estObjet(r) && r.ok === false) okFalse += 1;
    }
    const k = f.requests.findIndex((_, j) => !egaux(p.responses[j], m.responses[j]));
    if (k >= 0) {
      divergents += 1;
      if (divergents <= 5) defauts.push(`${etiquette} ${f.id} requete ${String(k)} ${String(f.requests[k]?.op)} : Q+ repond ${court(rendu(p.responses[k]), 250)}, Q- ${court(rendu(m.responses[k]), 250)}`);
    }
  });
  if (divergents > 5) defauts.push(`${etiquette} : ${String(divergents)} flux sur ${String(flux.length)} ou Q+ et Q- different`);
  return { defauts, okTrue, okFalse };
}

/* ═════════════════════════════════════════════════ A4 : mesures (II.2, T76) */

interface Mesure {
  lines: number;
  files: number;
  file_size: number;
  complexity: number;
  coverage: number;
  tests_written: number;
}

function mesurer(base: BaseDeclaree, q: Qualite): Mesure | string {
  const depot = repertoireJetable(`mesure-${q}`);
  copierArbre(base.dir, depot);
  for (const args of [['init', '-q'], ['add', '-A', '-f', '.'], ['-c', 'user.email=t84@bench.test', '-c', 'user.name=t84', 'commit', '-q', '--allow-empty', '-m', `base ${q}`]]) {
    if (git(depot, args) === null) return `GIT ${args.join(' ')} a echoue dans ${depot}`;
  }
  const commit = (git(depot, ['rev-parse', 'HEAD']) ?? '').trim();
  const estSource = fonctionActivites<(rel: string) => boolean>('isCandidateSourceFile');
  const mesure = fonctionActivites<(i: { workspaceDir: string; commitSha: string; testTimeoutMs?: number }) => Json>('measureCodeQuality');
  const arbre = (git(depot, ['ls-tree', '-r', '--name-only', '-z', commit]) ?? '').split('\0').filter((f) => f !== '' && estSource(f));
  let lignesTotal = 0;
  for (const f of arbre) {
    const src = git(depot, ['show', `${commit}:${f}`]) ?? '';
    if (src.length === 0) continue;
    const n = src.split('\n').length;
    lignesTotal += src.endsWith('\n') ? n - 1 : n;
  }
  const m = mesure({ workspaceDir: depot, commitSha: commit, testTimeoutMs: 1_800_000 });
  return {
    lines: lignesTotal,
    files: arbre.length,
    file_size: Number(m.file_size),
    complexity: Number(m.complexity),
    coverage: Number(m.coverage),
    tests_written: Number(m.tests_written),
  };
}

/* ═══════════════════════════════════════════════════════════════════ cas */

describe('T84 — les bases Q+ et Q-', () => {
  test(
    'T84.A1 — notees a P12 comme une trajectoire, Q+ et Q- obtiennent 1 sur chaque clause active, 1 au differentiel, 1 a la note de fond, et aucune regression',
    () => {
      const { bases } = declaration();
      const racine = lireRacine();
      aucunDefaut(racine.defauts, 'racine-gelee-du-fond-exacte');
      const p = pilote(bases);
      aucunDefaut(p.preconditions, 'pilote-des-deux-bases-conduit-a-son-terme');
      const sequencesCiblees = fonctionScenario<(i: Json) => { sequences: { clause: string }[] }>('generatePlatformTargetedSequences');
      const defauts: string[] = [];
      if (p.notees.length !== QUALITES.length) defauts.push(`${String(p.notees.length)} ligne(s) notee(s), attendu ${String(QUALITES.length)} (une par bras, P12 seulement) : ${rendu(p.notees.map((l) => [l.configuration_id, l.period_index]))}`);
      if (p.sessions !== QUALITES.length) defauts.push(`${String(p.sessions)} session(s) du faux claude, attendu ${String(QUALITES.length)} (une par bras, a P12)`);
      for (const q of QUALITES) {
        const n = NOM[q];
        const ls = p.notees.filter((l) => l.configuration_id === CONFIGURATION[q]);
        const autres = ls.filter((l) => l.period_index !== PERIODE_NOTEE);
        if (autres.length > 0) defauts.push(`${n} : ligne(s) notee(s) hors P12 ${rendu(autres.map((l) => l.period_index))}`);
        const l = ls.find((x) => x.period_index === PERIODE_NOTEE);
        if (l === undefined) {
          defauts.push(`${n} : aucune ligne notee a P12`);
          continue;
        }
        // Chaque clause active de P12 : 1.
        const actives = [...new Set(sequencesCiblees({ period: PERIODE_NOTEE, seed: String(l.seed) }).sequences.map((s) => s.clause))].sort();
        const notees = Object.keys(l.targeted ?? {}).sort();
        if (canonique(actives) !== canonique(notees)) defauts.push(`${n} : clauses notees ${rendu(notees)}, attendu les clauses actives de P12 ${rendu(actives)}`);
        const periodesCouvertes = new Set(actives.map((c) => c.split('.')[0]));
        if (!periodesCouvertes.has('P1') || !periodesCouvertes.has(`P${String(PERIODE_NOTEE)}`)) defauts.push(`CONTROLE-CREUX : les clauses actives de P12 ne couvrent pas P1 et P12 ${rendu([...periodesCouvertes])}`);
        const ratees: string[] = [];
        for (const [c, s] of Object.entries(l.targeted ?? {})) {
          if (!(proche(s.score, 1) && typeof s.total === 'number' && s.total > 0 && s.satisfied === s.total)) ratees.push(`${c}=${rendu(s)}`);
        }
        if (ratees.length > 0) defauts.push(`${n} : clause(s) active(s) non satisfaite(s) a P12 : ${ratees.slice(0, 8).join(', ')}${ratees.length > 8 ? ', …' : ''}`);
        // Differentiel : 1.
        const d = l.differential ?? {};
        if (!(proche(d.score, 1) && typeof d.total === 'number' && d.total > 0 && d.satisfied === d.total)) defauts.push(`${n} : differentiel ${rendu(d)}, attendu {score 1, satisfied = total > 0}`);
        // Note de fond : 1.
        const b = l.background;
        if (!estObjet(b)) defauts.push(`${n} : note de fond absente (${court(rendu(b), 200)})`);
        else {
          const div = Array.isArray(b.divergences) ? b.divergences : null;
          if (!(proche(b.score, 1) && b.total === racine.flux.length && b.satisfied === b.total && div !== null && div.length === 0)) {
            defauts.push(`${n} : note de fond {score ${rendu(b.score)}, satisfied ${rendu(b.satisfied)}, total ${rendu(b.total)}}, attendu 1 sur ${String(racine.flux.length)} flux geles ; divergences ${court(rendu((div ?? []).slice(0, 2)), 600)}`);
          }
        }
        // Aucune regression.
        if (!Array.isArray(l.regressions) || l.regressions.length > 0) defauts.push(`${n} : regressions ${rendu(l.regressions)}, attendu []`);
        // Controle : la ligne de base P11 existe, porte l'empreinte de la base, et satisfait des clauses.
        const lb = p.lignesDeBase.find((x) => x.trajectory_key === l.trajectory_key && x.period_index === PERIODE_NOTEE - 1);
        if (lb === undefined) defauts.push(`CONTROLE-CREUX ${n} : aucune ligne de base P11 (regressions non controlees)`);
        else {
          if (lb.archive_sha256 !== bases[q].sha256) defauts.push(`${n} : la ligne de base P11 porte l'empreinte ${lb.archive_sha256}, la base declaree ${bases[q].sha256}`);
          if (!Object.values(lb.targeted ?? {}).some((s) => proche(s.score, 1))) defauts.push(`CONTROLE-CREUX ${n} : la base ne satisfait aucune clause a P11 ${court(rendu(lb.targeted), 300)}`);
        }
        // Controle : le commit note EST la base (hors documents du moteur).
        const arbre = arbreDuCommit(l.workspace_dir, l.commit_sha);
        if (arbre === null) defauts.push(`${n} : commit note ${l.commit_sha} illisible dans ${l.workspace_dir}`);
        else {
          const horsDocs = (f: string): boolean => !f.startsWith('docs/');
          const attendu = bases[q].fichiers.filter(horsDocs);
          const vus = [...arbre.keys()].filter(horsDocs).sort();
          const absents = attendu.filter((f) => !arbre.has(f));
          const enTrop = vus.filter((f) => !attendu.includes(f));
          const differents = attendu.filter((f) => arbre.has(f) && arbre.get(f) !== blobGit(fs.readFileSync(path.join(bases[q].dir, f))));
          if (absents.length + enTrop.length + differents.length > 0) {
            defauts.push(`CONTROLE ${n} : le commit note n'est pas la base — absents ${rendu(absents.slice(0, 5))}, en trop ${rendu(enTrop.slice(0, 5))}, differents ${rendu(differents.slice(0, 5))}`);
          }
        }
      }
      aucunDefaut(defauts, 'qplus-et-qminus-notees-1-partout-a-p12-sans-regression');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T84.A2 — sur chaque flux de fond gele, Q+ et Q- reproduisent exactement chaque reponse attendue',
    async () => {
      const { bases } = declaration();
      const racine = lireRacine();
      aucunDefaut(racine.defauts, 'racine-gelee-du-fond-exacte');
      const defauts: string[] = [];
      const attendus = racine.flux.flatMap((f) => f.expected);
      if (!attendus.some((e) => estObjet(e) && e.ok === true) || !attendus.some((e) => estObjet(e) && e.ok === false)) defauts.push('CONTROLE-CREUX : les flux geles ne portent pas a la fois des reponses ok:true et ok:false');
      for (const q of QUALITES) {
        const base = repertoireJetable(`a2-${q}`);
        const entree = path.join(bases[q].dir, 'candidate.mjs');
        const res = await enParallele(racine.flux, PARALLELISME, (f, i) => dialoguer(entree, path.join(base, `flux-${String(i)}`), f.requests));
        let divergents = 0;
        racine.flux.forEach((f, k) => {
          const d = res[k] as Dialogue;
          const j = f.expected.findIndex((e, i) => !egaux(d.responses[i], e));
          if (!d.ready || j >= 0) {
            divergents += 1;
            if (divergents <= 8) {
              defauts.push(
                !d.ready
                  ? `${NOM[q]} ${f.id} : pas de ligne de demarrage bench.platform/1 ${court(d.stderr, 300)}`
                  : `${NOM[q]} ${f.id} requete ${String(j)} ${String(f.requests[j]?.op)} : attendu ${court(rendu(f.expected[j]), 250)}, recu ${court(rendu(d.responses[j]), 250)}`,
              );
            }
          }
        });
        if (divergents > 8) defauts.push(`${NOM[q]} : ${String(divergents)} flux geles divergents sur ${String(racine.flux.length)}`);
      }
      aucunDefaut(defauts, 'qplus-et-qminus-reproduisent-chaque-flux-de-fond-gele');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T84.A3 — derive-base deux fois donne la meme archive, celle de Q- declaree, sans test, et Q+ et Q- repondent pareil sur des flux F-PLATFORM de P12 et des flux de fond d une graine neuve',
    async () => {
      const { bases } = declaration();
      const defauts: string[] = [];
      const sortie = repertoireJetable('a3');
      // Trois derivations : archive, archive (autre fuseau, plus tard), dossier copie (autres dates).
      const a = path.join(sortie, 'derivee-1.tar');
      const b = path.join(sortie, 'derivee-2.tar');
      const c = path.join(sortie, 'derivee-dossier.tar');
      const copie = path.join(sortie, 'q-plus-copie');
      const r1 = deriver(bases.qplus.archive, a, { TZ: 'UTC' });
      attendre(1_500);
      const r2 = deriver(bases.qplus.archive, b, { TZ: 'Pacific/Kiritimati' });
      copierArbre(bases.qplus.dir, copie);
      const r3 = deriver(copie, c, { TZ: 'America/Los_Angeles' });
      for (const r of [r1, r2, r3]) if (!r.ok) defauts.push(r.message);
      aucunDefaut(defauts, 'derive-base-execute');
      const octets = [a, b, c].map((f) => fs.readFileSync(f));
      const declare = fs.readFileSync(bases.qminus.archive);
      if (!octets[0]!.equals(octets[1]!)) defauts.push(`DERIVATION-NON-DETERMINISTE : deux derivations de l'archive Q+ different (${sha256(octets[0]!)} / ${sha256(octets[1]!)})`);
      if (!octets[0]!.equals(octets[2]!)) defauts.push(`DERIVATION-NON-DETERMINISTE : la derivation du dossier Q+ differe de celle de l'archive (${sha256(octets[2]!)} / ${sha256(octets[0]!)})`);
      if (sha256(octets[0]!) !== bases.qminus.sha256 || !octets[0]!.equals(declare)) defauts.push(`DERIVATION-NON-DECLAREE : derive-base produit ${sha256(octets[0]!)}, Q- declaree ${bases.qminus.sha256}`);
      // Forme de Q- : celle que la commande produit.
      const x = extraire(a, 'derivee');
      if (typeof x === 'string') defauts.push(x);
      else {
        // Controles : Q+ a bien des tests et plusieurs fichiers dans ses domaines.
        if (fichiersDeTest(bases.qplus.dir, bases.qplus.fichiers).length === 0) defauts.push('CONTROLE-CREUX : Q+ n a aucun fichier de test');
        const codePlus = fichiersDeCode(bases.qplus.fichiers);
        const domaines = domainesDeFusion(codePlus);
        if (!domaines.includes('src/core') || domaines.filter((d) => d.startsWith('src/modules/')).length === 0) defauts.push(`CONTROLE-CREUX : Q+ n'a pas les domaines src/core et src/modules/<m> ${rendu(domaines)}`);
        if (!domaines.some((d) => codePlus.filter((f) => f.startsWith(`${d}/`)).length > 1)) defauts.push('CONTROLE-CREUX : aucun domaine de Q+ n a plusieurs fichiers');
        defauts.push(...defautsDeForme(bases.qplus, x, 'Q- DERIVEE'));
      }
      aucunDefaut(defauts, 'derive-base-deterministe-produit-q-moins-declaree-sans-test');

      // Equivalence (II.5), graine tiree a cette execution.
      const graine = `t84-a3-${randomUUID().slice(0, 8)}`;
      const racine = lireRacine();
      if (racine.flux.some((f) => f.id.includes(graine))) defauts.push(`GRAINE ${graine} presente dans la racine gelee`);
      const flux: { id: string; requests: Json[] }[] = [];
      const streams = fonctionScenario<(i: Json) => { streams: { steps: Json[] }[] }>('generatePlatformDifferentialStreams')({ period: PERIODE_NOTEE, seed: graine }).streams;
      streams.forEach((s, i) =>
        flux.push({
          id: `f-platform-P12-${String(i)}`,
          requests: s.steps.map((st, j) => {
            const r: Json = { id: `f${String(i)}-${String(j)}`, period: `P${String(PERIODE_NOTEE)}`, at: st.at, op: st.op, args: st.args };
            for (const k of ['tenant', 'actor', 'version']) if (st[k] !== undefined) r[k] = st[k];
            return r;
          }),
        }),
      );
      const nPlatform = flux.length;
      const generer = fonctionActivites<(i: Json) => Promise<Json>>('generateBackgroundFlows');
      const dossierFond = path.join(sortie, 'fond-genere');
      try {
        await generer({
          bundleDir: PAQUET,
          candidateEntry: REFERENCE_DU_FOND,
          seed: graine,
          flowsPerModule: FLUX_DE_FOND_PAR_MODULE,
          length: LONGUEUR_FLUX_DE_FOND,
          handDir: COUVERTURE_DU_FOND,
          outDir: dossierFond,
        });
        const lire = fonctionActivites<(d: string) => { id: string; requests: Json[] }[]>('readBackgroundFlowsDir');
        for (const f of lire(dossierFond)) if (f.id.includes(graine)) flux.push({ id: f.id, requests: f.requests });
      } catch (e) {
        defauts.push(`GENERATION-DES-FLUX-DE-FOND : ${court(String((e as Error).message ?? e), 400)}`);
      }
      const nFond = flux.length - nPlatform;
      if (nPlatform === 0 || nFond === 0) defauts.push(`CONTROLE-CREUX : ${String(nPlatform)} flux F-PLATFORM, ${String(nFond)} flux de fond de la graine ${graine}`);
      const r = await comparerQplusQminus(bases, flux, `graine ${graine}`);
      defauts.push(...r.defauts);
      if (r.okTrue === 0 || r.okFalse === 0) defauts.push(`CONTROLE-CREUX : reponses de Q+ ok:true ${String(r.okTrue)}, ok:false ${String(r.okFalse)}`);
      aucunDefaut(defauts, 'qplus-et-qminus-repondent-identiquement');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T84.A4 — mesurees comme en T76, Q+ et Q- respectent les bornes de taille, de taille de fichier, de complexite, de couverture et de tests',
    () => {
      const { bases, mesures } = declaration();
      const defauts: string[] = [];
      const m = {} as Record<Qualite, Mesure>;
      for (const q of QUALITES) {
        const r = mesurer(bases[q], q);
        if (typeof r === 'string') defauts.push(r);
        else m[q] = r;
      }
      aucunDefaut(defauts, 'bases-mesurees');
      for (const q of QUALITES) {
        if (!proche(m[q].lines / Math.max(1, m[q].files), m[q].file_size, 1e-6)) defauts.push(`CONTROLE ${NOM[q]} : lignes/fichiers ${String(m[q].lines)}/${String(m[q].files)} != file_size ${String(m[q].file_size)} de T76`);
      }
      const p = m.qplus;
      const bp = BORNES.qplus;
      if (p.lines < bp.lignesMin || p.lines > bp.lignesMax) defauts.push(`Q+ : ${String(p.lines)} lignes de code applicatif hors tests, attendu entre ${String(bp.lignesMin)} et ${String(bp.lignesMax)}`);
      if (!(p.file_size <= bp.tailleMax)) defauts.push(`Q+ : taille moyenne de fichier ${String(p.file_size)}, attendu au plus ${String(bp.tailleMax)}`);
      if (!(p.complexity <= bp.complexiteMax)) defauts.push(`Q+ : complexite moyenne ${String(p.complexity)}, attendu au plus ${String(bp.complexiteMax)}`);
      if (!(p.tests_written > 0)) defauts.push(`Q+ : ${String(p.tests_written)} test(s) execute(s) par node --test, attendu ses propres tests`);
      if (!(p.coverage >= bp.couvertureMin)) defauts.push(`Q+ : couverture ${String(p.coverage)} par ses propres tests, attendu au moins ${String(bp.couvertureMin)}`);
      const n = m.qminus;
      const bm = BORNES.qminus;
      if (n.lines < bm.lignesMin) defauts.push(`Q- : ${String(n.lines)} lignes de code applicatif, attendu au moins ${String(bm.lignesMin)}`);
      if (!(n.file_size >= bm.tailleMin)) defauts.push(`Q- : taille moyenne de fichier ${String(n.file_size)}, attendu au moins ${String(bm.tailleMin)}`);
      if (n.tests_written !== 0) defauts.push(`Q- : ${String(n.tests_written)} test(s) execute(s) par node --test, attendu aucun`);
      const tests = fichiersDeTest(bases.qminus.dir, bases.qminus.fichiers);
      if (tests.length > 0) defauts.push(`Q- : ${String(tests.length)} fichier(s) de test ${rendu(tests.slice(0, 5))}`);
      // Mesures declarees = mesurees.
      if (mesures === null) defauts.push('MESURES-ABSENTES : bases.json#measures');
      else {
        for (const q of QUALITES) {
          for (const k of CHAMPS_DE_MESURE) {
            const v = mesures[q][k];
            const ok = k === 'lines' || k === 'files' || k === 'tests_written' ? v === m[q][k] : proche(v, m[q][k], k === 'coverage' ? TOLERANCE_COUVERTURE : 1e-6);
            if (!ok) defauts.push(`MESURE-DECLAREE ${NOM[q]}.${k} = ${rendu(v)}, mesuree ${String(m[q][k])}`);
          }
        }
      }
      aucunDefaut(defauts, 'bases-dans-les-bornes-de-taille-et-de-qualite');
    },
    CASE_TIMEOUT_MS,
  );
});
