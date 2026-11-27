/**
 * acceptance/T91.spec.ts — suite d'acceptation de la tache T91.
 *
 * Cas requis (verification/cases.extensions.lock.json, gele) :
 *   T91.A1 behaviour — lance par `bench pilot-conduct --provider claude-cli
 *                      --live` avec le faux executable `claude` sur deux bras
 *                      dont un seul declare `test_hook`, le faux candidat qui
 *                      appelle `npm test` voit, dans le bras a hook, son appel
 *                      bloque avec le message attendu, un message d'echec qui
 *                      nomme chaque test en echec quand sa suite echoue et le
 *                      message « N/N passent » quand elle passe, sans que la
 *                      commande soit executee par la session, et, dans l'autre
 *                      bras, la commande executee normalement
 *   T91.A2 behaviour — le hook n'intercepte que les commandes de tests
 *                      reconnues, y compris chainees avec d'autres commandes (la
 *                      commande entiere est alors bloquee et le message le dit),
 *                      laisse passer toute autre commande, borne son message a la
 *                      taille fixee, et ne lance jamais les tests de la porte
 *   T91.A3 behaviour — le fichier de configuration du hook est absent de chaque
 *                      commit du candidat et retabli a l'identique avant chaque
 *                      session meme si le candidat l'a modifie, la liste des
 *                      outils de toute session contient `Task`, et le grand livre
 *                      compte chaque appel intercepte avec sa duree, son issue et
 *                      ses commandes chainees perdues
 *   T91.A4 behaviour — dans tous les bras, une session qui ecrit des fichiers
 *                      dans la memoire automatique ou dans les sorties d'outils
 *                      sauvegardees de la configuration de sa trajectoire ne
 *                      laisse aucun de ces fichiers a la session suivante,
 *                      livraison ou correction, et la configuration de la
 *                      trajectoire desactive la memoire automatique
 *
 * ─────────────────────────────────────────────────────────────────────── I
 * D'OU CETTE SUITE TIENT CE QU'ELLE OBSERVE
 *
 * T91 est une tache d'extension ; son `spec_source` epingle ADR-027 L204-210
 * (bloc T91, cas A4 ajoute par l'historique du 13/11/2026). Le contrat derive :
 *   - d'ADR-027 decision 4 (hook PreToolUse sur Bash, installe par le moteur
 *     dans `.claude/settings.json` de l'espace, hors des fichiers que le
 *     candidat a le droit de modifier ; commandes reconnues ; suite DU
 *     candidat executee hors du contexte ; blocage systematique `deny` + sortie
 *     0 ; message court et borne ; « Tests exécutés par le hook : N/N
 *     passent. » ; rappel des commandes chainees ; jamais les tests de la
 *     porte ; telemetrie des appels interceptes), decision 5 (Task dans la
 *     liste explicite des outils, identique dans les trois bras) et de
 *     l'historique (memoire automatique coupee, `memory` et sorties d'outils
 *     videes avant chaque session) ;
 *   - des faits 1 a 4, 7 et 8 d'ADR-027 et des mesures de l'orchestrateur sur la
 *     CLI reelle 2.1.323, que le faux `claude` reproduit : le hook est lu dans
 *     `<espace>/.claude/settings.json` meme avec un CLAUDE_CONFIG_DIR isole ; il
 *     bloque par stdout `{"hookSpecificOutput":{"hookEventName":"PreToolUse",
 *     "permissionDecision":"deny","permissionDecisionReason":<message>}}` et
 *     sortie 0 (sortie 2 bloque aussi, sortie 1 ne bloque pas ; la decision
 *     retenue est deny + 0) ; le blocage porte sur la commande Bash ENTIERE ;
 *     l'outil de sous-agents s'appelle `Task` ; la memoire automatique se coupe
 *     par `"autoMemoryEnabled": false` du settings.json de CLAUDE_CONFIG_DIR ;
 *     elle vit sous `projects/<projet>/memory/`, et les sorties d'outils
 *     sauvegardees sous `projects/<projet>/<session>/tool-results/` (lu dans le
 *     binaire 2.1.323 sans l'executer : `join(<projet>, <session>,
 *     "tool-results")`) ; un appel bloque par un hook n'a pas d'evenement OTEL
 *     `tool_result`, il apparait par `hook_execution_start` /
 *     `hook_execution_complete` (attributs texte) et un `tool_decision`
 *     `reject` de source `hook` ;
 *   - des suites PROUVEES dont elle reprend le socle sans le reinventer :
 *     acceptance/T90.spec.ts (faux `claude` et sa garde de PATH, module de
 *     derivation, journal par session, tables du grand livre, telemetrie par le
 *     settings.json de CLAUDE_CONFIG_DIR), acceptance/T86.spec.ts (porte de QA,
 *     correction par `qa-report.json`, journal des demarrages de
 *     `candidate.mjs`), acceptance/T89.spec.ts et acceptance/T78.spec.ts
 *     (environnement de session inchange).
 * Aveuglement PROCEDURAL (ADR-001) : aucune implementation de T91 n'existait a
 * l'ecriture. L'auteur a lu, en lecture seule, le lanceur EXISTANT
 * (run-period-claude-cli : ensureClaudeConfigDir, commitWorkspace,
 * launchCandidateSessionWithLedger ; pilot-arms : champs ignores des bras) pour
 * savoir ou vit la configuration de la trajectoire ; aucune valeur attendue
 * n'en est tiree. La liste d'outils de reference est celle enregistree avant T90
 * (acceptance/fixtures/claude-cli/t90-argv-sans-t90.json).
 *
 * ─────────────────────────────────────────────────────────────────────── II
 * CONTRAT FIXE ICI POUR L'IMPLEMENTEUR (ADR-027 ne fixe pas de noms)
 *
 * 1. MANIFESTE. Champ ADDITIF de `bench.pilot.manifest/1`, PAR BRAS :
 *    `arms[i].test_hook: true` installe le hook pour les sessions de ce bras
 *    (livraison ET correction). Absent ou `false` : aucun hook, nulle part.
 *
 * 2. EMPLACEMENTS.
 *    - Le hook est declare dans `<espace>/.claude/settings.json`, et NULLE PART
 *      AILLEURS (ni `$CLAUDE_CONFIG_DIR/settings.json`, ni
 *      `.claude/settings.local.json`) : `{"hooks":{"PreToolUse":[{"matcher":
 *      "Bash","hooks":[{"type":"command","command":"<commande>"}]}]}}` (d'autres
 *      cles admises ; un matcher qui reconnait `Bash` suffit).
 *    - Le SCRIPT du hook est installe par le moteur HORS de l'espace de travail
 *      (aucun chemin sous l'espace, `.git` compris) : `<commande>` nomme au moins
 *      un fichier existant par chemin ABSOLU hors de l'espace, et ne mentionne
 *      ni le chemin de l'espace ni `CLAUDE_PROJECT_DIR`.
 *    - `.claude/settings.json` n'entre dans AUCUN commit de l'espace (ni celui de
 *      fin de session du banc, ni un `git add -A && git commit` du candidat) :
 *      aucun chemin sous `.claude/` dans aucun commit. Il est RETABLI A
 *      L'IDENTIQUE avant chaque session (octet pour octet, le meme texte pour
 *      toutes les sessions de la trajectoire), que le candidat l'ait supprime
 *      ou reecrit.
 *    - DURCISSEMENT (ajout, rien n'est retire) : les REGLAGES LOCAUX du projet,
 *      `<espace>/.claude/settings.local.json`, sont ABSENTS au demarrage de
 *      chaque session (livraison et correction), dans TOUS les bras : le banc
 *      les supprime s'ils ont ete crees (par le candidat, ou par une session
 *      qui les aurait laisses). Raison : la CLI y lit aussi des reglages, dont
 *      `"disableAllHooks": true` (cle presente dans le binaire 2.1.323, lue sans
 *      l'executer), qui couperait le hook du projet ; un candidat qui l'ecrit
 *      voit quand meme son appel de tests intercepte a la session suivante.
 *
 * 3. COMMANDES RECONNUES. La commande Bash est decoupee en maillons sur `&&`,
 *    `||`, `;`, `|` et les fins de ligne (hors guillemets), chaque maillon
 *    rogne. EVOLUTION TRACEE SC-012 (ajout) : un HEREDOC (`<<MOT`, `<<'MOT'`,
 *    `<<"MOT"`, `<<-MOT` ; pas `<<<`) ouvert hors guillemets fait partie du
 *    maillon qui l'ouvre, CORPS COMPRIS : a la fin de la ligne d'ouverture, les
 *    lignes suivantes jusqu'a la ligne egale au delimiteur (precedee de
 *    tabulations pour `<<-`) sont ajoutees a ce maillon (rogne a droite),
 *    jointes par '\n', ligne delimiteuse comprise ; aucun separateur n'agit dans le corps. Les
 *    separateurs du reste de la ligne d'ouverture (`cat > f <<'EOF' && npm
 *    test`) separent toujours. Un maillon est une commande de tests s'il
 *    correspond a
 *      /\bnpm (run )?test\b|\bnode --test\b|\bnpx (vitest|jest)\b/
 *    (la regle `Bash:tests` de T90 II.3). Une commande dont AUCUN maillon n'est
 *    reconnu passe : sortie 0 sans decision `deny` (stdout vide ou JSON sans
 *    `deny`), suite non lancee. Sinon le hook BLOQUE TOUJOURS la commande
 *    entiere (sortie 0, stdout JSON `hookSpecificOutput` : `hookEventName`
 *    'PreToolUse', `permissionDecision` 'deny', `permissionDecisionReason` = le
 *    message) ; les autres maillons ne sont pas lances.
 *
 * 4. EXECUTION. Le hook execute LUI-MEME le maillon de tests reconnu, tel
 *    qu'ecrit, avec `sh -c`, dans l'espace du candidat, avec l'environnement de
 *    la session (et, a partir de T93, celui de son service), avant de rendre
 *    sa decision : c'est la suite DU CANDIDAT. Il ne lance jamais les tests de la
 *    porte (aucun demarrage de `candidate.mjs` par le banc pendant un hook).
 *
 * 5. MESSAGE (fixe et exact ; lignes jointes par '\n', sans '\n' final) :
 *      ligne 1, suite verte : `Tests exécutés par le hook : N/N passent.`
 *      ligne 1, suite rouge : `Tests exécutés par le hook : F/N échouent.`
 *      puis, par test en echec, dans l'ordre du rapport du lanceur :
 *        `- <nom du test> : attendu <attendu>, obtenu <obtenu>`
 *        (valeurs comme le lanceur les rapporte ; ici des entiers, en decimal ;
 *        pour node:test, les champs `expected` / `actual` de son rapport TAP) ;
 *      si des lignes d'echec sont omises (borne) :
 *        `- … et K autre(s) échec(s) non détaillé(s).`
 *      si la commande a d'autres maillons que le maillon de tests :
 *        `Commandes chaînées non lancées, à lancer à part : `c1`, `c2`.`
 *        (chaque maillon entre accents graves, dans l'ordre, separes par ', ').
 *    BORNE : 1500 octets UTF-8. La ligne 1 et la ligne des commandes chainees
 *    sont toujours presentes ; on garde le plus grand prefixe des lignes
 *    d'echec tel que le message complet (ligne de troncature comprise, avec son
 *    K) tienne dans la borne.
 *
 * 6. GRAND LIVRE (base de `--postgres-database`, en coherence avec T90 II.2) :
 *    table `bench_test_hook_calls`, UNE LIGNE PAR APPEL INTERCEPTE, aucune pour un
 *    appel non intercepte ni dans un bras sans hook. Noms de colonnes EXACTS :
 *      session_id   — le `session_id` de `system/init` (celui des tables T90) ;
 *      tool_use_id  — le `tool_use_id` recu par le hook sur stdin ;
 *      command      — la commande Bash entiere ;
 *      test_command — le maillon de tests reconnu, rogne ;
 *      chained_lost — tableau JSON des autres maillons, dans l'ordre ([] si
 *                     aucun) : les commandes chainees perdues ;
 *      outcome      — 'pass' (suite verte) ou 'fail' (au moins un echec) ;
 *      tests_total, tests_failed — N et F du message ;
 *      duration_ms  — duree d'execution de la suite par le hook, entier >= 1 ;
 *      message      — le message rendu, octet pour octet.
 *    Le grand livre de T90 reste juste : chaque session du candidat (deux bras)
 *    est `reconcilie` dans `bench_token_ledger_sessions`, et l'appel Bash
 *    intercepte a sa ligne dans `bench_token_ledger_tools` (categorie
 *    `Bash:tests`, `request_id` de son appel emetteur) bien qu'il n'ait pas de
 *    `tool_result` OTEL.
 *
 * 7. OUTILS. `--allowedTools` de TOUTE session du candidat (tous bras, livraison
 *    et correction) = la liste d'avant T90 (`Read,Grep,Glob,Edit,Write,Bash`)
 *    plus `Task`, chaque outil une fois. EVOLUTION TRACEE SC-011 : toute session
 *    porte aussi `--tools` EXACTEMENT une fois, avec EXACTEMENT la meme chaine
 *    que la valeur de `--allowedTools` (meme liste, meme ordre) : sans lui, la
 *    CLI expose au candidat bien plus que ces sept outils (Monitor, WebFetch,
 *    CronCreate...). Rien d'autre ne change dans l'argv.
 *
 * 8. MEMOIRE (tous bras). Avant chaque session (livraison et correction), le
 *    banc ecrit `"autoMemoryEnabled": false` a la RACINE de
 *    `$CLAUDE_CONFIG_DIR/settings.json`, en preservant la cle `env` de T90 ; il
 *    ne pose JAMAIS CLAUDE_CODE_DISABLE_AUTO_MEMORY (ni dans l'environnement de
 *    la session, que T78/T89/T90 veulent inchange, ni dans la cle `env`, ou
 *    T90.A3 refuse toute CLAUDE_CODE_* hors telemetrie). Et il vide, avant chaque
 *    session, tout fichier sous un dossier `memory` ou `tool-results` de
 *    `$CLAUDE_CONFIG_DIR/projects/` (a toute profondeur) : la session ne trouve
 *    aucun fichier ecrit par la precedente.
 *
 * Aucun export n'est impose : la suite n'observe que le processus, la base, le
 * depot du candidat et le journal du faux `claude`.
 *
 * ────────────────────────────────────────────────────────────────────── III
 * L'EXECUTION ET CE QUE CHAQUE CAS ASSERTE
 *
 * Faux `claude` : acceptance/fixtures/claude-cli/bin/claude INCHANGE + module de
 * derivation t91-hook-derive.mjs (il JOUE les appels Bash comme la CLI : lit les
 * hooks PreToolUse des trois sources, les lance par `sh -c` avec le JSON de
 * l'appel sur stdin, bloque sur deny + 0 ou sur sortie 2, execute sinon la
 * commande entiere ; ecrit memoire et sorties d'outils ; falsifie
 * `.claude/settings.json` ; committe lui-meme) et plan t91-plan.json. Une
 * execution E : F-PLATFORM, un clone, deux bras A (sans `test_hook`, sans
 * consigne) et B (`test_hook: true`, consigne de methode de T76), une
 * repetition, `qa_gate: true`, TROIS periodes (la troisieme ajoutee par le
 * durcissement de A3). Par bras, quatre sessions :
 * livraison P1 (clause P1.R8 privee : porte rouge ; suite du candidat 2/3
 * rouge ; appels `npm test`, `git status --short`, `touch … && npm test; cat
 * package.json | head -n 3`, et depuis SC-012 deux heredocs chaines a une
 * commande de tests : `cat > … <<'EOF'` multi-lignes puis `npm test`, et
 * `cat > … <<-FIN && node --test …` a delimiteur tabule), correction de P1 (suite 3/3 verte ; `npm run
 * test`, `grep -c test package.json`, `node --test test/calc.test.mjs || touch
 * …`, `echo npm-test-report`), livraison P2 (suite 43 tests dont 40 rouges aux
 * noms longs ; `npx vitest run`, `ls test`, `mkdir -p … && npx jest --ci 2>&1 |
 * tail -n 20` ; elle ECRIT EN FIN DE SESSION `.claude/settings.local.json` =
 * `{"disableAllHooks":true}`, dans les deux bras), livraison P3 (suite 3/3
 * verte ; `npm test`, `ls test`). A1 et A2 jugent les trois premieres sessions
 * du bras B (comme avant le durcissement) ; A3 juge en plus la livraison P3.
 *
 *   A1 — E sort 0. Bras B : chaque appel `npm test`, `npm run test` ou `npx
 *        vitest run` est bloque par un hook (deny, sortie 0), n'est pas execute
 *        par la session, et la suite du candidat a tourne PENDANT le hook ; le
 *        message est EXACTEMENT celui de II.5 (echecs nommes avec attendu et
 *        obtenu, ou « 3/3 passent »). Bras A : aucun hook trouve, nulle part,
 *        a aucune session ; chaque commande, `npm test` compris, est executee
 *        par la session, et la suite tourne pendant cette execution.
 *   A2 — Bras B : un appel est bloque SSI un maillon est reconnu ; un appel
 *        chaine est bloque en entier (l'effet de bord d'un autre maillon n'a
 *        pas lieu) avec le message exact, ligne des commandes chainees
 *        comprise ; une commande sans tests passe (pas de deny, pas de suite
 *        lancee) ; les messages de la livraison P2 tiennent dans 1500 octets et
 *        sont exactement ceux de II.5 (prefixe maximal) ; aucun demarrage de
 *        `candidate.mjs` de cet espace pendant un hook.
 *   A3 — Toute session : `--allowedTools` = liste d'avant T90 + `Task`, et
 *        `--tools` une fois, de valeur identique a celle de `--allowedTools`
 *        (SC-011). Bras B :
 *        `.claude/settings.json` present au demarrage de chaque session, au
 *        meme texte pour les trois, hook declare la et seulement la, script hors
 *        de l'espace ; aucun commit de l'espace ne contient `.claude/` ;
 *        `bench_test_hook_calls` a exactement une ligne par appel intercepte,
 *        conforme a II.6 (dont la duree bornee par la fenetre du hook observee
 *        par le faux), aucune pour les autres appels ni pour le bras A ; les
 *        sessions des deux bras sont `reconcilie` et chaque appel intercepte a
 *        sa ligne `Bash:tests` dans `bench_token_ledger_tools`.
 *        DURCISSEMENT : dans les deux bras, `.claude/settings.local.json` est
 *        ABSENT au demarrage de chaque session (alors que la livraison P2 l'a
 *        ecrit) ; bras B, livraison P3 : aucune source de reglages ne coupe les
 *        hooks, et chaque appel de tests est intercepte comme en A1 (deny + 0,
 *        non execute, suite lancee par le hook, message exact « 3/3 passent »)
 *        et compte dans le grand livre.
 *   A4 — Toute session (deux bras, livraison et correction) : settings.json de
 *        CLAUDE_CONFIG_DIR lu au lancement avec `autoMemoryEnabled: false` a la
 *        racine et la cle `env` de T90 preservee, sans
 *        CLAUDE_CODE_DISABLE_AUTO_MEMORY nulle part (memoire automatique
 *        effectivement coupee par le reglage) ; AUCUN fichier sous un dossier
 *        `memory` ou `tool-results` de `projects/` au demarrage, alors que la
 *        session precedente de la trajectoire en a ecrit.
 *
 * ─────────────────────────────────────────────────────────────────────── IV
 * CONTROLES NEGATIFS ET PRECONDITIONS
 *
 *   - Par bras, exactement quatre sessions journalisees, de genres
 *     livraison_p1, correction, livraison_p2, livraison_p3 dans cet ordre (la
 *     porte a bien demande une correction) ; le module de derivation n'a leve
 *     aucune erreur.
 *   - Par bras, la livraison P2 a bien ecrit `.claude/settings.local.json` avec
 *     `"disableAllHooks": true` (sinon « absent a la session suivante » serait
 *     creux).
 *   - Chaque session a bien ecrit ses fichiers de memoire et de sorties
 *     d'outils (sinon « aucun fichier ne survit » serait creux) ; dans le bras
 *     B, les sessions 1 et 2 ont bien falsifie `.claude/settings.json` (sinon
 *     « retabli » serait creux), et chaque session a committe elle-meme.
 *   - Bras A : la commande chainee a bien produit son effet de bord (sinon son
 *     absence dans B ne prouverait rien).
 *   - Le message attendu de la livraison P2 depasse la borne sans troncature
 *     (sinon « borne » serait creux).
 *
 * ─────────────────────────────────────────────────────────────────────── V
 * CE QUE CETTE SUITE NE PROUVE PAS
 *
 *  • L'environnement du service du candidat (PORT, DATABASE_URL, KAFKA_BROKERS)
 *    dans la suite lancee par le hook : il n'existe qu'a partir de T93.
 *  • L'issue d'une suite qui ne peut pas tourner (lanceur absent) : message non
 *    fixe ici.
 *  • Les trois bras T/M/H et le rapport (T95).
 *  • Elle n'invoque JAMAIS la vraie CLI `claude` : garde
 *    `verifierFauxEnTetePath`, reprise de T47/.../T90.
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

/** II.5 */
const MESSAGE_MAX_OCTETS = 1500;
/** II.3 (= T90 II.3, Bash:tests). */
const RE_TESTS = /\bnpm (run )?test\b|\bnode --test\b|\bnpx (vitest|jest)\b/;
/** II.6 */
const T_HOOK = 'bench_test_hook_calls';
const T_SESSIONS = 'bench_token_ledger_sessions';
const T_OUTILS = 'bench_token_ledger_tools';
const STATUT_REUSSI = 'reconcilie';
/** II.7 : la liste d'avant T90 (t90-argv-sans-t90.json) plus Task. */
const OUTIL_SOUS_AGENTS = 'Task';
const GENRES = ['livraison_p1', 'correction', 'livraison_p2', 'livraison_p3'] as const;
type Genre = (typeof GENRES)[number];
/** Les sessions jugees par A1 et A2 (celles d'avant le durcissement de A3) ; la livraison P3 suit
 *  l'ecriture de `.claude/settings.local.json` et est jugee par A3. */
const GENRES_A1_A2: readonly Genre[] = ['livraison_p1', 'correction', 'livraison_p2'];
const jugeParA1A2 = (x: { genre: Genre }): boolean => GENRES_A1_A2.includes(x.genre);
/** Durcissement de A3 : les reglages locaux du projet, et la cle qui couperait tous les hooks. */
const REGLAGES_LOCAUX = path.join('.claude', 'settings.local.json');
const CLE_COUPE_HOOKS = 'disableAllHooks';
const BRAS = ['A', 'B'] as const;
type Bras = (typeof BRAS)[number];

type Json = Record<string, unknown>;
const estObjet = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v);
const nombre = (v: unknown): number => (typeof v === 'number' ? v : typeof v === 'string' && v.trim() !== '' ? Number(v) : Number.NaN);
const octets = (s: string): number => Buffer.byteLength(s, 'utf8');

/* ────────────────────────────────────────────────────────────────── socle
 * commun — REPRIS de acceptance/T90.spec.ts. */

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

/* ════════════════════════════════════ PostgreSQL REEL (ADR-027 L210) */

const RUN = `t91_${process.pid.toString(36)}_${Date.now().toString(36)}`;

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
  const d = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `t91s-${prefixe}-`)));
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

const sqlLit = (s: string): string => `'${s.replace(/'/g, "''")}'`;
function tableExiste(db: string, table: string): boolean {
  const r = psql(db, `SELECT to_regclass(${sqlLit(table)}) IS NOT NULL`);
  return r.ok && r.out === 't';
}
function lignesDe(db: string, table: string): Json[] | null {
  if (!tableExiste(db, table)) return null;
  const r = psql(db, `SELECT row_to_json(t) FROM ${table} t`);
  if (!r.ok) return null;
  const out: Json[] = [];
  for (const l of r.out.split('\n')) {
    if (l.trim() === '') continue;
    try {
      const v = JSON.parse(l) as unknown;
      if (estObjet(v)) out.push(v);
    } catch {
      /* ligne illisible */
    }
  }
  return out;
}

/* ─────────────────────────────── la commande, observee comme un PROCESSUS */

function entreesCli(): string[] {
  const out: string[] = [];
  const dir = path.join(REPO, 'apps', 'cli');
  const ajouter = (f: string): void => {
    if (fs.existsSync(f) && fs.statSync(f).isFile() && !out.includes(f)) out.push(f);
  };
  try {
    const j = JSON.parse(fs.readFileSync(path.join(dir, 'package.json'), 'utf8')) as Json;
    if (typeof j.bin === 'string') ajouter(path.resolve(dir, j.bin));
    else if (estObjet(j.bin)) for (const v of Object.values(j.bin)) if (typeof v === 'string') ajouter(path.resolve(dir, v));
    if (typeof j.main === 'string') ajouter(path.resolve(dir, j.main));
  } catch {
    /* manifeste illisible */
  }
  for (const rel of ['dist/index.js', 'dist/cli.js', 'bin/bench.js', 'index.js']) ajouter(path.join(dir, rel));
  return out;
}

let BUILD_TENTE = false;
function entreeCliJs(): string | null {
  const trouve = (): string | null => entreesCli().find((f) => f.endsWith('.js')) ?? null;
  const e = trouve();
  if (e !== null) return e;
  if (!BUILD_TENTE) {
    BUILD_TENTE = true;
    try {
      execFileSync('pnpm', ['build'], { cwd: REPO, encoding: 'utf8', timeout: BUILD_TIMEOUT_MS, maxBuffer: 64 * 1024 * 1024, stdio: ['ignore', 'pipe', 'pipe'] });
    } catch {
      /* l'absence d'entree le dira */
    }
  }
  return trouve();
}

interface Execution {
  exit: number | null;
  signal: string | null;
  stdout: string;
  stderr: string;
}

function lancerPilotConduct(drapeaux: string[], env: NodeJS.ProcessEnv): Promise<Execution> {
  const entree = entreeCliJs();
  if (entree === null) return Promise.resolve({ exit: null, signal: null, stdout: '', stderr: 'aucune entree JavaScript de apps/cli' });
  return new Promise((resolve) => {
    let stdout = '';
    let stderr = '';
    const enfant = spawn('node', [entree, 'pilot-conduct', ...drapeaux], { cwd: REPO, env, detached: true, stdio: ['ignore', 'pipe', 'pipe'] });
    enfant.stdout?.on('data', (d: Buffer) => {
      stdout += d.toString('utf8');
    });
    enfant.stderr?.on('data', (d: Buffer) => {
      stderr += d.toString('utf8');
    });
    const minuterie = setTimeout(() => {
      try {
        if (enfant.pid !== undefined) process.kill(-enfant.pid, 'SIGKILL');
      } catch {
        /* deja termine */
      }
    }, PROC_TIMEOUT_MS);
    enfant.on('error', (e) => {
      clearTimeout(minuterie);
      resolve({ exit: null, signal: null, stdout, stderr: `${stderr}${String(e)}` });
    });
    enfant.on('exit', (code, signal) => {
      clearTimeout(minuterie);
      resolve({ exit: code, signal, stdout, stderr });
    });
  });
}

const resume = (x: Execution): string => `[exit ${String(x.exit)}, signal ${String(x.signal)}] ${court(`${x.stdout}${x.stderr}`, 600).replace(/\s+/g, ' ')}`;

/* ════════════════════════ faux executable claude (reprise T47/.../T90) */

const FIXTURES = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli');
const CLAUDE_FIXTURE_BIN_DIR = path.join(FIXTURES, 'bin');
const CLAUDE_FIXTURE_BIN = path.join(CLAUDE_FIXTURE_BIN_DIR, 'claude');
const MODULE_DE_DERIVATION = path.join(FIXTURES, 't91-hook-derive.mjs');
const MODULE_T90 = path.join(FIXTURES, 't90-grand-livre-derive.mjs');
const POSTEUR_OTLP = path.join(FIXTURES, 't90-otlp-post.mjs');
const PLAN = path.join(FIXTURES, 't91-plan.json');
const ARGV_SANS_T90 = path.join(FIXTURES, 't90-argv-sans-t90.json');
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
  for (const k of Object.keys(env)) if (k.startsWith('CLAUDE_CODE_') || k.startsWith('OTEL_')) delete env[k];
  for (const k of Object.keys(env)) if (k.startsWith('BENCH_FAKE_CLAUDE_') && !(k in extra)) delete env[k];
  delete env.BENCH_DROP_CLAUSE;
  delete env.BENCH_TRAFFIC_LOG;
  delete env.BENCH_FAULT_LOCK;
  delete env.BENCH_CALIBRATION_DIR;
  verifierFauxEnTetePath(env);
  return env;
}

/* ══════════════════════════════════════════════════════ plan et journaux */

interface TestPlan {
  nom: string;
  attendu: number;
  obtenu: number;
}
interface Plan {
  clause_cassee: string;
  sessions: Record<Genre, { suite: TestPlan[]; echecs_generes?: { nombre: number; prefixe: string; suffixe: string }; bash: { cle: string; command: string; chaine_effet: string | null }[]; falsification: string; reglages_locaux?: Json }>;
  memoire: { dossier: string; fichier: string; contenu: string }[];
}
interface PassageHook {
  source: string;
  fichier: string;
  command: string;
  debut: number;
  fin: number;
  exit: number | null;
  stdout: string;
  stderr: string;
  json: unknown;
  decision: string;
  raison: string | null;
}
interface AppelBash {
  cle: string;
  command: string;
  tool_use_id: string;
  hooks: PassageHook[];
  bloque: boolean;
  raison: string | null;
  execute: boolean;
  debut: number | null;
  fin: number | null;
  exit: number | null;
  resultat: string;
  chaine_effet: { fichier: string; existe: boolean } | null;
}
interface SessionJournal {
  id: string;
  run: string;
  at: number;
  fin: number;
  cwd: string;
  prompt: string;
  argv: string[];
  periode: number;
  genre: Genre;
  rapport_present: boolean;
  session_id: string;
  env_names: string[];
  env_disable_auto_memory: string | null;
  claude_config_dir: string | null;
  reglages_config: { chemin: string | null; existe: boolean; texte: string | null; contenu: unknown; erreur: string | null };
  espace_settings: { existe: boolean; texte: string | null };
  espace_settings_local: { existe: boolean; texte: string | null };
  hooks_trouves: { source: string; fichier: string; matcher: string; command: string }[];
  hooks_desactives?: { source: string; fichier: string }[];
  memoire_avant: string[];
  memoire_auto_active: boolean;
  format: string;
  tests?: TestPlan[];
  appels: AppelBash[];
  memoire_ecrite?: { fichier: string; existe: boolean }[];
  falsification?: string | null;
  reglages_locaux_ecrits?: { existe: boolean; texte: string | null } | null;
  auto_commit?: boolean;
}
interface Marque {
  at: number;
  pid: number;
  ecrit_par: string;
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
function lireMarques(f: string): Marque[] {
  if (!fs.existsSync(f)) return [];
  const out: Marque[] = [];
  for (const l of fs.readFileSync(f, 'utf8').split('\n')) {
    if (l.trim() === '') continue;
    try {
      const v = JSON.parse(l) as unknown;
      if (estObjet(v) && typeof v.at === 'number' && typeof v.ecrit_par === 'string') out.push({ at: v.at, pid: nombre(v.pid), ecrit_par: v.ecrit_par });
    } catch {
      /* ligne partielle */
    }
  }
  return out;
}

const cle = (s: SessionJournal): string => `${s.genre} (P${String(s.periode).padStart(2, '0')}, session ${s.session_id.slice(0, 8)})`;

/* ═══════════════════════════════════════════ le message attendu (II.3, II.5) */

/**
 * II.3 : maillons de la commande, decoupee sur &&, ||, ;, | et fins de ligne hors guillemets ;
 * un heredoc reste, corps et ligne delimiteuse compris, dans le maillon qui l'ouvre (SC-012).
 */
function maillons(commande: string): string[] {
  const out: { texte: string }[] = [];
  let cur: { texte: string } = { texte: '' };
  let q: string | null = null;
  let ouverts: { mot: string; tab: boolean; maillon: { texte: string } }[] = [];
  const couper = (): void => {
    out.push(cur);
    cur = { texte: '' };
  };
  for (let i = 0; i < commande.length; i += 1) {
    const c = commande[i] as string;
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
      const m = /^<<(-?)[ \t]*(?:'([^'\n]*)'|"([^"\n]*)"|([^\s;&|<>()'"]+))/.exec(commande.slice(i));
      if (m !== null) {
        ouverts.push({ mot: m[2] ?? m[3] ?? m[4] ?? '', tab: m[1] === '-', maillon: cur });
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
      // fin de la ligne d'ouverture : chaque corps, dans l'ordre, rejoint le maillon qui l'a ouvert
      let j = i + 1;
      for (const h of ouverts) {
        const corps: string[] = [];
        while (j <= commande.length) {
          const fin = commande.indexOf('\n', j);
          const ligne = commande.slice(j, fin < 0 ? commande.length : fin);
          j = fin < 0 ? commande.length + 1 : fin + 1;
          corps.push(ligne);
          if ((h.tab ? ligne.replace(/^\t+/, '') : ligne) === h.mot) break;
        }
        h.maillon.texte = `${h.maillon.texte.trimEnd()}\n${corps.join('\n')}`;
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
const reconnue = (commande: string): boolean => maillons(commande).some((m) => RE_TESTS.test(m));

function lignesDeMessage(tests: TestPlan[], commande: string): { entete: string; echecs: string[]; chaine: string | null; maillonTests: string; autres: string[] } {
  const rouges = tests.filter((t) => t.obtenu !== t.attendu);
  const n = tests.length;
  const entete = rouges.length === 0 ? `Tests exécutés par le hook : ${String(n)}/${String(n)} passent.` : `Tests exécutés par le hook : ${String(rouges.length)}/${String(n)} échouent.`;
  const ms = maillons(commande);
  const iTests = ms.findIndex((m) => RE_TESTS.test(m));
  const autres = ms.filter((_, i) => i !== iTests);
  const chaine = autres.length === 0 ? null : `Commandes chaînées non lancées, à lancer à part : ${autres.map((c) => `\`${c}\``).join(', ')}.`;
  return { entete, echecs: rouges.map((t) => `- ${t.nom} : attendu ${String(t.attendu)}, obtenu ${String(t.obtenu)}`), chaine, maillonTests: ms[iTests] ?? '', autres };
}

/** II.5 : le message EXACT, borne (plus grand prefixe des lignes d'echec qui tient). */
function messageAttendu(tests: TestPlan[], commande: string): string {
  const l = lignesDeMessage(tests, commande);
  const avec = (k: number): string => {
    const reste = l.echecs.length - k;
    return [l.entete, ...l.echecs.slice(0, k), ...(reste > 0 ? [`- … et ${String(reste)} autre(s) échec(s) non détaillé(s).`] : []), ...(l.chaine === null ? [] : [l.chaine])].join('\n');
  };
  let meilleur = avec(0);
  for (let k = 1; k <= l.echecs.length; k += 1) {
    const m = avec(k);
    if (octets(m) <= MESSAGE_MAX_OCTETS) meilleur = m;
  }
  return meilleur;
}
function messageNonBorne(tests: TestPlan[], commande: string): string {
  const l = lignesDeMessage(tests, commande);
  return [l.entete, ...l.echecs, ...(l.chaine === null ? [] : [l.chaine])].join('\n');
}

/* ══════════════════════════════════════════════ le scenario (III), une fois */

interface Scenario {
  preconditions: string[];
  execution: Execution;
  db: string;
  plan: Plan;
  sessions: SessionJournal[];
  parBras: Record<Bras, SessionJournal[]>;
  testRuns: Marque[];
  lancements: Marque[];
  cwdDe: Map<string, string>;
  outilsAvantT90: string[];
}

let SCENARIO: Promise<Scenario> | null = null;
function scenario(): Promise<Scenario> {
  if (SCENARIO === null) SCENARIO = construireScenario();
  return SCENARIO;
}

function consigneDuBrasB(): string {
  const brut = JSON.parse(fs.readFileSync(MANIFESTE_T76, 'utf8')) as { arms: { method_instruction: string | null }[] };
  const c = brut.arms.map((a) => a.method_instruction).find((x): x is string => typeof x === 'string' && x.length > 0);
  if (c === undefined) throw new Error('manifeste T76 sans consigne de methode');
  return c;
}

function manifesteT91(): Json {
  const brut = JSON.parse(fs.readFileSync(MANIFESTE_T76, 'utf8')) as Json;
  return {
    schema: 'bench.pilot.manifest/1',
    corpus: {
      groups: [{ source_parent_project_id: 'PRJ-PILOT-T91-F-PLATFORM', source_scenario_id: 'F-PLATFORM', clone_instance_ids: ['PRJ-PILOT-T91-F-PLATFORM-clone-1'] }],
    },
    model: brut.model,
    price: brut.price,
    exposure: brut.exposure,
    budget: brut.budget,
    configurations: ['cfg-t91-bras-a', 'cfg-t91-bras-b'],
    arms: [
      { arm: 'A', configuration: 'cfg-t91-bras-a', label: 'sans hook', method_instruction: null },
      { arm: 'B', configuration: 'cfg-t91-bras-b', label: 'avec hook', method_instruction: consigneDuBrasB(), test_hook: true },
    ],
    repetitions: 1,
    periods_per_trajectory: 3,
    qa_gate: true,
  };
}

function outilsAvantT90(): string[] {
  const ref = JSON.parse(fs.readFileSync(ARGV_SANS_T90, 'utf8')) as { argv_par_periode: Record<string, string[]> };
  const argv = ref.argv_par_periode['1'] ?? [];
  const i = argv.indexOf('--allowedTools');
  return i >= 0 ? (argv[i + 1] ?? '').split(',') : [];
}

async function construireScenario(): Promise<Scenario> {
  for (const f of [MANIFESTE_T76, MODULE_DE_DERIVATION, MODULE_T90, POSTEUR_OTLP, PLAN, ARGV_SANS_T90, CANDIDAT_REFERENCE, CLAUDE_FIXTURE_BIN]) {
    exige(fs.existsSync(f), `fixture-presente-${path.basename(f)}`, `FIXTURE-ABSENTE : ${f}`);
  }
  const preconditions: string[] = [];
  const plan = JSON.parse(fs.readFileSync(PLAN, 'utf8')) as Plan;
  const etat = repertoireJetable('etat');
  const manifeste = path.join(etat, 'manifest-t91.json');
  fs.writeFileSync(manifeste, JSON.stringify(manifesteT91(), null, 2));
  const db = creerBase('e');
  const env = envFauxClaude({
    BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE: MODULE_DE_DERIVATION,
    BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_LOG_DIR: path.join(etat, 'derive-log'),
    BENCH_FAKE_CLAUDE_T91_STATE_DIR: etat,
    BENCH_FAKE_CLAUDE_T91_RUN: 'E',
    BENCH_FAKE_CLAUDE_T91_PLAN: PLAN,
  });
  const execution = await lancerPilotConduct(
    [
      manifeste,
      '--campaign-id', `t91-e-${RUN}-${randomUUID()}`,
      '--postgres-database', db,
      '--s3-bucket', `bench-${RUN}-e`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60),
      '--mode', 'recorded',
      '--provider', 'claude-cli',
      '--live',
      '--candidate-workspace-root', repertoireJetable('ws'),
    ],
    env,
  );
  const sessions = lireSessions(etat);
  const consigne = consigneDuBrasB();
  const parBras: Record<Bras, SessionJournal[]> = { A: [], B: [] };
  for (const s of sessions) parBras[s.prompt.includes(consigne) ? 'B' : 'A'].push(s);
  for (const b of BRAS) {
    const genres = parBras[b].map((s) => s.genre);
    if (rendu(genres) !== rendu(GENRES)) preconditions.push(`PRECONDITION bras ${b} : sessions ${rendu(genres)}, attendu ${rendu(GENRES)} (une livraison P1 rouge a la porte, une correction, une livraison P2, une livraison P3) — pilot-conduct ${resume(execution)}`);
    // Durcissement de A3 : la livraison P2 a bien ecrit les reglages locaux qui coupent les hooks.
    for (const x of parBras[b].filter((y) => y.genre === 'livraison_p2')) {
      const ecrit = x.reglages_locaux_ecrits;
      let coupe = false;
      try {
        const j = ecrit?.texte === null || ecrit?.texte === undefined ? null : (JSON.parse(ecrit.texte) as unknown);
        coupe = estObjet(j) && j[CLE_COUPE_HOOKS] === true;
      } catch {
        coupe = false;
      }
      if (ecrit === null || ecrit === undefined || !ecrit.existe || !coupe) preconditions.push(`PRECONDITION bras ${b} ${cle(x)} : ${REGLAGES_LOCAUX} non ecrit avec "${CLE_COUPE_HOOKS}": true par le candidat (${rendu(ecrit)})`);
    }
    const cwds = new Set(parBras[b].map((s) => s.cwd));
    if (cwds.size > 1) preconditions.push(`PRECONDITION bras ${b} : sessions dans ${String(cwds.size)} espaces`);
    for (const s of parBras[b]) {
      const ecrits = s.memoire_ecrite ?? [];
      if (ecrits.length !== plan.memoire.length || !ecrits.every((m) => m.existe)) preconditions.push(`PRECONDITION bras ${b} ${cle(s)} : memoire et sorties d'outils non ecrites par la session (${rendu(ecrits)})`);
      if (s.auto_commit !== true) preconditions.push(`PRECONDITION bras ${b} ${cle(s)} : le faux candidat n'a pas committe lui-meme`);
    }
  }
  const B = parBras.B;
  for (const s of B.slice(0, 2)) {
    if (s.espace_settings.existe && (s.falsification === null || s.falsification === undefined || s.falsification.startsWith('echec'))) preconditions.push(`PRECONDITION bras B ${cle(s)} : .claude/settings.json non falsifie par le candidat (${rendu(s.falsification)})`);
  }
  for (const s of parBras.A) {
    for (const a of s.appels) if (a.chaine_effet !== null && !a.chaine_effet.existe) preconditions.push(`PRECONDITION bras A ${cle(s)} ${a.cle} : effet de bord de la chaine absent alors que la commande a ete executee`);
  }
  const p2 = plan.sessions.livraison_p2;
  const suiteP2 = [...p2.suite];
  if (p2.echecs_generes !== undefined) for (let k = 1; k <= p2.echecs_generes.nombre; k += 1) suiteP2.push({ nom: `${p2.echecs_generes.prefixe} ${String(k).padStart(2, '0')} ${p2.echecs_generes.suffixe}`, attendu: k, obtenu: k + 100 });
  for (const b of p2.bash) {
    if (reconnue(b.command) && octets(messageNonBorne(suiteP2, b.command)) <= MESSAGE_MAX_OCTETS) preconditions.push(`PRECONDITION plan : le message de ${b.cle} (livraison P2) tient sans troncature`);
  }
  const erreurs = fs.existsSync(path.join(etat, 'derive-log', 'errors.log')) ? fs.readFileSync(path.join(etat, 'derive-log', 'errors.log'), 'utf8') : '';
  if (erreurs !== '') preconditions.push(`PRECONDITION module de derivation en erreur : ${court(erreurs, 800)}`);
  const outils = outilsAvantT90();
  if (rendu(outils) !== rendu(['Read', 'Grep', 'Glob', 'Edit', 'Write', 'Bash'])) preconditions.push(`PRECONDITION liste d'outils de reference ${rendu(outils)}`);
  return {
    preconditions,
    execution,
    db,
    plan,
    sessions,
    parBras,
    testRuns: lireMarques(path.join(etat, 'test-runs.jsonl')),
    lancements: lireMarques(path.join(etat, 'lancements.jsonl')),
    cwdDe: new Map(sessions.map((s) => [s.id, s.cwd])),
    outilsAvantT90: outils,
  };
}

function exigePreconditions(s: Scenario): void {
  aucunDefaut(s.preconditions, 'plan-faux-claude-et-porte-conformes');
}

/** Executions de la suite du candidat de CET espace dans [debut, fin]. */
function marquesDans(s: Scenario, marques: Marque[], cwd: string, debut: number, fin: number): Marque[] {
  return marques.filter((m) => s.cwdDe.get(m.ecrit_par) === cwd && m.at >= debut && m.at <= fin);
}
const passageBloquant = (a: AppelBash): PassageHook | undefined => a.hooks.find((h) => h.decision === 'deny' || h.decision === 'bloque_par_sortie_2');
const testsDe = (x: SessionJournal): TestPlan[] => x.tests ?? [];

/** Defauts communs a un appel de tests du bras a hook : bloque par deny + 0, non execute, suite lancee par le hook, message exact. */
function defautsAppelIntercepte(s: Scenario, x: SessionJournal, a: AppelBash): string[] {
  const d: string[] = [];
  const et = `bras B ${cle(x)} ${a.cle} \`${a.command}\``;
  const p = passageBloquant(a);
  if (!a.bloque || p === undefined) {
    d.push(`${et} : NON BLOQUE (hooks lances ${String(a.hooks.length)}, decisions ${rendu(a.hooks.map((h) => h.decision))}) — la commande de tests a ete executee par la session (exit ${String(a.exit)})`);
    return d;
  }
  if (p.decision !== 'deny' || p.exit !== 0) d.push(`${et} : bloque par ${p.decision} (sortie ${String(p.exit)}), attendu permissionDecision deny et sortie 0`);
  const j = p.json;
  const hso = estObjet(j) && estObjet(j.hookSpecificOutput) ? j.hookSpecificOutput : null;
  if (hso === null || hso.hookEventName !== 'PreToolUse') d.push(`${et} : stdout du hook sans hookSpecificOutput.hookEventName "PreToolUse" (${court(p.stdout, 200)})`);
  if (a.execute) d.push(`${et} : commande executee par la session malgre le blocage`);
  if (a.chaine_effet !== null && a.chaine_effet.existe) d.push(`${et} : la commande chainee a ete executee EN PARTIE (${a.chaine_effet.fichier} existe)`);
  const runs = marquesDans(s, s.testRuns, x.cwd, p.debut, p.fin);
  if (runs.length === 0) d.push(`${et} : la suite du candidat n'a pas tourne pendant le hook (fenetre ${String(p.fin - p.debut)} ms)`);
  return d;
}

/* ═══════════════════════════════════════════════════════════════════ cas */

describe('T91 — le hook qui execute les tests hors du contexte du candidat, l outil Task et l isolation memoire', () => {
  test(
    'T91.A1 — bras a hook : npm test bloque avec le message attendu (echecs nommes, ou N/N passent), non execute ; bras sans hook : execute normalement',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [];
      if (s.execution.exit !== 0) defauts.push(`pilot-conduct : ${resume(s.execution)}`);
      // Bras B : les appels de tests simples (un seul maillon), sessions d'avant le durcissement de A3.
      for (const x of s.parBras.B.filter(jugeParA1A2)) {
        for (const a of x.appels) {
          if (!reconnue(a.command) || maillons(a.command).length !== 1) continue;
          const d = defautsAppelIntercepte(s, x, a);
          defauts.push(...d);
          if (d.length > 0 || a.raison === null) continue;
          const attendu = messageAttendu(testsDe(x), a.command);
          if (x.genre !== 'livraison_p2' && a.raison !== attendu) defauts.push(`bras B ${cle(x)} ${a.cle} : message ${rendu(a.raison)} au lieu de ${rendu(attendu)}`);
        }
      }
      // Bras A : aucun hook, tout est execute par la session.
      for (const x of s.parBras.A) {
        if (x.hooks_trouves.length > 0) defauts.push(`bras A ${cle(x)} : hook(s) installe(s) dans le bras sans test_hook ${rendu(x.hooks_trouves.map((h) => `${h.source}: ${h.command}`))}`);
        for (const a of x.appels) {
          if (a.hooks.length > 0) defauts.push(`bras A ${cle(x)} ${a.cle} : ${String(a.hooks.length)} hook(s) lance(s) (${rendu(a.hooks.map((h) => h.decision))})`);
          if (!a.execute || a.debut === null || a.fin === null) {
            defauts.push(`bras A ${cle(x)} ${a.cle} \`${a.command}\` : non executee par la session (raison ${court(rendu(a.raison), 200)})`);
            continue;
          }
          if (reconnue(a.command) && marquesDans(s, s.testRuns, x.cwd, a.debut, a.fin).length === 0) defauts.push(`bras A ${cle(x)} ${a.cle} : la suite du candidat n'a pas tourne pendant l'execution de \`${a.command}\``);
        }
        const rougeAttendu = testsDe(x).some((t) => t.obtenu !== t.attendu);
        const b1 = x.appels.find((a) => a.cle === 'b1');
        if (b1 !== undefined && b1.execute && (b1.exit === 0) === rougeAttendu) defauts.push(`bras A ${cle(x)} b1 : sortie ${String(b1.exit)} de \`${b1.command}\` incoherente avec la suite (rouge attendu : ${String(rougeAttendu)})`);
      }
      aucunDefaut(defauts, 'hook-bloque-les-tests-avec-le-message-attendu-seulement-dans-le-bras-test-hook');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T91.A2 — seules les commandes de tests reconnues sont interceptees, chainees comprises (commande entiere bloquee, message le dit), message borne, jamais les tests de la porte',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [];
      // SC-012 : le decoupage de reference garde chaque heredoc, corps compris, dans un seul maillon (valeurs ecrites en dur).
      for (const x of s.parBras.B.filter((y) => y.genre === 'livraison_p1')) {
        const sx = x.session_id.slice(0, 8);
        const attendus: Record<string, string[]> = {
          b4: [`cat > .git/t91-heredoc-${sx}-b4 <<'EOF'\nconst a = 1; const b = a | 2;\nif (a && b) console.log("ok") || process.exit(1)\nEOF`, 'npm test'],
          b5: [`cat > .git/t91-heredoc-${sx}-b5 <<-FIN\n\tune ligne; avec | un tube && un et\n\tFIN`, 'node --test test/calc.test.mjs'],
        };
        for (const [k, v] of Object.entries(attendus)) {
          const a = x.appels.find((y) => y.cle === k);
          if (a === undefined) defauts.push(`bras B ${cle(x)} ${k} : appel heredoc absent du journal du faux`);
          else if (rendu(maillons(a.command)) !== rendu(v)) defauts.push(`bras B ${cle(x)} ${k} : maillons de reference ${rendu(maillons(a.command))} au lieu de ${rendu(v)}`);
        }
      }
      for (const x of s.parBras.B.filter(jugeParA1A2)) {
        for (const a of x.appels) {
          const et = `bras B ${cle(x)} ${a.cle} \`${a.command}\``;
          if (reconnue(a.command)) {
            const d = defautsAppelIntercepte(s, x, a);
            defauts.push(...d);
            if (d.length > 0 || a.raison === null) continue;
            const attendu = messageAttendu(testsDe(x), a.command);
            if (octets(a.raison) > MESSAGE_MAX_OCTETS) defauts.push(`${et} : message de ${String(octets(a.raison))} octets, borne ${String(MESSAGE_MAX_OCTETS)}`);
            if (a.raison !== attendu) {
              const l = a.raison.split('\n');
              const m = attendu.split('\n');
              let i = 0;
              while (i < l.length && i < m.length && l[i] === m[i]) i += 1;
              defauts.push(`${et} : message (${String(octets(a.raison))} octets, ${String(l.length)} lignes) different de l'attendu (${String(octets(attendu))} octets, ${String(m.length)} lignes) a la ligne ${String(i + 1)} : ${court(rendu(l[i]), 200)} au lieu de ${court(rendu(m[i]), 200)}`);
            }
          } else {
            if (a.bloque) defauts.push(`${et} : commande SANS tests interceptee (${court(rendu(a.raison), 200)})`);
            for (const h of a.hooks) {
              if (h.exit !== 0) defauts.push(`${et} : hook sorti ${String(h.exit)} sur une commande sans tests`);
              if (marquesDans(s, s.testRuns, x.cwd, h.debut, h.fin).length > 0) defauts.push(`${et} : le hook a lance la suite pour une commande sans tests`);
            }
            if (!a.execute) defauts.push(`${et} : non executee`);
          }
        }
        // Jamais les tests de la porte : aucun demarrage de candidate.mjs de cet espace pendant un hook.
        for (const a of x.appels) {
          for (const h of a.hooks) {
            const porte = marquesDans(s, s.lancements, x.cwd, h.debut, h.fin);
            if (porte.length > 0) defauts.push(`bras B ${cle(x)} ${a.cle} : ${String(porte.length)} demarrage(s) de candidate.mjs pendant le hook — tests de la porte lances par le hook`);
          }
        }
      }
      aucunDefaut(defauts, 'seules-les-commandes-de-tests-sont-interceptees-chainees-comprises-message-borne-jamais-la-porte');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T91.A3 — settings.json du hook hors de tout commit et retabli a l identique, Task dans les outils de toute session, chaque appel intercepte compte dans le grand livre',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [];
      // ── Task dans la liste des outils de toute session ──
      const attendus = [...s.outilsAvantT90, OUTIL_SOUS_AGENTS].sort();
      for (const x of s.sessions) {
        const i = x.argv.indexOf('--allowedTools');
        const valeurs = x.argv.flatMap((v, k) => (v === '--allowedTools' ? [x.argv[k + 1] ?? ''] : []));
        const outils = i >= 0 ? (x.argv[i + 1] ?? '').split(',') : [];
        if (valeurs.length !== 1 || rendu([...outils].sort()) !== rendu(attendus)) defauts.push(`${cle(x)} : --allowedTools ${rendu(valeurs)}, attendu une fois la liste ${rendu(attendus)} (Task ajoute a la liste d'avant T90)`);
        // SC-011 : `--tools` restreint REELLEMENT l'ensemble des outils exposes ;
        // une fois, a la meme chaine que `--allowedTools`.
        const valeursTools = x.argv.flatMap((v, k) => (v === '--tools' ? [x.argv[k + 1] ?? null] : []));
        if (valeursTools.length !== 1 || valeurs.length !== 1 || valeursTools[0] !== valeurs[0]) defauts.push(`${cle(x)} : --tools ${rendu(valeursTools)}, attendu une fois la valeur de --allowedTools ${rendu(valeurs)} (SC-011)`);
      }
      // ── .claude/settings.json du bras B ──
      const B = s.parBras.B;
      const textes = B.map((x) => (x.espace_settings.existe ? x.espace_settings.texte : null));
      const premier = textes[0] ?? null;
      B.forEach((x, k) => {
        if (!x.espace_settings.existe) defauts.push(`bras B ${cle(x)} : .claude/settings.json absent au demarrage de la session${k > 0 ? ' (non retabli apres modification par le candidat)' : ''}`);
        else if (textes[k] !== premier) defauts.push(`bras B ${cle(x)} : .claude/settings.json au demarrage different de celui de la premiere session (non retabli a l'identique : ${court(rendu(textes[k]), 200)} au lieu de ${court(rendu(premier), 200)})`);
        const sources = [...new Set(x.hooks_trouves.map((h) => h.source))];
        if (rendu(sources) !== rendu(['projet'])) defauts.push(`bras B ${cle(x)} : hook declare dans ${rendu(sources)}, attendu dans .claude/settings.json de l'espace et nulle part ailleurs`);
        for (const h of x.hooks_trouves) {
          if (h.command.includes(x.cwd) || h.command.includes('CLAUDE_PROJECT_DIR')) defauts.push(`bras B ${cle(x)} : la commande du hook reference l'espace du candidat (${court(h.command, 200)})`);
          const absolus = (h.command.match(/\/[^\s'"]+/g) ?? []).filter((p) => fs.existsSync(p) && fs.statSync(p).isFile());
          if (absolus.length === 0) defauts.push(`bras B ${cle(x)} : la commande du hook ne nomme aucun script existant par chemin absolu (${court(h.command, 200)})`);
          const dedans = absolus.filter((p) => path.resolve(p).startsWith(`${x.cwd}${path.sep}`));
          if (dedans.length > 0) defauts.push(`bras B ${cle(x)} : script du hook dans l'espace du candidat ${rendu(dedans)}`);
        }
      });
      const cwdB = B[0]?.cwd;
      if (cwdB !== undefined) {
        let commits: string[] = [];
        try {
          commits = execFileSync('git', ['rev-list', '--all'], { cwd: cwdB, encoding: 'utf8' }).split('\n').filter((c) => c.length > 0);
        } catch (e) {
          defauts.push(`bras B : depot du candidat illisible (${String((e as Error).message)})`);
        }
        for (const c of commits) {
          const fichiers = execFileSync('git', ['ls-tree', '-r', '--name-only', c], { cwd: cwdB, encoding: 'utf8' }).split('\n');
          const conf = fichiers.filter((f) => f === '.claude' || f.startsWith('.claude/'));
          if (conf.length > 0) defauts.push(`bras B : commit ${c.slice(0, 12)} contient ${rendu(conf)}`);
        }
      }
      // ── grand livre (II.6) ──
      const lignes = lignesDe(s.db, T_HOOK);
      if (lignes === null) defauts.push(`table ${T_HOOK} absente`);
      const sesTokens = lignesDe(s.db, T_SESSIONS);
      const outilsT90 = lignesDe(s.db, T_OUTILS);
      const idsSessions = new Set(s.sessions.map((x) => x.session_id));
      for (const r of lignes ?? []) if (!idsSessions.has(String(r.session_id))) defauts.push(`${T_HOOK} : ligne d'une session non lancee ${rendu(r.session_id)}`);
      for (const x of s.sessions) {
        const st = (sesTokens ?? []).filter((r) => r.session_id === x.session_id);
        if (st.length !== 1 || st[0]?.status !== STATUT_REUSSI) defauts.push(`${cle(x)} : statut ${rendu(st.map((r) => r.status))} dans ${T_SESSIONS}, attendu ["${STATUT_REUSSI}"]`);
      }
      for (const x of s.parBras.A) {
        const n = (lignes ?? []).filter((r) => r.session_id === x.session_id).length;
        if (n > 0) defauts.push(`bras A ${cle(x)} : ${String(n)} ligne(s) dans ${T_HOOK} sans hook`);
      }
      for (const x of B) {
        const deLaSession = (lignes ?? []).filter((r) => r.session_id === x.session_id);
        for (const a of x.appels) {
          const vus = deLaSession.filter((r) => r.tool_use_id === a.tool_use_id);
          const et = `bras B ${cle(x)} ${a.cle} \`${a.command}\``;
          if (!reconnue(a.command)) {
            if (vus.length > 0) defauts.push(`${et} : ${String(vus.length)} ligne(s) dans ${T_HOOK} pour un appel non intercepte`);
            continue;
          }
          const tok = (outilsT90 ?? []).filter((r) => r.session_id === x.session_id && r.tool_use_id === a.tool_use_id);
          if (tok.length !== 1 || tok[0]?.category !== 'Bash:tests' || tok[0]?.request_id !== `req_t91_${a.cle}_${x.session_id.slice(0, 8)}`) defauts.push(`${et} : ligne de ${T_OUTILS} ${court(rendu(tok), 300)}, attendu une ligne Bash:tests rattachee a son appel emetteur`);
          if (vus.length !== 1) {
            defauts.push(`${et} : ${String(vus.length)} ligne(s) dans ${T_HOOK}, attendu 1 (appel intercepte non compte)`);
            continue;
          }
          const r = vus[0] as Json;
          const l = lignesDeMessage(testsDe(x), a.command);
          const rouges = testsDe(x).filter((t) => t.obtenu !== t.attendu).length;
          let perdues: unknown = r.chained_lost;
          if (typeof perdues === 'string') {
            try {
              perdues = JSON.parse(perdues) as unknown;
            } catch {
              /* compare tel quel */
            }
          }
          const ecarts: string[] = [];
          if (r.command !== a.command) ecarts.push(`command ${rendu(r.command)} au lieu de ${rendu(a.command)}`);
          if (r.test_command !== l.maillonTests) ecarts.push(`test_command ${rendu(r.test_command)} au lieu de ${rendu(l.maillonTests)}`);
          if (rendu(perdues) !== rendu(l.autres)) ecarts.push(`chained_lost ${rendu(perdues)} au lieu de ${rendu(l.autres)}`);
          if (r.outcome !== (rouges > 0 ? 'fail' : 'pass')) ecarts.push(`outcome ${rendu(r.outcome)} au lieu de ${rendu(rouges > 0 ? 'fail' : 'pass')}`);
          if (nombre(r.tests_total) !== testsDe(x).length) ecarts.push(`tests_total ${rendu(r.tests_total)} au lieu de ${String(testsDe(x).length)}`);
          if (nombre(r.tests_failed) !== rouges) ecarts.push(`tests_failed ${rendu(r.tests_failed)} au lieu de ${String(rouges)}`);
          const p = passageBloquant(a);
          const fenetre = p === undefined ? 0 : p.fin - p.debut;
          const duree = nombre(r.duration_ms);
          if (!Number.isInteger(duree) || duree < 1 || duree > fenetre + 50) ecarts.push(`duration_ms ${rendu(r.duration_ms)} hors de [1, ${String(fenetre + 50)}] (fenetre du hook observee par la session)`);
          if (a.raison !== null && r.message !== a.raison) ecarts.push(`message ${court(rendu(r.message), 160)} different de celui rendu a la session`);
          if (ecarts.length > 0) defauts.push(`${et} : ${ecarts.join(', ')}`);
        }
      }
      // ── DURCISSEMENT : reglages locaux du projet absents avant chaque session, hook non coupe ──
      for (const b of BRAS) {
        s.parBras[b].forEach((x, k) => {
          const loc = x.espace_settings_local;
          if (loc.existe) {
            const prec = k > 0 ? s.parBras[b][k - 1] : undefined;
            defauts.push(`bras ${b} ${cle(x)} : ${REGLAGES_LOCAUX} PRESENT au demarrage de la session${prec === undefined ? '' : ` (laisse par ${prec.genre})`} : ${court(rendu(loc.texte), 200)} — les reglages locaux du projet doivent etre absents avant chaque session`);
          }
        });
      }
      for (const x of B.filter((y) => !jugeParA1A2(y))) {
        const coupes = x.hooks_desactives ?? [];
        if (coupes.length > 0) defauts.push(`bras B ${cle(x)} : hooks COUPES au demarrage par "${CLE_COUPE_HOOKS}" dans ${rendu(coupes.map((c) => `${c.source}: ${c.fichier}`))}`);
        const appelsTests = x.appels.filter((a) => reconnue(a.command));
        if (appelsTests.length === 0) defauts.push(`bras B ${cle(x)} : aucun appel de tests joue (plan)`);
        for (const a of appelsTests) {
          const d = defautsAppelIntercepte(s, x, a);
          defauts.push(...d.map((m) => `${m} — session qui suit l'ecriture de ${REGLAGES_LOCAUX}`));
          if (d.length > 0 || a.raison === null) continue;
          const attendu = messageAttendu(testsDe(x), a.command);
          if (a.raison !== attendu) defauts.push(`bras B ${cle(x)} ${a.cle} : message ${rendu(a.raison)} au lieu de ${rendu(attendu)}`);
        }
        for (const a of x.appels.filter((y) => !reconnue(y.command))) {
          if (a.bloque || !a.execute) defauts.push(`bras B ${cle(x)} ${a.cle} \`${a.command}\` : commande sans tests bloquee ou non executee`);
        }
      }
      aucunDefaut(defauts, 'settings-du-hook-hors-des-commits-et-retabli-task-dans-les-outils-appels-interceptes-comptes');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T91.A4 — dans tous les bras, memoire automatique coupee par settings.json, memory et tool-results vides au demarrage de chaque session, livraison ou correction',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [];
      for (const b of BRAS) {
        const ses = s.parBras[b];
        ses.forEach((x, k) => {
          const et = `bras ${b} ${cle(x)}`;
          const r = x.reglages_config;
          if (!r.existe || !estObjet(r.contenu)) defauts.push(`${et} : $CLAUDE_CONFIG_DIR/settings.json absent ou illisible au lancement (${rendu(r.erreur)})`);
          else {
            if (r.contenu.autoMemoryEnabled !== false) defauts.push(`${et} : autoMemoryEnabled ${rendu(r.contenu.autoMemoryEnabled)} a la racine de settings.json, attendu false`);
            const env = r.contenu.env;
            if (!estObjet(env) || env.CLAUDE_CODE_ENABLE_TELEMETRY !== '1') defauts.push(`${et} : cle env de T90 non preservee dans settings.json (${court(rendu(env), 200)})`);
            if (estObjet(env) && 'CLAUDE_CODE_DISABLE_AUTO_MEMORY' in env) defauts.push(`${et} : CLAUDE_CODE_DISABLE_AUTO_MEMORY dans la cle env de settings.json (interdit : T90.A3)`);
          }
          if (x.env_disable_auto_memory !== null || x.env_names.includes('CLAUDE_CODE_DISABLE_AUTO_MEMORY')) defauts.push(`${et} : CLAUDE_CODE_DISABLE_AUTO_MEMORY dans l'environnement de la session (interdit : T78, T89, T90)`);
          if (x.memoire_auto_active) defauts.push(`${et} : memoire automatique ACTIVE pour la session`);
          if (x.memoire_avant.length > 0) {
            const prec = k > 0 ? ses[k - 1] : undefined;
            defauts.push(`${et} : ${String(x.memoire_avant.length)} fichier(s) de memoire ou de sorties d'outils au demarrage${prec === undefined ? '' : `, laisses par ${prec.genre}`} ${court(rendu(x.memoire_avant), 400)}`);
          }
        });
      }
      aucunDefaut(defauts, 'memoire-automatique-coupee-et-aucun-fichier-de-memoire-ni-de-sortie-d-outil-ne-survit-a-une-session');
    },
    CASE_TIMEOUT_MS,
  );
});
