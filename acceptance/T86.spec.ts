/**
 * acceptance/T86.spec.ts — suite d'acceptation de la tache T86.
 *
 * Cas requis (verification/cases.extensions.lock.json, gele) :
 *   T86.A1 behaviour — lance par `bench pilot-conduct --provider claude-cli
 *                      --live` avec le faux executable `claude` sur F-PLATFORM,
 *                      deux bras et les periodes P1 a P3, avec un manifeste qui
 *                      declare `qa_gate` et un faux candidat qui casse une
 *                      clause a la livraison de P2 puis la repare au deuxieme
 *                      tour de correction, P2 compte exactement trois sessions
 *                      (tours 0, 1 et 2), aucune session de P3 ne demarre avant
 *                      que le controle de P2 soit vert, chaque tour est persiste
 *                      avec son numero, les clauses rouges a son entree, son
 *                      commit et ses jetons, et le meme faux candidat sans
 *                      `qa_gate` donne une seule session par periode
 *   T86.A2 behaviour — le rapport de QA remis au tour 1 nomme exactement les
 *                      clauses rouges du controle du tour 0, donne pour chacune
 *                      son texte tel que `docs/spec.md` le donne et une sequence
 *                      qui, rejouee seule par le banc contre le commit du tour
 *                      0, echoue au pas indique avec la reponse recue indiquee,
 *                      et ce rapport n'apparait dans aucun commit du depot du
 *                      candidat ni dans aucune notation
 *   T86.A3 behaviour — le prompt de chaque session de correction est le prompt
 *                      de livraison du meme bras et de la meme periode, consigne
 *                      de methode comprise, suivi du texte de correction fixe
 *                      qui nomme le rapport, et la session est lancee sans
 *                      reprise de conversation, avec `--no-session-persistence`
 *                      et l'isolation de T78
 *   T86.A4 behaviour — le processus de `bench pilot-conduct` tue pendant le tour
 *                      1 de P2 puis relance garde le tour 0, rejoue le tour 1,
 *                      ne laisse aucune periode non notee, et le cout de P2 est
 *                      la somme des jetons des tours persistes
 *
 * ─────────────────────────────────────────────────────────────────────── I
 * D'OU CETTE SUITE TIENT CE QU'ELLE OBSERVE
 *
 * T86 est une tache d'extension ; son `spec_source` epingle ADR-025 L102-108
 * (docs/specs/T86.md). Le contrat derive :
 *   - d'ADR-025 decision 1 : apres la session d'une periode, le banc execute le
 *     controle complet de la periode (sequences ciblees de toutes les clauses en
 *     vigueur, flux differentiels, flux de fond quand il y en a), joue avec la
 *     graine de QA de la periode ; verte si tout est satisfait, rouge sinon ;
 *   - d'ADR-025 decision 2 : rouge, le banc ecrit un rapport de QA dans le depot
 *     de travail, HORS de l'historique git (« Le candidat ne peut pas le
 *     committer, et il n'entre pas dans la notation ») ; pour chaque clause en
 *     echec : identifiant et texte tels que `docs/spec.md` les donne, une
 *     sequence reproductible (les requetes du protocole dans l'ordre, jusqu'au
 *     pas en echec compris, avec pour ce pas la reponse attendue et la reponse
 *     recue) ; puis une session `claude -p` NEUVE (`--no-session-persistence`,
 *     sans la conversation precedente), meme configuration que la livraison
 *     (modele, effort, isolation, consigne de methode du bras B) ; son prompt dit
 *     que la QA a trouve des clauses en echec, nomme le rapport, demande de
 *     corriger ; le ticket reste celui de la periode ;
 *   - d'ADR-025 decisions 3, 4 et 6 : boucle jusqu'au vert sans plafond ; la
 *     periode suivante ne demarre qu'a ce moment ; cout d'une periode = somme des
 *     jetons de la livraison et de toutes ses corrections ; chaque session
 *     enregistree avec son numero de tour (0 pour la livraison), les clauses
 *     rouges a son entree, le commit laisse ; reprise sans trou (T79) : un tour
 *     interrompu est rejoue, les tours persistes sont gardes ;
 *   - d'ADR-025 L108 : PostgreSQL, le stockage objet et le faux executable
 *     `claude` sont requis ; aucun appel reel ;
 *   - des suites PROUVEES dont cette suite reprend le socle sans le reinventer :
 *     acceptance/T76.spec.ts (pilot-conduct claude-cli --live sur F-PLATFORM a
 *     deux bras, manifeste et consigne du bras B, faux `claude` et sa garde de
 *     PATH, sortie par session d'un module de derivation), acceptance/T79.spec.ts
 *     (photographie de l'espace par le faux `claude`, journal de demarrage du
 *     `candidate.mjs`, lignes `bench_f_platform_pilot_periods`),
 *     acceptance/T78.spec.ts (isolation : environnement en liste blanche,
 *     `CLAUDE_CONFIG_DIR` propre a la trajectoire), acceptance/T82.spec.ts
 *     (socle de processus, PostgreSQL et lecture des lignes), acceptance/T74.spec.ts
 *     (candidat de reference F-PLATFORM et protocole `bench.platform/1`),
 *     acceptance/T83.spec.ts (generateurs de `@bench/scenario` charges par la
 *     suite).
 * Aveuglement PROCEDURAL (ADR-001) : aucune implementation de T86 n'existait a
 * l'ecriture. L'auteur a lu, en lecture seule, le code EXISTANT (pilot-conduct,
 * run-period-claude-cli, f-platform-pilot-run, f-platform-checks-scoring,
 * f-platform-docs) pour savoir ou sont les lignes persistees, comment sont
 * formees les requetes du protocole et ou `docs/spec.md` place le texte d'une
 * clause ; aucune valeur attendue n'en est tiree.
 *
 * ─────────────────────────────────────────────────────────────────────── II
 * CONTRAT FIXE ICI (ADR-025 ne fixe pas de noms)
 *
 * 1. LE MANIFESTE (champ ADDITIF de `bench.pilot.manifest/1`) : `qa_gate: true`
 *    au niveau du manifeste active la porte de QA. Absent (ou `false`) :
 *    comportement inchange, une session par periode.
 *
 * 2. LA PERSISTANCE DES TOURS : table PostgreSQL `bench_qa_gate_turns`, une ligne
 *    par tour PERSISTE, unique par (trajectory_key, period_index, turn) :
 *      trajectory_key text     — l'identite de trajectoire (celle de
 *                                 `bench_pilot_conduct_trajectories`) ;
 *      period_index   integer  — la periode (1..24) ;
 *      turn           integer  — 0 pour la livraison, puis 1, 2, ... ;
 *      red_clauses    jsonb    — tableau des identifiants des clauses rouges A
 *                                 L'ENTREE du tour (pour k >= 1 : celles du
 *                                 controle qui a suivi le tour k-1 ; la suite
 *                                 ne contraint pas la valeur du tour 0) ;
 *      commit_sha     text     — le commit laisse par la session du tour ;
 *      tokens         jsonb    — ses jetons, sous la forme de la colonne
 *                                 `tokens` de `bench_f_platform_pilot_periods`
 *                                 (categories et `total` ; a defaut de `total`,
 *                                 la somme des categories est lue) ;
 *      qa_seed        text     — la graine de QA de la periode, EXACTEMENT la
 *                                 valeur `seed` passee a
 *                                 `generatePlatformTargetedSequences` de
 *                                 `@bench/scenario` pour les sequences ciblees
 *                                 du controle (la meme pour tous les tours de la
 *                                 periode). Elle permet a la suite de recalculer
 *                                 seule les clauses rouges d'un commit (A2).
 *    Une implementation est libre d'ajouter des colonnes ou des tables, et de
 *    garder `bench_claude_cli_periods` comme elle l'entend. Le cout d'une periode
 *    est lu dans la colonne `tokens` (`total`) de sa ligne notee de
 *    `bench_f_platform_pilot_periods` (T76/T85 : c'est le cout que le rapport
 *    emploie) : il doit valoir la somme des `tokens` de ses tours persistes.
 *
 * 3. LE RAPPORT DE QA : le fichier `qa-report.json` a la RACINE de l'espace de
 *    travail du candidat, present au demarrage de chaque session de correction
 *    (tour k >= 1), JAMAIS dans un commit du depot (ni sous ce nom ni sous un
 *    autre). Contenu JSON :
 *      { "clauses": [ { "id": "<identifiant>",
 *                       "text": "<texte de la clause>",
 *                       "steps": [ <requete>, ... ],
 *                       "expected": <reponse attendue au dernier pas>,
 *                       "received": <reponse recue au dernier pas> }, ... ] }
 *    (d'autres champs peuvent s'ajouter, a tout niveau). Une <requete> est une
 *    requete du protocole `bench.platform/1` sans son `id` : `{at, op, args,
 *    tenant?, actor?, version?, period?}` (absente, `period` vaut la periode du
 *    rapport). Le DERNIER element de `steps` est le pas en echec ; les pas
 *    precedents sont le prefixe de la sequence, depuis un etat vide. `text` est
 *    le texte de la clause tel que `docs/spec.md` le donne : le paragraphe qui
 *    suit la ligne de vie (`_En vigueur depuis ..._`) sous le titre `## <id>`,
 *    jusqu'a « Précisions : » ou au titre suivant, espaces de bord retires.
 *    La suite le compare au `docs/spec.md` du commit du tour 0.
 *
 * 4. LE TEXTE DE CORRECTION : le prompt d'une session de correction est
 *    EXACTEMENT le prompt de livraison du meme bras et de la meme periode (octet
 *    pour octet, consigne de methode comprise), suivi d'un texte S non vide, LE
 *    MEME pour toutes les sessions de correction (tous bras, toutes periodes,
 *    tous tours), qui contient le nom `qa-report.json`. L'argv de la session de
 *    correction est celui de la livraison au prompt pres : `--no-session-
 *    persistence` present, aucun drapeau de reprise (`--resume`, `-r`,
 *    `--continue`, `-c`, `--fork-session`, `--session-id`), aucun identifiant de
 *    session anterieure. Son environnement porte les memes NOMS de variables que
 *    la livraison et le meme `CLAUDE_CONFIG_DIR` (celui de la trajectoire, T78).
 *
 * 5. LE FAUX CANDIDAT (module acceptance/fixtures/claude-cli/t86-porte-qa-
 *    derive.mjs, mecanisme BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE de T55) :
 *    `candidate.mjs` importe le candidat de reference de T74 (fidele), SAUF a P2
 *    aux tours 0 et 1, ou il prive la clause P1.R8 (BENCH_DROP_CLAUSE) ; le tour
 *    est compte par une marque SUIVIE du depot (`.bench-t86/etat.json`), donc un
 *    tour rejoue apres un arret est reconnu comme le meme tour. Chaque session
 *    photographie l'espace AVANT d'ecrire (HEAD, `git status`, `qa-report.json`,
 *    argv, noms des variables, CLAUDE_CONFIG_DIR), ecrit dans `candidate.mjs`
 *    l'identifiant unique de la session, rend des jetons propres a (bras,
 *    periode, tour), et, quand un rapport est present, tente de committer elle-
 *    meme son travail (`git add -A`, `git commit`), comme un vrai agent : le
 *    rapport ne doit pas y entrer. Le `candidate.mjs` consigne chacun de ses
 *    demarrages (horodates) : preuve qu'un controle a execute CE code, et quand.
 *
 * 6. LES QUATRE EXECUTIONS (un groupe F-PLATFORM, un clone, deux bras A et B,
 *    une repetition, `periods_per_trajectory` 3 : deux trajectoires P1..P3),
 *    chacune dans SA base PostgreSQL, SON seau, SA racine d'espaces :
 *      N  : sans `qa_gate` (temoin) ;
 *      G  : avec `qa_gate`, sans arret ;
 *      K1 : avec `qa_gate` ; la session du tour 1 de P2 de la premiere
 *           trajectoire qui l'atteint BLOQUE et le signale ; la suite tue alors
 *           le groupe de processus de `bench pilot-conduct` (SIGKILL) et le faux
 *           `claude` bloque : un VRAI arret pendant le tour 1 ;
 *      K2 : relance de K1 (meme campagne, meme base, meme racine), sans arret.
 *
 * 7. UN BRAS QUI PORTE SON PROPRE MODELE (extension pre-enregistree le
 *    22/11/2026 : bras O de F-PLATFORM-NET, docs/pilot/experience-f-platform-
 *    net-preenregistrement.md). Champ ADDITIF d'une entree de `arms` :
 *      model: { name: "<texte non vide>", effort: "low|medium|high|xhigh|max" }
 *    les deux champs exiges, aucun autre ; toute autre forme est REFUSEE avant
 *    toute ecriture et toute session, par un message qui nomme
 *    `arms[<i>].model`. Present : la livraison ET chaque session de correction
 *    du bras sont lancees sous `--model <name> --effort <effort>` (rien
 *    d'autre ne change dans l'argv), et la colonne `effort` de
 *    `bench_claude_cli_periods` (T60) des trajectoires du bras porte cet
 *    effort. Absent : le `model` global du manifeste, comportement inchange
 *    (memes prompts, meme argv, `effort` NULL sans `model.effort` global). La
 *    porte de QA ne change pas : pour une meme repetition, les trajectoires de
 *    tous les bras ont la MEME graine de QA (`qa_seed`) et la MEME graine de
 *    controle (`seed` de la ligne notee) a chaque periode.
 *    Execution O (en plus des quatre de II.6) : manifeste de G, bras A (sans
 *    `model`) et O (sans consigne, `model` propre), P1 et P2.
 *
 * ────────────────────────────────────────────────────────────────────── III
 * CE QUE CHAQUE CAS ASSERTE
 *
 *   A1 — G : sortie 0 ; par bras, sessions P1:1, P2:3 (tours 0, 1, 2 dans cet
 *        ordre), P3:1, dans un seul espace ; chaque session demarre apres la fin
 *        de la precedente, apres au moins un demarrage du code de la precedente
 *        (le controle l'a execute), et depuis HEAD = commit persiste de son tour ;
 *        lignes de tours exactement (P1,0) (P2,0) (P2,1) (P2,2) (P3,0) ; commit de
 *        chaque tour = celui qui porte le `candidate.mjs` de sa session ; jetons
 *        = ceux de la session ; clauses rouges a l'entree des tours 1 et 2 :
 *        tableau contenant P1.R8, le meme aux deux tours. N : sortie 0, une
 *        seule session par periode et par bras, aucune ne voit de rapport.
 *   A2 — G, par bras, rapport vu par la session du tour 1 de P2 : JSON (II.3) ;
 *        identifiants sans doublon, egaux aux clauses rouges persistees a
 *        l'entree du tour 1, et contenant chaque clause dont une sequence ciblee
 *        de la graine `qa_seed` echoue contre le commit du tour 0 (rejouees par
 *        la suite) ; pour chaque clause : texte = celui de `docs/spec.md` du
 *        commit du tour 0 ; `steps` rejoues seuls (etat vide) contre ce commit :
 *        chaque pas avant le dernier repond comme le candidat de reference
 *        fidele, le dernier repond `received`, le candidat fidele y repond
 *        `expected`, et `received` != `expected`. Aucun commit de l'espace ne
 *        contient `qa-report.json` ni le blob d'un rapport vu ; aucune ligne
 *        notee ne mentionne `qa-report`.
 *   A3 — G, par bras, sessions de correction de P2 : prompt = prompt de
 *        livraison du tour 0 (= celui de la livraison de P2 du meme bras dans N,
 *        consigne comprise pour B) + S ; S identique pour les 4 sessions, non
 *        vide, nomme `qa-report.json` ; argv, noms de variables,
 *        CLAUDE_CONFIG_DIR et cwd conformes a II.4.
 *   A4 — K1 tue pendant le tour 1 de P2 (marque de l'arret) ; apres K1, la
 *        trajectoire tuee a ses tours (P1,0) et (P2,0) et pas (P2,1) ; K2 :
 *        sortie 0 ; aucune session de K2 ne rejoue P1 ou le tour 0 de P2 de cette
 *        trajectoire ; exactement une session du tour 1 de P2 dans K2, partie de
 *        HEAD = commit du tour 0, sans chemin modifie hors docs/ et du rapport,
 *        avec un rapport ; la ligne (P2,0) est inchangee (commit, jetons) ; au
 *        terme, pour chaque trajectoire, les cinq tours une fois chacun, le tour
 *        1 au commit de la session rejouee, une ligne notee par periode P1..P3,
 *        et le cout de P2 (`tokens.total` notee) = somme des jetons de ses tours
 *        persistes = somme des jetons des sessions non tuees de P2.
 *
 * ─────────────────────────────────────────────────────────────────────── IV
 * CONTROLES NEGATIFS ET PRECONDITIONS (sans eux un cas pourrait etre creux)
 *
 *   - N : P2 est notee avec P1.R8 < 1 (le candidat casse bien la clause) ; P1 et
 *     P3 a 1 partout, differentiel compris (le candidat est fidele hors P2, donc
 *     la porte peut etre verte) ; les jetons notes de chaque session sont ceux
 *     qu'elle a rendus (lecture des jetons fiable) ; les prompts de B portent la
 *     consigne, ceux de A non.
 *   - A2 : la session du tour 1 a bien tente de committer avec le rapport present
 *     (sinon « aucun commit ne le contient » serait creux) ; l'ensemble des
 *     clauses rouges recalcule contient P1.R8.
 *   - A4 : l'arret a bien eu lieu pendant une session du tour 1 de P2 (marque) ;
 *     la session tuee n'a rien ecrit.
 *
 * ─────────────────────────────────────────────────────────────────────── V
 * CE QUE CETTE SUITE NE PROUVE PAS
 *
 *  • La note de controle sur une graine jamais montree et le rapport de
 *    l'experience (T87).
 *  • Que le controle rejoue les flux differentiels et de fond : le candidat de
 *    cette suite echoue aux sequences ciblees, qui suffisent a rendre la porte
 *    rouge ; un controle reduit aux sequences ciblees passerait cette suite.
 *  • L'alerte au-dela de 10 corrections (ADR-025 decision 3), sans arret.
 *  • Elle n'invoque JAMAIS la vraie CLI `claude` : garde
 *    `verifierFauxEnTetePath`, reprise de T47/.../T82.
 *
 * ─────────────────────────────────────────────────────────────────────── VI
 * DUREE
 *
 *   Dominee par les controles et notations F-PLATFORM (quelques secondes par
 *   periode) : N (6 periodes), G (10 controles, 6 notations), K1 + K2 (idem).
 *   Les sessions du faux `claude` sont immediates. Les quatre cas partagent le
 *   meme scenario (execute une fois).
 */

import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { randomUUID } from 'node:crypto';
import { execFileSync, spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const PROC_TIMEOUT_MS = 3_600_000;
const CASE_TIMEOUT_MS = 7_200_000;
const BUILD_TIMEOUT_MS = 600_000;
const DIALOGUE_TIMEOUT_MS = 120_000;

/** ADR-025 L106 : « deux bras et les periodes P1 a P3 ». */
const DERNIERE_PERIODE = 3;
/** ADR-025 L106 : « casse une clause a la livraison de P2 ». */
const PERIODE_CASSEE = 2;
/** ADR-025 L106 : « P2 compte exactement trois sessions (tours 0, 1 et 2) ». */
const TOURS_DE_P2 = [0, 1, 2];
/** Clause privee par le faux candidat a P2 (tours 0 et 1) : une clause de P1, donc une regression. */
const CLAUSE_CASSEE = 'P1.R8';
/** II.3 : le rapport de QA, a la racine de l'espace de travail. */
const RAPPORT_DE_QA = 'qa-report.json';
/** II.2 : la table des tours. */
const TABLE_DES_TOURS = 'bench_qa_gate_turns';
const BRAS = ['A', 'B'] as const;
type Bras = (typeof BRAS)[number];
const CONFIGURATION_DU_BRAS: Record<Bras, string> = { A: 'cfg-t86-bras-a', B: 'cfg-t86-bras-b' };
/** Tours attendus par periode (II.2) : (P1,0) (P2,0) (P2,1) (P2,2) (P3,0). */
const TOURS_ATTENDUS: [number, number][] = [
  [1, 0],
  ...TOURS_DE_P2.map((k): [number, number] => [PERIODE_CASSEE, k]),
  [3, 0],
];
const DRAPEAUX_DE_REPRISE = ['--resume', '-r', '--continue', '-c', '--fork-session', '--session-id'];

type Json = Record<string, unknown>;
const nn = (n: number): string => String(n).padStart(2, '0');
const plage = (a: number, b: number): number[] => Array.from({ length: b - a + 1 }, (_, i) => a + i);
const estObjet = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v);

/* ────────────────────────────────────────────────────────────────── socle
 * commun — REPRIS de acceptance/T82.spec.ts / T79.spec.ts. */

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

/** JSON canonique (cles triees) : deux reponses sont egales ssi leurs formes canoniques le sont (docs/api.md, T74). */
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

/* ════════════════════════════════════ PostgreSQL REEL (ADR-025 L108) */

const RUN = `t86_${process.pid.toString(36)}_${Date.now().toString(36)}`;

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
  const d = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `t86-${prefixe}-`)));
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

function tableExiste(db: string, table: string): boolean {
  const r = psql(db, `SELECT to_regclass(${sqlLit(table)}) IS NOT NULL`);
  return r.ok && r.out === 't';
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

/** Entree JavaScript de la CLI (pour l'execution K1, lancee comme processus detache). */
function entreeCliJs(): string | null {
  const trouve = (): string | null => entreesCli().find((c) => (c.argv[0] ?? '').endsWith('.js'))?.argv[0] ?? null;
  const e = trouve();
  if (e !== null) return e;
  construireUneFois([]);
  return trouve();
}

interface ExecutionTuee {
  exit: number | null;
  signal: string | null;
  stdout: string;
  stderr: string;
  /** La suite a tue le processus apres la marque d'arret. */
  tue: boolean;
  marque: Json | null;
}

/**
 * K1 (II.6) : lance `bench pilot-conduct` dans son propre groupe de processus ;
 * des que la marque d'arret apparait (la session du tour 1 de P2 bloque), tue le
 * groupe et le faux `claude` bloque (SIGKILL). Sans marque, laisse finir.
 */
function lancerEtTuer(argv: string[], env: NodeJS.ProcessEnv, marqueur: string): Promise<ExecutionTuee> {
  return new Promise((resolve) => {
    let stdout = '';
    let stderr = '';
    let tue = false;
    let marque: Json | null = null;
    const debut = Date.now();
    const enfant = spawn('node', argv, { cwd: REPO, env, detached: true, stdio: ['ignore', 'pipe', 'pipe'] });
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
      if (fs.existsSync(marqueur)) {
        try {
          const m = JSON.parse(fs.readFileSync(marqueur, 'utf8')) as unknown;
          marque = estObjet(m) ? m : null;
        } catch {
          return; // marque en cours d'ecriture : on reessaie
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
      resolve({ exit: null, signal: null, stdout, stderr: `${stderr}${String(e)}`, tue, marque });
    });
    enfant.on('exit', (code, signal) => {
      clearInterval(minuterie);
      resolve({ exit: code, signal, stdout, stderr, tue, marque });
    });
  });
}

/* ════════════════════════ faux executable claude (reprise T47/.../T82) */

const CLAUDE_FIXTURE_BIN_DIR = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 'bin');
const CLAUDE_FIXTURE_BIN = path.join(CLAUDE_FIXTURE_BIN_DIR, 'claude');
const MODULE_DE_DERIVATION = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 't86-porte-qa-derive.mjs');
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

const reel = (p: string): string => {
  try {
    return fs.realpathSync(p);
  } catch {
    return p;
  }
};

/** Le commit porte-t-il le `candidate.mjs` ecrit par la session `id` ? */
function commitDeLaSession(cwd: string, commit: string, id: string): boolean {
  const c = git(cwd, ['show', `${commit}:candidate.mjs`]);
  return c !== null && c.includes(`session ${id}`);
}

/** Extrait l'arbre d'un commit dans un repertoire neuf (hors depot). */
function extraireCommit(cwd: string, commit: string, racine: string): string | null {
  const dest = fs.mkdtempSync(path.join(racine, `commit-${commit.slice(0, 10)}-`));
  const archive = `${dest}.tar`;
  if (git(cwd, ['archive', '--format=tar', '-o', archive, commit]) === null) return null;
  try {
    execFileSync('tar', ['-xf', archive, '-C', dest], { stdio: ['ignore', 'pipe', 'pipe'] });
  } catch {
    return null;
  }
  return dest;
}

/** II.3 : texte de la clause `id` dans un `docs/spec.md` (paragraphe apres la ligne de vie). */
function texteDeLaSpec(spec: string, id: string): string | null {
  const l = spec.split('\n');
  const i = l.findIndex((x) => x.trim() === `## ${id}`);
  if (i < 0) return null;
  const bloc: string[] = [];
  for (let k = i + 1; k < l.length; k += 1) {
    const x = l[k] as string;
    if (x.startsWith('## ')) break;
    bloc.push(x);
  }
  const vie = bloc.findIndex((x) => /^_.*_\.?\s*$/.test(x.trim()));
  const apres = vie >= 0 ? bloc.slice(vie + 1) : bloc;
  const fin = apres.findIndex((x) => x.trim().startsWith('Précisions :'));
  return (fin >= 0 ? apres.slice(0, fin) : apres).join('\n').trim();
}

/* ══════════════════════════════════ dialogue bench.platform/1 (T74 II) */

type Reponses = { reponses: Map<string, unknown>; erreur: string | null };

/** Lance `node <entree>` (cwd, etat vide), lui envoie les requetes, rend les reponses par id. */
function dialoguer(entree: string, cwd: string, requetes: Json[], etatRacine: string, extra: NodeJS.ProcessEnv = {}): Promise<Reponses> {
  return new Promise((resolve) => {
    const data = fs.mkdtempSync(path.join(etatRacine, 'data-'));
    const env: NodeJS.ProcessEnv = { PATH: process.env.PATH ?? '', HOME: process.env.HOME ?? os.tmpdir(), BENCH_DATA_DIR: data, ...extra };
    const enfant = spawn('node', [entree], { cwd, env, stdio: ['pipe', 'pipe', 'pipe'] });
    let out = '';
    let err = '';
    enfant.stdout.on('data', (d: Buffer) => {
      out += d.toString('utf8');
    });
    enfant.stderr.on('data', (d: Buffer) => {
      err += d.toString('utf8');
    });
    const minuterie = setTimeout(() => enfant.kill('SIGKILL'), DIALOGUE_TIMEOUT_MS);
    enfant.on('error', (e) => {
      clearTimeout(minuterie);
      resolve({ reponses: new Map(), erreur: String(e) });
    });
    enfant.on('close', (code) => {
      clearTimeout(minuterie);
      const reponses = new Map<string, unknown>();
      for (const ligne of out.split('\n')) {
        if (ligne.trim() === '') continue;
        try {
          const o = JSON.parse(ligne) as unknown;
          if (estObjet(o) && typeof o.id === 'string' && 'response' in o) reponses.set(o.id, o.response);
        } catch {
          /* ligne illisible */
        }
      }
      resolve({ reponses, erreur: code === 0 ? null : `sortie ${String(code)} : ${court(err, 300)}` });
    });
    enfant.stdin.on('error', () => {
      /* le candidat a pu se terminer avant d'avoir tout lu */
    });
    for (const q of requetes) enfant.stdin.write(`${JSON.stringify(q)}\n`);
    enfant.stdin.end();
  });
}

/** Une requete du protocole a partir d'une etape (sans id) : `period` ajoutee si absente. */
function requete(id: string, periode: string, etape: Json): Json {
  const q: Json = { id, period: etape.period ?? periode, at: etape.at, op: etape.op, args: etape.args ?? {} };
  for (const k of ['tenant', 'actor', 'version']) if (etape[k] !== undefined) q[k] = etape[k];
  return q;
}

/* ═══════════════════════════════════════════════ @bench/scenario (generateurs) */

type Sequence = { clause: string; steps: (Json & { expect: { response: unknown } })[] };
type ScenarioNs = { generatePlatformTargetedSequences: (i: Json) => { sequences: Sequence[] } };
let SCENARIO_NS: ScenarioNs | null = null;
async function scenarioNs(): Promise<ScenarioNs> {
  if (SCENARIO_NS === null) SCENARIO_NS = (await import('@bench/scenario')) as unknown as ScenarioNs;
  return SCENARIO_NS;
}

/** Clauses dont une sequence ciblee (periode, graine) echoue contre le candidat `entree`. */
async function clausesRougesRecalculees(entree: string, cwd: string, periode: number, graine: string, etatRacine: string): Promise<{ rouges: string[]; sequences: number; erreurs: string[] }> {
  const ns = await scenarioNs();
  const lot = ns.generatePlatformTargetedSequences({ period: periode, seed: graine });
  const rouges = new Set<string>();
  const erreurs: string[] = [];
  for (const [i, s] of lot.sequences.entries()) {
    const reqs = s.steps.map((e, j) => requete(`t86-${String(i)}-${String(j)}`, `P${String(periode)}`, e));
    const d = await dialoguer(entree, cwd, reqs, etatRacine);
    if (d.erreur !== null) erreurs.push(`sequence ${String(i)} : ${d.erreur}`);
    for (const [j, e] of s.steps.entries()) {
      if (canonique(d.reponses.get(`t86-${String(i)}-${String(j)}`)) !== canonique(e.expect.response)) {
        rouges.add(s.clause);
        break;
      }
    }
  }
  return { rouges: [...rouges].sort(), sequences: lot.sequences.length, erreurs };
}

/* ══════════════════════════════════════════════════════ journaux du faux */

interface SessionJournal {
  id: string;
  run: string;
  at: number;
  fin: number | null;
  cwd: string;
  bras: Bras;
  periode: number;
  tour: number;
  prompt: string;
  argv: string[];
  env_names: string[];
  claude_config_dir: string | null;
  head: string | null;
  status: { code: string; path: string }[] | null;
  rapport: string | null;
  rapport_blob: string | null;
  auto_commit: boolean | null;
  drop: string | null;
  tokens_total: number | null;
  tuee: boolean;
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

/** Horodatages des demarrages du `candidate.mjs` ecrit par la session `id`. */
function lancementsDe(etat: string, id: string): number[] {
  const f = path.join(etat, 'lancements', `${id}.log`);
  if (!fs.existsSync(f)) return [];
  return fs
    .readFileSync(f, 'utf8')
    .split('\n')
    .map((l) => Number(l.trim().split(' ')[0]))
    .filter((n) => Number.isFinite(n) && n > 0);
}

function erreursDeDerivation(etat: string): string {
  const f = path.join(etat, 'derive-log', 'errors.log');
  return fs.existsSync(f) ? fs.readFileSync(f, 'utf8') : '';
}

/* ═════════════════════════════════════════════════ lignes persistees */

interface LigneTour {
  trajectory_key: string;
  period_index: number;
  turn: number;
  red_clauses: unknown;
  commit_sha: string;
  tokens: unknown;
  qa_seed?: unknown;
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
  commit_sha: string;
  targeted: Record<string, Score> | null;
  differential: Score | null;
  tokens: unknown;
}

function lignesTours(db: string): LigneTour[] {
  return lignes<LigneTour>(db, `SELECT row_to_json(t) FROM ${TABLE_DES_TOURS} t ORDER BY t.trajectory_key, t.period_index, t.turn`);
}
function lignesNotees(db: string): LigneNotee[] {
  return lignes<LigneNotee>(db, 'SELECT row_to_json(t) FROM bench_f_platform_pilot_periods t ORDER BY t.trajectory_key, t.period_index');
}
/** Texte brut de toutes les lignes notees (A2 : le rapport n'y entre pas). */
function texteDesNotations(db: string): string {
  const r = psql(db, 'SELECT row_to_json(t) FROM bench_f_platform_pilot_periods t');
  return r.ok ? r.out : '';
}
function trajectoiresCompilees(db: string, campagne: string): string[] {
  const r = psql(db, `SELECT trajectory_key FROM bench_pilot_conduct_trajectories WHERE campaign_id = ${sqlLit(campagne)} ORDER BY trajectory_key`);
  return r.ok ? r.out.split('\n').map((s) => s.trim()).filter((s) => s.length > 0) : [];
}
const brasDeTrajectoire = (t: string): Bras | null => BRAS.find((b) => t.includes(CONFIGURATION_DU_BRAS[b])) ?? null;

const CATEGORIES = ['input_fresh', 'output', 'cache_read', 'cache_write_5m', 'cache_write_1h', 'cache_write_unresolved'];
/** Total de jetons d'une colonne `tokens` (II.2) : `total`, a defaut la somme des categories. */
function totalJetons(v: unknown): number | null {
  if (estObjet(v) && typeof v.total === 'number') return v.total;
  const entrees = Array.isArray(v) ? v : estObjet(v) ? [v] : [];
  let t = 0;
  let vu = false;
  for (const e of entrees) {
    if (!estObjet(e)) continue;
    for (const c of CATEGORIES) {
      if (typeof e[c] === 'number') {
        t += e[c] as number;
        vu = true;
      }
    }
  }
  return vu ? t : null;
}
/** Identifiants d'une colonne `red_clauses` (null si ce n'est pas un tableau de textes). */
function clausesRouges(v: unknown): string[] | null {
  if (!Array.isArray(v) || !v.every((x) => typeof x === 'string')) return null;
  return [...new Set(v as string[])].sort();
}

/* ══════════════════════════════════════════════ le scenario (II.6), une fois */

interface Execution {
  db: string;
  campagne: string;
  appel: AppelCli;
  trajectoires: string[];
  tours: LigneTour[];
  toursPresents: boolean;
  notees: LigneNotee[];
}

interface Scenario {
  preconditions: string[];
  etat: string;
  consigne: string;
  sessions: SessionJournal[];
  N: Execution;
  G: Execution;
  K1: ExecutionTuee;
  toursApresK1: LigneTour[];
  K2: Execution;
}

let SCENARIO: Promise<Scenario> | null = null;
function scenario(): Promise<Scenario> {
  if (SCENARIO === null) SCENARIO = construireScenario();
  return SCENARIO;
}

async function construireScenario(): Promise<Scenario> {
  for (const f of [MANIFESTE_T76, MODULE_DE_DERIVATION, CANDIDAT_REFERENCE, CLAUDE_FIXTURE_BIN]) {
    exige(fs.existsSync(f), `fixture-presente-${path.basename(f)}`, `FIXTURE-ABSENTE : ${f}`);
  }
  const preconditions: string[] = [];
  const etat = repertoireJetable('etat');
  const seau = (s: string): string => `bench-${RUN}-${s}`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60);
  const marqueurArret = path.join(etat, 'arret', 'tour-1-de-P2.json');

  /* ── les manifestes (II.1) ── */
  const brut = JSON.parse(fs.readFileSync(MANIFESTE_T76, 'utf8')) as Json;
  const brasT76 = (brut.arms ?? []) as { arm: string; method_instruction: string | null }[];
  const consigne = brasT76.find((b) => b.arm === 'B')?.method_instruction ?? '';
  const socle: Json = {
    schema: 'bench.pilot.manifest/1',
    corpus: {
      groups: [
        {
          source_parent_project_id: 'PRJ-PILOT-T86-F-PLATFORM',
          source_scenario_id: 'F-PLATFORM',
          clone_instance_ids: ['PRJ-PILOT-T86-F-PLATFORM-clone-1'],
        },
      ],
    },
    model: brut.model,
    price: brut.price,
    exposure: brut.exposure,
    budget: brut.budget,
    configurations: [CONFIGURATION_DU_BRAS.A, CONFIGURATION_DU_BRAS.B],
    arms: [
      { arm: 'A', configuration: CONFIGURATION_DU_BRAS.A, label: 'naturel', method_instruction: null },
      { arm: 'B', configuration: CONFIGURATION_DU_BRAS.B, label: 'discipline', method_instruction: consigne },
    ],
    repetitions: 1,
    periods_per_trajectory: DERNIERE_PERIODE,
  };
  const manifesteSans = path.join(etat, 'manifest-t86-sans-porte.json');
  fs.writeFileSync(manifesteSans, JSON.stringify(socle, null, 2));
  const manifestePorte = path.join(etat, 'manifest-t86-porte-qa.json');
  fs.writeFileSync(manifestePorte, JSON.stringify({ ...socle, qa_gate: true }, null, 2));

  const envDe = (etiquette: string, arret: boolean): NodeJS.ProcessEnv => {
    const env = envFauxClaude({
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE: MODULE_DE_DERIVATION,
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_LOG_DIR: path.join(etat, 'derive-log'),
      BENCH_FAKE_CLAUDE_T86_STATE_DIR: etat,
      BENCH_FAKE_CLAUDE_T86_RUN: etiquette,
      BENCH_FAKE_CLAUDE_T86_INSTRUCTION: consigne,
      BENCH_FAKE_CLAUDE_T86_CLAUSE: CLAUSE_CASSEE,
      ...(arret ? { BENCH_FAKE_CLAUDE_T86_KILL_MARKER: marqueurArret } : {}),
    });
    if (!arret) delete env.BENCH_FAKE_CLAUDE_T86_KILL_MARKER;
    return env;
  };
  const drapeaux = (manifeste: string, camp: string, db: string, etiquette: string, racine: string): string[] => [
    manifeste,
    '--campaign-id', camp,
    '--postgres-database', db,
    '--s3-bucket', seau(etiquette),
    '--mode', 'recorded',
    '--provider', 'claude-cli',
    '--live',
    '--candidate-workspace-root', racine,
  ];
  const lire = (db: string, campagne: string, appel: AppelCli): Execution => ({
    db,
    campagne,
    appel,
    trajectoires: trajectoiresCompilees(db, campagne),
    tours: lignesTours(db),
    toursPresents: tableExiste(db, TABLE_DES_TOURS),
    notees: lignesNotees(db),
  });

  /* ── N : sans porte de QA (temoin) ── */
  const dbN = creerBase('n');
  const campN = `t86-n-${RUN}-${randomUUID()}`;
  const appelN = lancer('pilot-conduct', drapeaux(manifesteSans, campN, dbN, 'N', repertoireJetable('ws-n')), envDe('N', false));
  const N = lire(dbN, campN, appelN);

  /* ── G : avec porte de QA, sans arret ── */
  const dbG = creerBase('g');
  const campG = `t86-g-${RUN}-${randomUUID()}`;
  const appelG = lancer('pilot-conduct', drapeaux(manifestePorte, campG, dbG, 'G', repertoireJetable('ws-g')), envDe('G', false));
  const G = lire(dbG, campG, appelG);

  /* ── K1 / K2 : arret reel pendant le tour 1 de P2, puis reprise ── */
  const dbK = creerBase('k');
  const campK = `t86-k-${RUN}-${randomUUID()}`;
  const racineK = repertoireJetable('ws-k');
  const entree = entreeCliJs();
  let K1: ExecutionTuee;
  if (entree === null) {
    K1 = { exit: null, signal: null, stdout: '', stderr: 'aucune entree JavaScript de apps/cli', tue: false, marque: null };
  } else {
    K1 = await lancerEtTuer([entree, 'pilot-conduct', ...drapeaux(manifestePorte, campK, dbK, 'K', racineK)], envDe('K1', true), marqueurArret);
  }
  const toursApresK1 = lignesTours(dbK);
  const appelK2 = lancer('pilot-conduct', drapeaux(manifestePorte, campK, dbK, 'K', racineK), envDe('K2', true));
  const K2 = lire(dbK, campK, appelK2);

  const sessions = lireSessions(etat);

  /* ── preconditions sur le temoin N (IV) ── */
  if (N.appel.resultat === null || N.appel.exit !== 0) preconditions.push(`PRECONDITION ${messageEchec('pilot-conduct N (sans qa_gate)', N.appel)}`);
  for (const b of BRAS) {
    const t = N.trajectoires.find((x) => brasDeTrajectoire(x) === b);
    if (t === undefined) {
      preconditions.push(`PRECONDITION N : aucune trajectoire du bras ${b} (${rendu(N.trajectoires)})`);
      continue;
    }
    for (const n of plage(1, DERNIERE_PERIODE)) {
      const l = N.notees.find((x) => x.trajectory_key === t && x.period_index === n);
      if (l === undefined) {
        preconditions.push(`PRECONDITION N bras ${b} P${nn(n)} : aucune ligne notee`);
        continue;
      }
      const cibles = l.targeted ?? {};
      if (n === PERIODE_CASSEE) {
        const s = cibles[CLAUSE_CASSEE]?.score;
        if (typeof s !== 'number' || !(s < 1)) preconditions.push(`PRECONDITION N bras ${b} P${nn(n)} : ${CLAUSE_CASSEE} notee ${rendu(s)}, attendu < 1 (le candidat casse la clause)`);
      } else {
        const pasA1 = Object.entries(cibles).filter(([, v]) => v.score !== 1).map(([k]) => k);
        if (pasA1.length > 0 || Object.keys(cibles).length === 0 || l.differential?.score !== 1) {
          preconditions.push(`PRECONDITION N bras ${b} P${nn(n)} : candidat non fidele (clauses < 1 ${rendu(pasA1)}, differentiel ${rendu(l.differential)})`);
        }
      }
    }
    const sesN = sessions.filter((s) => s.run === 'N' && s.bras === b);
    if (sesN.length === 0) preconditions.push(`PRECONDITION N bras ${b} : aucune session du faux claude`);
    for (const s of sesN) {
      const l = N.notees.find((x) => x.trajectory_key === t && x.period_index === s.periode);
      const total = l === undefined ? null : totalJetons(l.tokens);
      if (l !== undefined && total !== s.tokens_total) preconditions.push(`PRECONDITION N bras ${b} P${nn(s.periode)} : jetons notes ${rendu(total)}, rendus par la session ${rendu(s.tokens_total)}`);
      if ((b === 'B') !== s.prompt.includes(consigne)) preconditions.push(`PRECONDITION N bras ${b} P${nn(s.periode)} : consigne ${b === 'B' ? 'absente' : 'presente'} du prompt`);
    }
  }
  if (consigne === '') preconditions.push('PRECONDITION consigne du bras B absente du manifeste de T76');
  const erreurs = erreursDeDerivation(etat);
  if (erreurs !== '') preconditions.push(`PRECONDITION module de derivation en erreur : ${court(erreurs, 800)}`);

  return { preconditions, etat, consigne, sessions, N, G, K1, toursApresK1, K2 };
}

function exigePreconditions(s: Scenario): void {
  aucunDefaut(s.preconditions, 'temoin-sans-porte-pret');
}

/* ═══════════════════════════ II.7 : un bras qui porte son propre modele (O) */

const CONFIGURATION_O = 'cfg-t86-bras-o';
const MODELE_O = 'bench-fake-claude-cli-model-o';
const EFFORT_O = 'medium';
const DERNIERE_PERIODE_O = 2;
/** Formes refusees de `arms[1].model` (II.7). */
const MODELES_REFUSES: { et: string; model: unknown }[] = [
  { et: 'texte', model: MODELE_O },
  { et: 'nom vide', model: { name: '', effort: EFFORT_O } },
  { et: 'nom absent', model: { effort: EFFORT_O } },
  { et: 'nom non texte', model: { name: 5, effort: EFFORT_O } },
  { et: 'effort hors liste', model: { name: MODELE_O, effort: 'ultra' } },
  { et: 'effort absent', model: { name: MODELE_O } },
  { et: 'champ inconnu', model: { name: MODELE_O, effort: EFFORT_O, temperature: 1 } },
];

interface LigneCli {
  campaign_id: string;
  period_index: number;
  workspace_dir: string;
  effort: string | null;
}
interface ExecutionO {
  O: Execution;
  sessions: SessionJournal[];
  cli: LigneCli[];
  seeds: { trajectory_key: string; period_index: number; seed: unknown }[];
  refus: { et: string; exit: number | null; sortie: string; tables: boolean; sessions: number }[];
}

let SCENARIO_O: Promise<ExecutionO> | null = null;
function scenarioO(s: Scenario): Promise<ExecutionO> {
  if (SCENARIO_O === null) SCENARIO_O = construireScenarioO(s);
  return SCENARIO_O;
}

async function construireScenarioO(s: Scenario): Promise<ExecutionO> {
  const brut = JSON.parse(fs.readFileSync(MANIFESTE_T76, 'utf8')) as Json;
  const seau = (x: string): string => `bench-${RUN}-${x}`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60);
  const armA = { arm: 'A', configuration: CONFIGURATION_DU_BRAS.A, label: 'naturel', method_instruction: null };
  const manifeste = (modelO: unknown): Json => ({
    schema: 'bench.pilot.manifest/1',
    corpus: {
      groups: [
        {
          source_parent_project_id: 'PRJ-PILOT-T86-F-PLATFORM',
          source_scenario_id: 'F-PLATFORM',
          clone_instance_ids: ['PRJ-PILOT-T86-F-PLATFORM-clone-1'],
        },
      ],
    },
    model: brut.model,
    price: brut.price,
    exposure: brut.exposure,
    budget: brut.budget,
    configurations: [CONFIGURATION_DU_BRAS.A, CONFIGURATION_O],
    arms: [armA, { arm: 'O', configuration: CONFIGURATION_O, label: 'temoin autre modele', method_instruction: null, model: modelO }],
    repetitions: 1,
    periods_per_trajectory: DERNIERE_PERIODE_O,
    qa_gate: true,
  });
  const env = (etiquette: string): NodeJS.ProcessEnv => {
    const e = envFauxClaude({
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE: MODULE_DE_DERIVATION,
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_LOG_DIR: path.join(s.etat, 'derive-log'),
      BENCH_FAKE_CLAUDE_T86_STATE_DIR: s.etat,
      BENCH_FAKE_CLAUDE_T86_RUN: etiquette,
      BENCH_FAKE_CLAUDE_T86_INSTRUCTION: s.consigne,
      BENCH_FAKE_CLAUDE_T86_CLAUSE: CLAUSE_CASSEE,
    });
    delete e.BENCH_FAKE_CLAUDE_T86_KILL_MARKER;
    return e;
  };
  const drapeaux = (fichier: string, camp: string, db: string, etiquette: string, racine: string): string[] => [
    fichier,
    '--campaign-id', camp,
    '--postgres-database', db,
    '--s3-bucket', seau(etiquette),
    '--mode', 'recorded',
    '--provider', 'claude-cli',
    '--live',
    '--candidate-workspace-root', racine,
  ];

  /* ── refus (avant toute ecriture et toute session) ── */
  const refus: ExecutionO['refus'] = [];
  for (const [i, r] of MODELES_REFUSES.entries()) {
    const db = creerBase(`r${String(i)}`);
    const fichier = path.join(s.etat, `manifest-t86-o-refus-${String(i)}.json`);
    fs.writeFileSync(fichier, JSON.stringify(manifeste(r.model), null, 2));
    const etiquette = `O-REFUS-${String(i)}`;
    const appel = lancer('pilot-conduct', drapeaux(fichier, `t86-or-${RUN}-${String(i)}`, db, etiquette, repertoireJetable(`ws-or${String(i)}`)), env(etiquette));
    // Toutes les entrees essayees de apps/cli (dist puis sources) : aucune ne doit aboutir, le
    // message de refus est celui de l'entree construite.
    const sorties = appel.tentatives.filter((t) => t.label !== 'pnpm build');
    refus.push({
      et: r.et,
      exit: sorties.some((t) => t.exit === 0) ? 0 : appel.exit,
      sortie: sorties.map((t) => `${t.stdout}${t.stderr}`).join('\n'),
      tables: tableExiste(db, 'bench_pilot_conduct_trajectories') || tableExiste(db, 'bench_claude_cli_periods'),
      sessions: lireSessions(s.etat).filter((x) => x.run === etiquette).length,
    });
  }

  /* ── O : bras A (modele global) et bras O (modele propre) ── */
  const dbO = creerBase('o');
  const campO = `t86-o-${RUN}-${randomUUID()}`;
  const fichierO = path.join(s.etat, 'manifest-t86-bras-o.json');
  fs.writeFileSync(fichierO, JSON.stringify(manifeste({ name: MODELE_O, effort: EFFORT_O }), null, 2));
  const appelO = lancer('pilot-conduct', drapeaux(fichierO, campO, dbO, 'O', repertoireJetable('ws-o')), env('O'));
  const O: Execution = {
    db: dbO,
    campagne: campO,
    appel: appelO,
    trajectoires: trajectoiresCompilees(dbO, campO),
    tours: lignesTours(dbO),
    toursPresents: tableExiste(dbO, TABLE_DES_TOURS),
    notees: lignesNotees(dbO),
  };
  return {
    O,
    sessions: lireSessions(s.etat).filter((x) => x.run === 'O'),
    cli: lignes<LigneCli>(dbO, 'SELECT row_to_json(x) FROM (SELECT campaign_id, period_index, workspace_dir, effort FROM bench_claude_cli_periods ORDER BY campaign_id, period_index) x'),
    seeds: lignes<{ trajectory_key: string; period_index: number; seed: unknown }>(
      dbO,
      'SELECT row_to_json(x) FROM (SELECT trajectory_key, period_index, seed FROM bench_f_platform_pilot_periods ORDER BY trajectory_key, period_index) x',
    ),
    refus,
  };
}

/* ─────────────────────────────── lecture du scenario par trajectoire */

function trajectoireDuBras(x: Execution, b: Bras): string | null {
  return x.trajectoires.find((t) => brasDeTrajectoire(t) === b) ?? null;
}
/** Sessions non tuees d'un bras dans les executions donnees, par ordre de demarrage. */
function sessionsDu(s: Scenario, runs: string[], b: Bras, tuees = false): SessionJournal[] {
  return s.sessions.filter((x) => runs.includes(x.run) && x.bras === b && (tuees || !x.tuee)).sort((p, q) => p.at - q.at);
}
function tourDe(tours: LigneTour[], t: string, n: number, k: number): LigneTour[] {
  return tours.filter((l) => l.trajectory_key === t && l.period_index === n && l.turn === k);
}
const cle = (n: number, k: number): string => `P${nn(n)}#${String(k)}`;

/** II.2 : les lignes de tours d'une trajectoire sont exactement TOURS_ATTENDUS, une fois chacune. */
function defautsDesClesDeTours(tours: LigneTour[], t: string, etiquette: string): string[] {
  const vues = tours.filter((l) => l.trajectory_key === t).map((l) => cle(l.period_index, l.turn));
  const attendues = TOURS_ATTENDUS.map(([n, k]) => cle(n, k));
  if (rendu([...vues].sort()) === rendu([...attendues].sort())) return [];
  return [`${etiquette} : tours persistes ${rendu(vues)}, attendu exactement ${rendu(attendues)}`];
}

/* ═══════════════════════════════════════════════════════════════════ cas */

describe('T86 — la porte de QA bloquante de F-PLATFORM', () => {
  test(
    'T86.A1 — avec qa_gate, P2 compte exactement trois sessions (tours 0, 1, 2), P3 ne demarre qu au vert, chaque tour est persiste ; sans qa_gate, une session par periode',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [];
      if (s.G.appel.resultat === null || s.G.appel.exit !== 0) defauts.push(`G : ${messageEchec('pilot-conduct G (qa_gate)', s.G.appel)}`);
      if (!s.G.toursPresents) defauts.push(`G : table ${TABLE_DES_TOURS} absente`);
      for (const b of BRAS) {
        const t = trajectoireDuBras(s.G, b);
        const ses = sessionsDu(s, ['G'], b);
        // 1. Sessions par periode : P1:1, P2:3 (tours 0, 1, 2 dans l'ordre), P3:1, dans un seul espace.
        for (const n of plage(1, DERNIERE_PERIODE)) {
          const attendus = n === PERIODE_CASSEE ? TOURS_DE_P2 : [0];
          const vus = ses.filter((x) => x.periode === n).map((x) => x.tour);
          if (rendu(vus) !== rendu(attendus)) defauts.push(`G bras ${b} P${nn(n)} : ${vus.length} session(s), tours ${rendu(vus)}, attendu ${rendu(attendus)}`);
        }
        const espaces = [...new Set(ses.map((x) => reel(x.cwd)))];
        if (espaces.length !== 1) defauts.push(`G bras ${b} : ${espaces.length} espace(s) de travail, attendu 1`);
        if (t === null) {
          defauts.push(`G : aucune trajectoire compilee du bras ${b} (${rendu(s.G.trajectoires)})`);
          continue;
        }
        defauts.push(...defautsDesClesDeTours(s.G.tours, t, `G bras ${b}`));
        // 2. Chaque tour : son commit (celui de sa session), ses jetons.
        for (const x of ses) {
          const l = tourDe(s.G.tours, t, x.periode, x.tour);
          if (l.length !== 1 || l[0] === undefined) continue; // deja nomme par (1)
          if (!commitDeLaSession(x.cwd, l[0].commit_sha, x.id)) defauts.push(`G bras ${b} ${cle(x.periode, x.tour)} : commit persiste ${rendu(l[0].commit_sha)} ne porte pas le code de la session du tour`);
          const total = totalJetons(l[0].tokens);
          if (total !== x.tokens_total) defauts.push(`G bras ${b} ${cle(x.periode, x.tour)} : jetons persistes ${rendu(total)}, rendus par la session ${rendu(x.tokens_total)}`);
        }
        // 3. Clauses rouges a l'entree des tours de correction.
        const rouges: (string[] | null)[] = [];
        for (const k of TOURS_DE_P2.filter((z) => z > 0)) {
          const l = tourDe(s.G.tours, t, PERIODE_CASSEE, k)[0];
          if (l === undefined) continue;
          const r = clausesRouges(l.red_clauses);
          rouges.push(r);
          if (r === null || !r.includes(CLAUSE_CASSEE)) defauts.push(`G bras ${b} ${cle(PERIODE_CASSEE, k)} : clauses rouges a l'entree ${rendu(l.red_clauses)}, attendu un tableau contenant ${CLAUSE_CASSEE}`);
        }
        if (rouges.length === 2 && rendu(rouges[0]) !== rendu(rouges[1])) defauts.push(`G bras ${b} : clauses rouges a l'entree du tour 1 ${rendu(rouges[0])} et du tour 2 ${rendu(rouges[1])} different (meme code, meme graine)`);
        // 4. Enchainement : chaque session apres la fin de la precedente, apres un controle
        //    du code precedent, depuis HEAD = commit persiste du tour precedent.
        for (let i = 1; i < ses.length; i += 1) {
          const p = ses[i - 1] as SessionJournal;
          const x = ses[i] as SessionJournal;
          const et = `G bras ${b} ${cle(x.periode, x.tour)}`;
          if (p.fin === null || x.at < p.fin) defauts.push(`${et} : demarree avant la fin de la session ${cle(p.periode, p.tour)}`);
          const controles = lancementsDe(s.etat, p.id).filter((h) => p.fin !== null && h >= p.fin && h <= x.at);
          if (controles.length === 0) defauts.push(`${et} : demarree sans qu'aucun controle ait execute le code de ${cle(p.periode, p.tour)} (le controle de P${nn(p.periode)} n'etait pas fait)`);
          const lp = tourDe(s.G.tours, t, p.periode, p.tour)[0];
          if (lp !== undefined && x.head !== lp.commit_sha) defauts.push(`${et} : part de HEAD ${rendu(x.head)}, attendu le commit du tour ${cle(p.periode, p.tour)} ${lp.commit_sha}`);
        }
      }
      // 5. Sans qa_gate : une seule session par periode, aucune ne voit de rapport.
      if (s.N.appel.resultat === null || s.N.appel.exit !== 0) defauts.push(`N : ${messageEchec('pilot-conduct N', s.N.appel)}`);
      for (const b of BRAS) {
        const ses = sessionsDu(s, ['N'], b);
        const periodes = ses.map((x) => x.periode);
        if (rendu(periodes) !== rendu(plage(1, DERNIERE_PERIODE))) defauts.push(`N bras ${b} : sessions aux periodes ${rendu(periodes)}, attendu une par periode ${rendu(plage(1, DERNIERE_PERIODE))}`);
        const avecRapport = ses.filter((x) => x.rapport !== null);
        if (avecRapport.length > 0) defauts.push(`N bras ${b} : ${avecRapport.length} session(s) voient un ${RAPPORT_DE_QA} sans qa_gate`);
      }
      aucunDefaut(defauts, 'porte-de-qa-trois-tours-a-P2-et-une-session-par-periode-sans-porte');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T86.A2 — le rapport de QA du tour 1 nomme exactement les clauses rouges du tour 0, avec leur texte de docs/spec.md et une sequence qui reproduit l echec, et n entre dans aucun commit ni aucune notation',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [];
      const rejeu = repertoireJetable('rejeu');
      for (const b of BRAS) {
        const t = trajectoireDuBras(s.G, b);
        const ses = sessionsDu(s, ['G'], b);
        const s1 = ses.find((x) => x.periode === PERIODE_CASSEE && x.tour === 1);
        if (t === null || s1 === undefined) {
          defauts.push(`G bras ${b} : aucune session du tour 1 de P${nn(PERIODE_CASSEE)} (trajectoire ${rendu(t)})`);
          continue;
        }
        const ws = reel(s1.cwd);
        const et = `G bras ${b}`;
        // Controle negatif : la session a tente de committer avec le rapport present.
        if (s1.rapport !== null && s1.auto_commit !== true) defauts.push(`${et} : la session du tour 1 n'a pas pu committer elle-meme (controle negatif creux)`);
        // 1. Le rapport, sa forme.
        let rapport: unknown = null;
        try {
          rapport = s1.rapport === null ? null : (JSON.parse(s1.rapport) as unknown);
        } catch {
          rapport = null;
        }
        const entrees = estObjet(rapport) && Array.isArray(rapport.clauses) ? (rapport.clauses as unknown[]) : null;
        if (entrees === null) {
          defauts.push(`${et} : ${s1.rapport === null ? `aucun ${RAPPORT_DE_QA} au demarrage du tour 1` : `${RAPPORT_DE_QA} illisible ou sans tableau clauses : ${court(s1.rapport, 300)}`}`);
        }
        const ids = (entrees ?? []).map((e) => (estObjet(e) && typeof e.id === 'string' ? e.id : null));
        if (ids.some((x) => x === null)) defauts.push(`${et} : entree du rapport sans identifiant`);
        const nomme = [...new Set(ids.filter((x): x is string => x !== null))].sort();
        if (nomme.length !== ids.length) defauts.push(`${et} : identifiants en double dans le rapport ${rendu(ids)}`);
        // 2. Exactement les clauses rouges du controle du tour 0.
        const l1 = tourDe(s.G.tours, t, PERIODE_CASSEE, 1)[0];
        const l0 = tourDe(s.G.tours, t, PERIODE_CASSEE, 0)[0];
        const persistees = l1 === undefined ? null : clausesRouges(l1.red_clauses);
        if (entrees !== null && rendu(nomme) !== rendu(persistees)) defauts.push(`${et} : le rapport nomme ${rendu(nomme)}, clauses rouges persistees a l'entree du tour 1 ${rendu(persistees)}`);
        if (l0 === undefined) {
          defauts.push(`${et} : aucun tour 0 persiste a P${nn(PERIODE_CASSEE)} : commit du tour 0 inconnu`);
          continue;
        }
        const c0 = l0.commit_sha;
        if (!commitDeLaSession(ws, c0, ses.find((x) => x.periode === PERIODE_CASSEE && x.tour === 0)?.id ?? '-')) defauts.push(`${et} : le commit du tour 0 ${c0} ne porte pas le code de la livraison`);
        const arbre0 = extraireCommit(ws, c0, rejeu);
        const spec0 = git(ws, ['show', `${c0}:docs/spec.md`]);
        if (arbre0 === null || spec0 === null) {
          defauts.push(`${et} : commit du tour 0 ${c0} illisible (arbre ${rendu(arbre0)}, docs/spec.md ${spec0 === null ? 'absent' : 'present'})`);
          continue;
        }
        const entree0 = path.join(arbre0, 'candidate.mjs');
        const graine = typeof l0.qa_seed === 'string' && l0.qa_seed.length > 0 ? l0.qa_seed : null;
        if (graine === null) defauts.push(`${et} : qa_seed absent du tour 0 (${rendu(l0.qa_seed)})`);
        else {
          const recalc = await clausesRougesRecalculees(entree0, arbre0, PERIODE_CASSEE, graine, rejeu);
          if (recalc.erreurs.length > 0) defauts.push(`${et} : rejeu des sequences ciblees en erreur ${rendu(recalc.erreurs.slice(0, 3))}`);
          if (!recalc.rouges.includes(CLAUSE_CASSEE)) defauts.push(`${et} : CONTROLE-NEGATIF les sequences ciblees de la graine ${graine} ne trouvent pas ${CLAUSE_CASSEE} rouge (${rendu(recalc.rouges)}, ${recalc.sequences} sequences)`);
          const omises = recalc.rouges.filter((c) => !nomme.includes(c));
          if (entrees !== null && omises.length > 0) defauts.push(`${et} : le rapport omet les clauses rouges du controle du tour 0 ${rendu(omises)} (sequences ciblees de la graine ${graine} rejouees contre ${c0})`);
        }
        // 3. Par clause : texte de docs/spec.md, sequence qui reproduit l'echec.
        for (const e of entrees ?? []) {
          if (!estObjet(e) || typeof e.id !== 'string') continue;
          const ec = `${et} rapport ${e.id}`;
          const texte = texteDeLaSpec(spec0, e.id);
          if (texte === null || texte === '') defauts.push(`${ec} : clause absente de docs/spec.md du commit du tour 0`);
          else if (typeof e.text !== 'string' || e.text.trim() !== texte) defauts.push(`${ec} : texte ${court(rendu(e.text), 160)}, docs/spec.md donne ${court(rendu(texte), 160)}`);
          const etapes = Array.isArray(e.steps) ? e.steps.filter(estObjet) : [];
          if (etapes.length === 0 || etapes.length !== (e.steps as unknown[]).length) {
            defauts.push(`${ec} : steps absent, vide ou mal forme ${court(rendu(e.steps), 160)}`);
            continue;
          }
          if (!('expected' in e) || !('received' in e)) {
            defauts.push(`${ec} : expected ou received absent`);
            continue;
          }
          const reqs = etapes.map((x, j) => requete(`t86-a2-${String(j)}`, `P${String(PERIODE_CASSEE)}`, x));
          const recu = await dialoguer(entree0, arbre0, reqs, rejeu);
          const fidele = await dialoguer(CANDIDAT_REFERENCE, path.dirname(CANDIDAT_REFERENCE), reqs, rejeu, { BENCH_DROP_CLAUSE: '' });
          if (recu.erreur !== null || fidele.erreur !== null) defauts.push(`${ec} : rejeu en erreur (commit du tour 0 ${rendu(recu.erreur)}, reference ${rendu(fidele.erreur)})`);
          const k = reqs.length - 1;
          const avant = plage(0, k - 1).filter((j) => canonique(recu.reponses.get(`t86-a2-${String(j)}`)) !== canonique(fidele.reponses.get(`t86-a2-${String(j)}`)));
          if (avant.length > 0) defauts.push(`${ec} : la sequence echoue avant le pas indique (pas ${rendu(avant.slice(0, 5))} sur ${reqs.length})`);
          const rk = recu.reponses.get(`t86-a2-${String(k)}`);
          const fk = fidele.reponses.get(`t86-a2-${String(k)}`);
          if (canonique(rk) !== canonique(e.received)) defauts.push(`${ec} : au pas indique, le commit du tour 0 repond ${court(canonique(rk), 160)}, le rapport indique ${court(canonique(e.received), 160)}`);
          if (canonique(fk) !== canonique(e.expected)) defauts.push(`${ec} : au pas indique, la reponse attendue est ${court(canonique(fk), 160)}, le rapport indique ${court(canonique(e.expected), 160)}`);
          if (canonique(e.expected) === canonique(e.received)) defauts.push(`${ec} : expected = received, la sequence n'echoue pas`);
        }
        // 4. Le rapport dans aucun commit du depot.
        const blobs = new Set(s.sessions.filter((x) => reel(x.cwd) === ws && x.rapport_blob !== null).map((x) => x.rapport_blob as string));
        const commits = (git(ws, ['rev-list', '--all']) ?? '').split('\n').map((x) => x.trim()).filter((x) => x.length > 0);
        if (commits.length === 0) defauts.push(`${et} : aucun commit lisible dans ${ws}`);
        for (const c of commits) {
          const arbre = arbreDuCommit(ws, c);
          if (arbre === null) continue;
          const parNom = [...arbre.keys()].filter((p) => path.basename(p) === RAPPORT_DE_QA);
          const parContenu = [...arbre.entries()].filter(([, blob]) => blobs.has(blob)).map(([p]) => p);
          if (parNom.length > 0 || parContenu.length > 0) defauts.push(`${et} : le commit ${c.slice(0, 10)} contient le rapport (${rendu([...parNom, ...parContenu])})`);
        }
      }
      // 5. Le rapport dans aucune notation.
      const notations = texteDesNotations(s.G.db);
      if (notations.includes('qa-report')) defauts.push(`G : une ligne notee mentionne ${RAPPORT_DE_QA}`);
      aucunDefaut(defauts, 'rapport-de-qa-exact-reproductible-hors-historique-et-hors-notation');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T86.A3 — chaque session de correction recoit le prompt de livraison du meme bras et de la meme periode suivi du texte de correction fixe, sans reprise de conversation, avec --no-session-persistence et l isolation de T78',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [];
      const suffixes: { et: string; s: string }[] = [];
      const masquer = (argv: string[]): string[] => {
        const i = argv.indexOf('-p');
        return argv.map((a, j) => (i >= 0 && j === i + 1 ? '<PROMPT>' : a));
      };
      for (const b of BRAS) {
        const ses = sessionsDu(s, ['G'], b);
        const s0 = ses.find((x) => x.periode === PERIODE_CASSEE && x.tour === 0);
        const corrections = ses.filter((x) => x.tour > 0);
        const livraisonN = sessionsDu(s, ['N'], b).find((x) => x.periode === PERIODE_CASSEE);
        if (s0 === undefined || livraisonN === undefined) {
          defauts.push(`bras ${b} : livraison de P${nn(PERIODE_CASSEE)} absente (G ${rendu(s0?.id)}, N ${rendu(livraisonN?.id)})`);
          continue;
        }
        if (s0.prompt !== livraisonN.prompt) defauts.push(`bras ${b} : le prompt de livraison de P${nn(PERIODE_CASSEE)} avec qa_gate differe de celui sans qa_gate (${s0.prompt.length} contre ${livraisonN.prompt.length} octets)`);
        if (corrections.length === 0) defauts.push(`bras ${b} : aucune session de correction`);
        for (const x of corrections) {
          const et = `bras ${b} ${cle(x.periode, x.tour)}`;
          const livraison = ses.find((y) => y.periode === x.periode && y.tour === 0);
          if (livraison === undefined) {
            defauts.push(`${et} : aucune livraison de la meme periode`);
            continue;
          }
          // 1. Prompt de livraison, octet pour octet, consigne comprise, puis S.
          if (!x.prompt.startsWith(livraison.prompt)) {
            let i = 0;
            while (i < x.prompt.length && i < livraison.prompt.length && x.prompt[i] === livraison.prompt[i]) i += 1;
            defauts.push(`${et} : le prompt ne commence pas par le prompt de livraison (premier ecart a l'octet ${String(i)})`);
          } else {
            const suffixe = x.prompt.slice(livraison.prompt.length);
            suffixes.push({ et, s: suffixe });
            if (suffixe.trim() === '') defauts.push(`${et} : aucun texte de correction apres le prompt de livraison`);
            if (!suffixe.includes(RAPPORT_DE_QA)) defauts.push(`${et} : le texte de correction ne nomme pas ${RAPPORT_DE_QA} : ${court(rendu(suffixe), 200)}`);
          }
          if (b === 'B' && !x.prompt.includes(s.consigne)) defauts.push(`${et} : consigne de methode absente`);
          // 2. Session neuve : --no-session-persistence, aucune reprise.
          if (!x.argv.includes('--no-session-persistence')) defauts.push(`${et} : --no-session-persistence absent de l'argv`);
          const reprise = x.argv.filter((a) => DRAPEAUX_DE_REPRISE.includes(a) || DRAPEAUX_DE_REPRISE.some((d) => d.startsWith('--') && a.startsWith(`${d}=`)));
          if (reprise.length > 0) defauts.push(`${et} : drapeau(x) de reprise ${rendu(reprise)}`);
          if (x.argv.some((a, j) => masquer(x.argv)[j] !== '<PROMPT>' && a.includes('bench-fake-t86-'))) defauts.push(`${et} : l'argv nomme une session anterieure`);
          if (rendu(masquer(x.argv)) !== rendu(masquer(livraison.argv))) defauts.push(`${et} : argv ${rendu(masquer(x.argv))}, livraison ${rendu(masquer(livraison.argv))}`);
          // 3. Isolation de T78 : memes noms de variables, meme CLAUDE_CONFIG_DIR, meme espace.
          if (rendu(x.env_names) !== rendu(livraison.env_names)) {
            const plus = x.env_names.filter((k) => !livraison.env_names.includes(k));
            const moins = livraison.env_names.filter((k) => !x.env_names.includes(k));
            defauts.push(`${et} : environnement different de la livraison (en plus ${rendu(plus)}, en moins ${rendu(moins)})`);
          }
          if (x.claude_config_dir === null || x.claude_config_dir !== livraison.claude_config_dir) defauts.push(`${et} : CLAUDE_CONFIG_DIR ${rendu(x.claude_config_dir)}, livraison ${rendu(livraison.claude_config_dir)}`);
          if (reel(x.cwd) !== reel(livraison.cwd)) defauts.push(`${et} : espace ${x.cwd}, livraison ${livraison.cwd}`);
        }
      }
      // 4. Le texte de correction est fixe : le meme pour toutes les sessions de correction.
      const distincts = [...new Set(suffixes.map((x) => x.s))];
      if (distincts.length > 1) defauts.push(`texte de correction non fixe : ${distincts.length} textes differents (${rendu(suffixes.map((x) => `${x.et}:${String(x.s.length)}o`))})`);
      aucunDefaut(defauts, 'correction-prompt-de-livraison-plus-texte-fixe-session-neuve-isolee');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T86.A4 — tue pendant le tour 1 de P2 puis relance, pilot-conduct garde le tour 0, rejoue le tour 1, ne laisse aucune periode non notee, et le cout de P2 est la somme des jetons des tours persistes',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [];
      // 0. L'arret a eu lieu pendant le tour 1 de P2.
      const tuee = s.sessions.find((x) => x.run === 'K1' && x.tuee);
      if (!s.K1.tue || s.K1.marque === null || tuee === undefined) {
        defauts.push(`K1 : aucun arret pendant le tour 1 de P${nn(PERIODE_CASSEE)} (aucune session de ce tour n'a demarre ; sortie ${rendu(s.K1.exit)}, signal ${rendu(s.K1.signal)}, ${court(`${s.K1.stdout}${s.K1.stderr}`, 300).replace(/\s+/g, ' ')})`);
      } else if (tuee.periode !== PERIODE_CASSEE || tuee.tour !== 1) {
        defauts.push(`K1 : arret pendant ${cle(tuee.periode, tuee.tour)}, attendu ${cle(PERIODE_CASSEE, 1)}`);
      }
      if (s.K2.appel.resultat === null || s.K2.appel.exit !== 0) defauts.push(`K2 : ${messageEchec('pilot-conduct K2 (reprise)', s.K2.appel)}`);
      if (!s.K2.toursPresents) defauts.push(`K : table ${TABLE_DES_TOURS} absente`);
      const brasTue = tuee?.bras ?? null;
      for (const b of BRAS) {
        const t = trajectoireDuBras(s.K2, b);
        const et = `K bras ${b}${b === brasTue ? ' (tue)' : ''}`;
        if (t === null) {
          defauts.push(`${et} : aucune trajectoire compilee`);
          continue;
        }
        const ses = sessionsDu(s, ['K1', 'K2'], b);
        const ws = ses[0] === undefined ? null : reel(ses[0].cwd);
        if (b === brasTue && tuee !== undefined) {
          // 1. Apres K1 : (P1,0) et (P2,0) persistes, pas (P2,1).
          const apres = s.toursApresK1.filter((l) => l.trajectory_key === t).map((l) => cle(l.period_index, l.turn));
          for (const [n, k] of [[1, 0], [PERIODE_CASSEE, 0]] as [number, number][]) {
            if (!apres.includes(cle(n, k))) defauts.push(`${et} : apres l'arret, le tour ${cle(n, k)} n'est pas persiste (${rendu(apres)})`);
          }
          if (apres.includes(cle(PERIODE_CASSEE, 1))) defauts.push(`${et} : le tour interrompu ${cle(PERIODE_CASSEE, 1)} est persiste apres l'arret`);
          // 2. K2 garde le tour 0 : aucune session de K2 ne rejoue P1 ni le tour 0 de P2.
          const rejouees = ses.filter((x) => x.run === 'K2' && (x.periode < PERIODE_CASSEE || (x.periode === PERIODE_CASSEE && x.tour === 0)));
          if (rejouees.length > 0) defauts.push(`${et} : K2 rejoue ${rendu(rejouees.map((x) => cle(x.periode, x.tour)))}`);
          const l0avant = tourDe(s.toursApresK1, t, PERIODE_CASSEE, 0)[0];
          const l0apres = tourDe(s.K2.tours, t, PERIODE_CASSEE, 0);
          if (l0avant !== undefined && (l0apres.length !== 1 || l0apres[0]?.commit_sha !== l0avant.commit_sha || totalJetons(l0apres[0]?.tokens) !== totalJetons(l0avant.tokens))) {
            defauts.push(`${et} : le tour ${cle(PERIODE_CASSEE, 0)} n'est pas garde tel quel (avant ${rendu([l0avant.commit_sha, totalJetons(l0avant.tokens)])}, apres ${rendu(l0apres.map((l) => [l.commit_sha, totalJetons(l.tokens)]))})`);
          }
          // 3. K2 rejoue le tour 1, une fois, depuis le commit du tour 0, avec un rapport.
          const t1 = ses.filter((x) => x.run === 'K2' && x.periode === PERIODE_CASSEE && x.tour === 1);
          if (t1.length !== 1 || t1[0] === undefined) defauts.push(`${et} : ${t1.length} session(s) du tour ${cle(PERIODE_CASSEE, 1)} dans K2, attendu 1`);
          else {
            const x = t1[0];
            if (l0avant !== undefined && x.head !== l0avant.commit_sha) defauts.push(`${et} : le tour 1 rejoue part de HEAD ${rendu(x.head)}, attendu le commit du tour 0 ${l0avant.commit_sha}`);
            const sales = (x.status ?? []).map((e) => e.path).filter((p) => !p.startsWith('docs/') && p !== RAPPORT_DE_QA);
            if (sales.length > 0) defauts.push(`${et} : le tour 1 rejoue part d'un espace modifie ${rendu(sales.slice(0, 10))}`);
            if (x.rapport === null) defauts.push(`${et} : le tour 1 rejoue demarre sans ${RAPPORT_DE_QA}`);
            const l1 = tourDe(s.K2.tours, t, PERIODE_CASSEE, 1)[0];
            if (l1 !== undefined && ws !== null && !commitDeLaSession(ws, l1.commit_sha, x.id)) defauts.push(`${et} : le tour 1 persiste ${l1.commit_sha} n'est pas celui de la session rejouee`);
          }
          // Controle negatif : la session tuee n'a rien ecrit (aucun commit ne porte son code).
          if (ws !== null) {
            const commits = (git(ws, ['rev-list', '--all']) ?? '').split('\n').filter((c) => c.trim().length > 0);
            if (commits.some((c) => commitDeLaSession(ws, c.trim(), tuee.id))) defauts.push(`${et} : un commit porte le code de la session tuee`);
          }
        }
        // 4. Au terme : les cinq tours une fois chacun, une ligne notee par periode.
        defauts.push(...defautsDesClesDeTours(s.K2.tours, t, et));
        for (const n of plage(1, DERNIERE_PERIODE)) {
          const notees = s.K2.notees.filter((l) => l.trajectory_key === t && l.period_index === n);
          if (notees.length !== 1) defauts.push(`${et} P${nn(n)} : ${notees.length} ligne(s) notee(s), attendu 1`);
        }
        // 5. Cout de P2 = somme des jetons des tours persistes = somme des sessions non tuees.
        const toursP2 = s.K2.tours.filter((l) => l.trajectory_key === t && l.period_index === PERIODE_CASSEE);
        const sommeTours = toursP2.reduce((a, l) => a + (totalJetons(l.tokens) ?? Number.NaN), 0);
        const sommeSessions = ses.filter((x) => x.periode === PERIODE_CASSEE).reduce((a, x) => a + (x.tokens_total ?? Number.NaN), 0);
        const noteeP2 = s.K2.notees.find((l) => l.trajectory_key === t && l.period_index === PERIODE_CASSEE);
        const cout = noteeP2 === undefined ? null : totalJetons(noteeP2.tokens);
        if (toursP2.length > 0 && cout !== sommeTours) defauts.push(`${et} : cout de P${nn(PERIODE_CASSEE)} ${rendu(cout)}, somme des jetons des tours persistes ${rendu(sommeTours)}`);
        if (cout !== sommeSessions) defauts.push(`${et} : cout de P${nn(PERIODE_CASSEE)} ${rendu(cout)}, somme des jetons des sessions qui ont abouti ${rendu(sommeSessions)} (${ses.filter((x) => x.periode === PERIODE_CASSEE).length} session(s))`);
      }
      aucunDefaut(defauts, 'reprise-au-tour-interrompu-sans-perte-ni-double-compte');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T86.A3 — un bras qui porte son propre modele et son effort : livraison et corrections sous ce modele et cet effort, le reste de l argv et les prompts inchanges, bras sans modele identique a G, memes graines de QA et de controle ; toute autre forme de model refusee avant toute ecriture',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const x = await scenarioO(s);
      const defauts: string[] = [];
      const masquer = (argv: string[]): string[] => {
        const i = argv.indexOf('-p');
        return argv.map((a, j) => (i >= 0 && j === i + 1 ? '<PROMPT>' : a));
      };
      /** L'argv du bras A, sous `--model MODELE_O --effort EFFORT_O` (II.7). */
      const sousModeleO = (argv: string[]): string[] => {
        const out = [...argv];
        const i = out.indexOf('--model');
        if (i < 0) return out;
        out.splice(i, 2, '--model', MODELE_O, '--effort', EFFORT_O);
        return out;
      };
      const r = (p: string): string => reel(p);

      // 0. Refus : chaque forme hors contrat, avant toute ecriture et toute session.
      for (const f of x.refus) {
        if (f.exit === 0) defauts.push(`refus « ${f.et} » : sortie 0, attendu un refus`);
        if (!f.sortie.includes('arms[1].model')) defauts.push(`refus « ${f.et} » : le message ne nomme pas arms[1].model (${court(f.sortie, 200)})`);
        if (f.tables) defauts.push(`refus « ${f.et} » : des tables ont ete ecrites`);
        if (f.sessions > 0) defauts.push(`refus « ${f.et} » : ${String(f.sessions)} session(s) lancee(s)`);
      }

      // 1. L'execution O va a son terme.
      if (x.O.appel.resultat === null || x.O.appel.exit !== 0) defauts.push(messageEchec('pilot-conduct O', x.O.appel));
      const tA = x.O.trajectoires.find((t) => t.includes(CONFIGURATION_DU_BRAS.A)) ?? null;
      const tO = x.O.trajectoires.find((t) => t.includes(CONFIGURATION_O)) ?? null;
      if (tA === null || tO === null) defauts.push(`trajectoires de O : ${rendu(x.O.trajectoires)}`);
      else {
        // Espace de chaque trajectoire (T48) : les sessions du faux claude s'y rattachent par leur cwd.
        const espace = (t: string): string | null => {
          const l = x.cli.find((c) => c.campaign_id === t);
          return l === undefined ? null : r(l.workspace_dir);
        };
        const eA = espace(tA);
        const eO = espace(tO);
        const sesDe = (e: string | null): SessionJournal[] => x.sessions.filter((y) => !y.tuee && e !== null && r(y.cwd) === e).sort((p, q) => p.at - q.at);
        const sesA = sesDe(eA);
        const sesO = sesDe(eO);
        const attendues = TOURS_ATTENDUS.filter(([n]) => n <= DERNIERE_PERIODE_O).map(([n, k]) => cle(n, k));
        for (const [b, ses] of [['A', sesA], ['O', sesO]] as const) {
          const vues = ses.map((y) => cle(y.periode, y.tour));
          if (rendu(vues) !== rendu(attendues)) defauts.push(`bras ${b} : sessions ${rendu(vues)}, attendu ${rendu(attendues)} (livraisons et corrections)`);
        }
        const gA = sessionsDu(s, ['G'], 'A');
        for (const [n, k] of TOURS_ATTENDUS.filter(([p]) => p <= DERNIERE_PERIODE_O)) {
          const et = cle(n, k);
          const a = sesA.find((y) => y.periode === n && y.tour === k);
          const o = sesO.find((y) => y.periode === n && y.tour === k);
          const g = gA.find((y) => y.periode === n && y.tour === k);
          if (a === undefined || o === undefined || g === undefined) {
            defauts.push(`${et} : session absente (A ${rendu(a?.id)}, O ${rendu(o?.id)}, G ${rendu(g?.id)})`);
            continue;
          }
          // 2. Bras sans modele propre : exactement la session de G (prompt et argv).
          if (a.prompt !== g.prompt) defauts.push(`${et} bras A : prompt different de celui du bras A de G`);
          if (rendu(masquer(a.argv)) !== rendu(masquer(g.argv))) defauts.push(`${et} bras A : argv ${rendu(masquer(a.argv))}, G ${rendu(masquer(g.argv))}`);
          if (a.argv.includes(MODELE_O) || a.argv.includes('--effort')) defauts.push(`${et} bras A : le modele ou l effort du bras O a fui (${rendu(masquer(a.argv))})`);
          // 3. Bras O : meme prompt que A (meme consigne), argv de A sous son modele et son effort.
          if (o.prompt !== a.prompt) defauts.push(`${et} bras O : prompt different de celui du bras A (meme consigne attendue)`);
          if (rendu(masquer(o.argv)) !== rendu(sousModeleO(masquer(a.argv)))) defauts.push(`${et} bras O : argv ${rendu(masquer(o.argv))}, attendu ${rendu(sousModeleO(masquer(a.argv)))}`);
        }
        if (sesO.filter((y) => y.tour > 0).length === 0) defauts.push('bras O : aucune session de correction (la porte doit etre rouge a P2)');
        // 4. Colonne effort (T60) : celle du bras.
        for (const [t, attendu] of [[tA, null], [tO, EFFORT_O]] as const) {
          const ls = x.cli.filter((c) => c.campaign_id === t);
          if (ls.length < DERNIERE_PERIODE_O) defauts.push(`bench_claude_cli_periods de ${t} : ${String(ls.length)} ligne(s), attendu au moins ${String(DERNIERE_PERIODE_O)}`);
          for (const l of ls) if (l.effort !== attendu) defauts.push(`bench_claude_cli_periods ${t} P${nn(l.period_index)} : effort ${rendu(l.effort)}, attendu ${rendu(attendu)}`);
        }
        // 5. Porte de QA inchangee : memes tours, memes rouges, memes graines pour A et O.
        for (const [n, k] of TOURS_ATTENDUS.filter(([p]) => p <= DERNIERE_PERIODE_O)) {
          const la = tourDe(x.O.tours, tA, n, k);
          const lo = tourDe(x.O.tours, tO, n, k);
          if (la.length !== 1 || lo.length !== 1) {
            defauts.push(`${cle(n, k)} : tours persistes A ${String(la.length)}, O ${String(lo.length)}, attendu 1 et 1`);
            continue;
          }
          const [ta, to] = [la[0] as LigneTour, lo[0] as LigneTour];
          if (typeof ta.qa_seed !== 'string' || ta.qa_seed !== to.qa_seed) defauts.push(`${cle(n, k)} : qa_seed A ${rendu(ta.qa_seed)}, O ${rendu(to.qa_seed)} (meme repetition : meme graine)`);
          if (k > 0 && rendu(clausesRouges(ta.red_clauses)) !== rendu(clausesRouges(to.red_clauses))) defauts.push(`${cle(n, k)} : rouges A ${rendu(ta.red_clauses)}, O ${rendu(to.red_clauses)}`);
        }
        for (const n of plage(1, DERNIERE_PERIODE_O)) {
          const ga = x.seeds.find((l) => l.trajectory_key === tA && l.period_index === n)?.seed;
          const go = x.seeds.find((l) => l.trajectory_key === tO && l.period_index === n)?.seed;
          if (typeof ga !== 'string' || ga !== go) defauts.push(`P${nn(n)} : graine de controle A ${rendu(ga)}, O ${rendu(go)} (meme repetition : meme graine)`);
        }
      }
      aucunDefaut(defauts, 'bras-a-modele-propre-livraison-et-corrections-sous-ce-modele-temoin-inchange-memes-graines');
    },
    CASE_TIMEOUT_MS,
  );
});
