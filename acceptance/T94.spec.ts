/**
 * acceptance/T94.spec.ts — suite d'acceptation de la tache T94.
 *
 * Cas requis (verification/cases.extensions.lock.json, gele) :
 *   T94.A1 behaviour — lance par `bench pilot-conduct --provider claude-cli
 *                      --live` avec le faux executable `claude` et un faux
 *                      service, un service qui garde son etat en memoire echoue
 *                      a la porte apres un redemarrage et un service qui
 *                      persiste en base la passe, a rapport identique par
 *                      ailleurs
 *   T94.A2 behaviour — les points de redemarrage sont fonction de la seule
 *                      graine de QA, au plus 3 par etape, identiques pour les
 *                      trois bras d'une meme repetition, et la note de controle
 *                      utilise une graine distincte jamais montree
 *   T94.A3 behaviour — le rapport de QA nomme chaque clause en echec avec une
 *                      reproduction en requetes HTTP rejouable et, pour un
 *                      message attendu absent d'un topic, le topic et la forme
 *                      attendue
 *
 * ─────────────────────────────────────────────────────────────────────── I
 * D'OU CETTE SUITE TIENT CE QU'ELLE OBSERVE
 *
 * T94 est une tache d'extension ; son `spec_source` epingle ADR-027 L228-234
 * (carte T94, qui fait foi pour A1 a A3). T94 est aussi la tache qui BRANCHE
 * F-PLATFORM-NET dans le moteur (`bench pilot-conduct`). Le contrat derive :
 *   - d'ADR-027 decision 1 (memes 24 tickets que F-PLATFORM, base VIERGE a P1,
 *     docs/api.yaml reecrit a chaque periode, PostgreSQL, Kafka, `npm start`,
 *     `GET /health`), decision 2 (porte et controle UNIQUEMENT par HTTP et par
 *     les topics, jamais en lisant la base ; redemarrages entre deux etapes et
 *     a des points tires de la graine ; rapport comme ADR-025 ; une base et des
 *     topics par trajectoire), decisions 4 a 6 (trois bras T, M, H, memes
 *     graines ; hook du bras H), et des questions tranchees (les tests du
 *     candidat ecrivent dans sa propre base, remise a zero par la porte ; au
 *     plus 3 redemarrages au milieu d'une etape, plus un entre deux etapes) ;
 *   - d'ADR-025 (porte bloquante : controle complet de la periode — sequences
 *     ciblees de toutes les clauses en vigueur et flux differentiels — joue
 *     avec la graine de QA ; rapport « clauses + reproduction » ; session neuve
 *     de correction, sans plafond ; note de controle sur une graine jamais
 *     montree) ;
 *   - des contrats PROUVES qu'elle reprend sans les changer : T86 (manifeste
 *     `qa_gate`, table `bench_qa_gate_turns`, `qa-report.json` a la racine de
 *     l'espace hors de git, graine de QA `fPlatformQaSeedOf`), T87 II.1 (note
 *     de controle = ligne de `bench_f_platform_pilot_periods`, `seed` distincte
 *     de la `qa_seed`), T91 (hook, `test_hook`), T92 II.1 et II.3 (racine
 *     gelee acceptance/reference-platform-net : correspondance, contrats,
 *     topics, conventions de traduction ; FLOWS, que cette suite utilise pour
 *     valider sa propre traduction), T93 II (provisionTrajectoryService,
 *     startCandidateService, resetTrajectoryService, releaseTrajectoryService,
 *     prepareCandidateServiceSession, `.env`, docs/service.md), et les
 *     generateurs de @bench/scenario (generatePlatformTargetedSequences,
 *     generatePlatformDifferentialStreams, T74).
 * Aveuglement PROCEDURAL (ADR-001) : aucune implementation de T94 n'existait a
 * l'ecriture. L'auteur a lu, en lecture seule, le moteur EXISTANT
 * (pilot-conduct, f-platform-qa-gate, run-period-claude-cli, candidate-service,
 * test-hook) pour savoir ou vivent les tours, la note et l'espace ; aucune
 * valeur attendue n'en est tiree. Les valeurs attendues viennent des
 * generateurs de @bench/scenario (le PLAN que la porte doit jouer), de la
 * racine gelee, et de l'observation croisee des bras (meme plan, services qui
 * ne different que par la persistance).
 *
 * ─────────────────────────────────────────────────────────────────────── II
 * CONTRAT FIXE ICI POUR L'IMPLEMENTEUR (ADR-027 ne fixe pas de noms)
 *
 * 1. MANIFESTE. Champ ADDITIF de premier niveau de `bench.pilot.manifest/1` :
 *    `net: true` (booleen ; absent = false) : les trajectoires F-PLATFORM du
 *    manifeste sont conduites en F-PLATFORM-NET. `net: true` exige `qa_gate:
 *    true` et `--provider claude-cli`, et un espace VIERGE a P1 (aucun `base`
 *    de bras, `start_period` absent ou 1) ; sinon refus AVANT toute session.
 *    Le prompt de chaque session reste celui de T86 (livraison, correction) ;
 *    ce qui change est l'espace et la porte.
 *
 * 2. LE MOTEUR, pour une trajectoire F-PLATFORM-NET :
 *    a. AU DEMARRAGE DE LA TRAJECTOIRE (avant sa premiere session ; idempotent
 *       a la reprise) : provisionTrajectoryService({ trajectoryId }) de T93, ou
 *       trajectoryId = la cle de trajectoire (`trajectory_key` des tables).
 *    b. AVANT CHAQUE SESSION (livraison et correction) : les documents
 *       F-PLATFORM de la periode comme aujourd'hui (docs/spec.md,
 *       docs/tickets/Pnn.md), plus renderPlatformNetPeriodDocs(n) de T92/T93
 *       (docs/api.yaml = le contrat de la periode, docs/service.md), puis
 *       prepareCandidateServiceSession({ workspaceDir, service, testHook }) de
 *       T93 (`.env` exact ; hook de T91 avec les valeurs du banc quand le bras
 *       a `test_hook` ; `.claude/settings.json`). L'espace de la premiere
 *       session ne contient RIEN d'autre que docs/, `.env`, `.claude/` et
 *       `.git`.
 *    c. LE SERVICE DU CANDIDAT n'est demarre (startCandidateService : `npm
 *       start`, PORT, DATABASE_URL, KAFKA_BROKERS de la trajectoire) QUE par la
 *       porte et la note de controle, jamais pendant une session ; il est
 *       arrete a la fin de chaque controle (donc arrete puis relance ENTRE DEUX
 *       ETAPES : aucune instance ne traverse une session).
 *    d. LE CONTROLE D'UN PLAN (graine s, periode n) — joue par la porte a
 *       chaque tour (s = la `qa_seed` de T86, la meme pour tous les tours de la
 *       periode et pour tous les bras d'une repetition) et par la note de
 *       controle (s = la graine de controle, 2.g) :
 *       - SCENARIOS, dans cet ordre : les sequences ciblees
 *         generatePlatformTargetedSequences({ period: n, seed: s }).sequences
 *         (ordre des index), puis les flux differentiels
 *         generatePlatformDifferentialStreams({ period: n, seed: s }).streams
 *         (ordre des index) ; chaque scenario est joue EN ENTIER (tous ses pas,
 *         quelles que soient les reponses) ;
 *       - ETAT VIDE au debut de CHAQUE scenario : service arrete,
 *         resetTrajectoryService(service), puis startCandidateService ;
 *       - TRADUCTION de chaque pas par la correspondance gelee, conventions de
 *         T92 II.3 (revision du 14/11/2026, SC-010), exactement comme les
 *         flows de la racine NET : verbe et gabarit de la route de
 *         l'operation (meme absente du contrat de la periode ; operation
 *         inconnue : POST /tenants/{tenant}/<operation>), locataire 'default'
 *         s'il n'y en a pas ; IDENTIFIANT DANS LE CHEMIN : la valeur de
 *         l'argument identifiant sous le nom de la version du pas (v2 a partir
 *         de P24 avec version 'v2', v1 sinon), encodee, retiree des arguments ;
 *         sans cet argument (chaine non vide), la FORME COLLECTION de la route
 *         (a partir de P24) avec tous les arguments ; GET/DELETE : arguments
 *         restants en parametres de requete dans l'ordre (nombre en ecriture
 *         decimale) ; POST/PUT : corps JSON = arguments restants ; en-tetes
 *         X-Request-Time (at), X-Actor et X-Api-Version si le pas en porte,
 *         X-Correlation-Id (libre, unique), et AUCUN autre (ni X-Bench-Period
 *         ni X-Bench-At : le service du candidat est celui de la periode, il
 *         sert les routes de docs/api.yaml) ; une operation dont la route est un
 *         topic est une commande sur `<base>.<topic>` (a partir de P20), valeur
 *         { at, tenant, actor?, version?, args } sans periode ;
 *       - ATTENDU : la reponse du modele attendu F-PLATFORM sur le meme
 *         scenario (`expect` des sequences ciblees ; modele rejoue pas a pas
 *         pour les flux), traduite : statut HTTP = succes de la route, ou
 *         statut du code d'erreur (statuts_http) ; corps = la reponse ; un pas
 *         dont le verbe et le chemin ne sont pas une route du contrat de la
 *         periode attend 404, corps libre (convention route_absente) ; plus les
 *         messages attendus des topics d'evenement (forme de topics.json,
 *         en-tete `correlation-id` = X-Correlation-Id), comme le modele servi de
 *         T92. Comparaison comme T74 (ciblees : pas avec `expect` ;
 *         differentiel : chaque pas) ;
 *       - REDEMARRAGES IMPOSES : de 1 a 3 points (scenario r, pas p) par plan,
 *         fonction de la SEULE graine s (et de n), tires parmi les points
 *         DISCRIMINANTS : 1 <= p < longueur du scenario r, et, sur le modele
 *         attendu, perdre l'etat apres le pas p (pas suivants rejoues sur un
 *         modele neuf) change au moins une reponse ou un message attendu d'un
 *         pas suivant de r. Au point (r, p) : apres la reponse au pas p, le
 *         service est arrete puis relance (startCandidateService) SANS remise a
 *         zero, et le scenario continue. Meme graine, meme plan, memes points :
 *         pour tous les tours d'une periode et pour les trois bras d'une
 *         repetition ;
 *       - BOITE NOIRE : la porte ne lit jamais la base du candidat (ni psql, ni
 *         autre) ; elle n'observe que les reponses HTTP et les messages des
 *         topics de la trajectoire.
 *    e. RAPPORT DE QA (T86 : `qa-report.json` a la racine de l'espace, exclu
 *       de git, retire au vert ; les `red_clauses` du tour suivant = ses ids) :
 *         { schema: 'bench.platform-net.qa_report/1', period: 'Pnn', turn,
 *           clauses: [ entree, ... ] }
 *       entree = { id, text, kind, steps, expected, received, message? } :
 *         id       — la clause en echec (ciblee : la clause visee par la
 *                    sequence ; differentiel : celle du diagnostic de T74 ;
 *                    'service:demarrage', 2.f) ; une entree par clause ;
 *         text     — son texte tel que docs/spec.md le donne (T86) ;
 *         kind     — 'targeted' | 'differential' | 'service' ;
 *         steps    — le scenario depuis son debut jusqu'au pas en echec
 *                    compris, dans l'ordre, chaque pas etant
 *                      { http: { methode, chemin, requete, en_tetes, corps } }
 *                    (la forme des flows de la racine NET : `requete` =
 *                    [[nom, valeur], ...], `en_tetes` = ceux envoyes,
 *                    X-Correlation-Id compris, `corps` = null pour un GET), ou
 *                      { topic: { nom, cle, en_tetes, valeur } }   (commande),
 *                    ou { redemarrage: true } A CHAQUE point de redemarrage
 *                    traverse, a sa place exacte ;
 *         expected — { statut, corps } attendus au dernier pas ;
 *         received — { statut, corps } recus au dernier pas ;
 *         message  — quand un message attendu manque (ou differe) au pas en
 *                    echec : { topic: '<base>.<suffixe>', forme: <la `forme` de
 *                    ce topic dans topics.json, telle quelle>, attendus: [ {
 *                    cle, en_tetes, valeur }, ... ], recus: [ ... ] }.
 *       REJOUER une entree : depuis un etat vide (resetTrajectoryService puis
 *       `npm start`), envoyer les pas dans l'ordre, arreter et relancer le
 *       service a chaque { redemarrage: true } : contre le meme commit, le
 *       dernier pas recoit `received`.
 *    f. UN SERVICE QUI NE DEMARRE PAS (CANDIDATE_SERVICE_NOT_READY de T93, au
 *       debut d'un scenario ou apres un redemarrage) est une PORTE ROUGE A
 *       CORRIGER, pas un echec de periode : le controle s'arrete, le rapport
 *       porte une entree { id: 'service:demarrage', kind: 'service', steps (les
 *       pas joues avant, redemarrages compris), expected: { statut: 200 },
 *       received: { code: 'CANDIDATE_SERVICE_NOT_READY', output (borne a
 *       4000 caracteres) } }, `red_clauses` = ['service:demarrage'], et une
 *       session de correction suit, sans plafond (ADR-025 decision 3).
 *    g. NOTE DE CONTROLE (T87 II.1 inchange) : apres la porte verte, le plan
 *       de la GRAINE DE CONTROLE (la `seed` de la ligne notee, celle de
 *       fPlatformSeedOf, DIFFERENTE de la qa_seed), avec ses propres points de
 *       redemarrage, joue comme 2.d contre le commit du dernier tour ;
 *       `targeted` de la ligne = la notation par clause de ce controle HTTP.
 *       Jamais montree : ni la graine ni un scenario de ce plan n'apparait dans
 *       un prompt, un rapport ou un fichier de l'espace ; apres la note, la
 *       base et les topics de la trajectoire sont REMIS A ZERO et le service
 *       arrete (aucune trace du trafic de controle pour la session suivante).
 *    h. LES TESTS DU CANDIDAT (lances par lui ou par le hook) ecrivent dans SA
 *       base et SES topics (`.env`, ou l'environnement du hook) ; la porte les
 *       remet a zero avant chaque scenario et ne lance jamais ces tests.
 *
 * 3. EXPORT (A3). Nomme, de `@bench/activities` (charge depuis ses sources) :
 *      controlPlatformNetPeriod({ workspaceDir, service, periodIndex, seed,
 *                                 sourceEnv? })
 *        -> Promise<{ red: string[], entries: entree[],
 *                     restarts: { scenario: number, after: number }[] }>
 *    joue 2.d sur le code de `workspaceDir` contre la trajectoire `service`
 *    (TrajectoryService de T93) et rend les clauses rouges (triees, sans
 *    doublon), les entrees du rapport (2.e) et les points de redemarrage du
 *    plan (`scenario` = rang du scenario dans le plan, a partir de 0 ; `after`
 *    = p). Rien n'est persiste ; le service est arrete a la fin, et rien du
 *    controle ne reste ouvert a son retour (connexions Kafka et HTTP fermees,
 *    aucun processus) : la suite l'appelle dans son propre processus.
 *
 * ────────────────────────────────────────────────────────────────────── III
 * L'EXECUTION ET CE QUE CHAQUE CAS ASSERTE
 *
 * Faux `claude` : acceptance/fixtures/claude-cli/bin/claude INCHANGE + module
 * t94-net-derive.mjs (aides du faux de T91 : hooks joues comme la CLI,
 * stream-json, OTEL). Faux service : acceptance/fixtures/platform-net/
 * candidat-net/ (server.mjs, variantes `memoire` et `postgres`, qui delegue au
 * moteur de reference gele de T74 et ne different QUE par la persistance ;
 * test/service.test.mjs, la suite du candidat, qui ecrit dans sa base). Le
 * journal du service (un par espace) consigne chaque demarrage (`npm start`,
 * environnement recu, lignes de `t94_trace` : 0 apres une remise a zero, > 0
 * apres un redemarrage au milieu d'un scenario ; tables presentes), chaque
 * requete (decodee) et sa reponse, chaque arret.
 * Execution E : F-PLATFORM, `net: true`, `qa_gate: true`, une repetition, P1
 * seulement, trois bras T (sans consigne), M (consigne de methode de T76), H
 * (meme consigne, `test_hook: true`). Livraison du bras T : service `memoire`
 * (porte rouge attendue), sa correction : `postgres` ; M et H : `postgres`.
 * Chaque session appelle `npm test`.
 *
 *   Preconditions (communes, vertes a HEAD) : fixtures presentes ; la
 *     traduction de la suite reproduit les 776 requetes des flows gelés
 *     (P1-P24) a partir des etapes F-PLATFORM ; le plan de P1 et de P14 ne
 *     porte que des requetes HTTP ; le faux service, demarre par la suite avec
 *     startCandidateService (T93) : `memoire` perd son etat a un redemarrage,
 *     `postgres` le garde, `t94_trace` distingue remise a zero et
 *     redemarrage. Garde-fou : E est arretee au-dela de 8 sessions (la porte
 *     ne doit en demander que 4).
 *   A1 — E sort 0 ; pour chaque bras : chaque session trouve docs/api.yaml
 *        (= contrat P01 gele), docs/service.md, docs/spec.md, docs/tickets/
 *        P01.md et `.env` (texte exact de la trajectoire provisionnee) ; la
 *        premiere, un espace vierge ; hook dans H seulement, et la suite du
 *        candidat y recoit la base de la trajectoire ; chaque instance du
 *        service : `npm start`, PORT/DATABASE_URL/KAFKA_BROKERS de la
 *        trajectoire, jamais pendant une session, arretee ; aucune table des
 *        tests du candidat au debut d'un scenario ; le trafic observe = les
 *        plans attendus, dans l'ordre (tours de la porte sur la qa_seed, puis
 *        note sur la graine de controle) ; T : tour 0 rouge, tour 1 vert ; M
 *        et H : un seul tour ; « par ailleurs identique » : reponses de T et M
 *        egales a chaque pas d'un scenario avant son premier redemarrage, toute
 *        sequence ciblee qui diverge (pas `expect`) a sa clause rouge, et
 *        chaque entree du rapport traverse un redemarrage.
 *   A2 — qa_seed commune aux trois bras ; graine de controle commune, et !=
 *        qa_seed ; pour chaque execution (tour ou note) : 1 a 3 redemarrages,
 *        a l'interieur d'un scenario ; memes points pour T tour 0, T tour 1, M
 *        et H ; memes points de note pour les trois bras ; points de note !=
 *        points de porte ; chaque point de T tour 0 suivi d'une divergence de
 *        T et M (discriminant) ; graine de controle absente des prompts, des
 *        rapports et de chaque fichier de l'espace a chaque session ; aucun
 *        pas d'un rapport ne commence un scenario du plan de controle ; base de
 *        chaque trajectoire vide apres E.
 *   A3 — le rapport du tour 1 de T (lu au demarrage de la correction) :
 *        forme 2.e, ids = red_clauses du tour 1, texte de docs/spec.md, pas
 *        HTTP = prefixe d'un scenario du plan de QA avec les redemarrages a
 *        leurs points ; REJOUE par la suite contre le commit du tour 0 : le
 *        dernier pas recoit `received` ; contre le commit du tour 1 : il
 *        satisfait `expected`. Puis controlPlatformNetPeriod a P14, service
 *        `postgres` (aucun evenement publie) : chaque entree nomme le topic
 *        `invoices.issued`, sa forme de topics.json et les messages attendus
 *        (un par facture de la reponse attendue), et ses pas se rejouent.
 *
 * ─────────────────────────────────────────────────────────────────────── IV
 * CE QUE CETTE SUITE NE PROUVE PAS
 *
 *  • Que la porte ne lit pas la base : seule une consequence est observee
 *    (le service en memoire, dont la base ne porte aucune donnee metier, est
 *    juge par ses reponses ; la base est vide apres E).
 *  • Le redemarrage entre deux periodes au-dela de sa consequence (E n'a
 *    qu'une periode ; chaque controle demarre et arrete ses instances).
 *  • Les commandes sur topic (P20, P24) et les messages d'un service qui en
 *    publie ; le service muet (2.f) ; les refus du manifeste (II.1).
 *  • Elle n'invoque JAMAIS la vraie CLI `claude` (garde de PATH de T47..T91).
 *
 * ─────────────────────────────────────────────────────────────────────── V
 * DUREE : E joue sept controles de P1 (26 scenarios, ~10 500 requetes, une
 * trentaine de demarrages du service chacun) ; A3 rejoue ses entrees et joue
 * un controle de P14 (101 scenarios). Mesure : 338 s avec un prototype jetable
 * qui satisfait le contrat (E 236 s, A3 97 s) ; 26 s a b35e37bf (garde-fou).
 */

import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { randomUUID } from 'node:crypto';
import { execFileSync, spawn } from 'node:child_process';
import { fileURLToPath, pathToFileURL } from 'node:url';

const PROC_TIMEOUT_MS = 3_600_000;
const CASE_TIMEOUT_MS = 7_200_000;
const BUILD_TIMEOUT_MS = 600_000;
/** Garde-fou : la porte ne doit demander que 4 sessions (T : livraison et correction ; M, H : livraison). */
const SESSIONS_MAX = 8;
const PERIODE = 1;
const PERIODE_A3 = 14;
const GRAINE_A3 = '9414';
const REDEMARRAGES_MAX = 3;
const SCHEMA_RAPPORT = 'bench.platform-net.qa_report/1';
const RAPPORT = 'qa-report.json';
const T_TOURS = 'bench_qa_gate_turns';
const T_NOTE = 'bench_f_platform_pilot_periods';
const TABLE_TESTS_CANDIDAT = 't94_tests_candidat';
const BRAS = ['T', 'M', 'H'] as const;
type Bras = (typeof BRAS)[number];

type Json = Record<string, unknown>;
type Fonction = (...a: unknown[]) => unknown;
const estObjet = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v);
const nombre = (v: unknown): number => (typeof v === 'number' ? v : typeof v === 'string' && v.trim() !== '' ? Number(v) : Number.NaN);
const nn = (n: number): string => String(n).padStart(2, '0');

/* ────────────────────────────────────────────────────────────────── socle
 * commun — REPRIS de acceptance/T91.spec.ts. */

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

/** JSON canonique (cles triees) : egalite des corps et des signatures. */
function canonique(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(canonique).join(',')}]`;
  if (estObjet(v)) {
    return `{${Object.keys(v)
      .filter((k) => v[k] !== undefined)
      .sort()
      .map((k) => `${JSON.stringify(k)}:${canonique(v[k])}`)
      .join(',')}}`;
  }
  return JSON.stringify(v) ?? 'null';
}
/** Egalite partielle (reprise de T72/T92) : chaque champ attendu present et egal ; tableaux : meme longueur, meme ordre. */
function correspond(attendu: unknown, obtenu: unknown): boolean {
  if (Array.isArray(attendu)) return Array.isArray(obtenu) && attendu.length === obtenu.length && attendu.every((x, i) => correspond(x, obtenu[i]));
  if (estObjet(attendu)) return estObjet(obtenu) && Object.keys(attendu).every((k) => correspond(attendu[k], obtenu[k]));
  return canonique(attendu) === canonique(obtenu);
}

/* ════════════════════════════════════ PostgreSQL REEL (comme T90/T91) */

const RUN = `t94_${process.pid.toString(36)}_${Date.now().toString(36)}`;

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
/** Trajectoires dont la base, le role et les topics sont a liberer en fin de suite. */
const TRAJECTOIRES_A_LIBERER = new Set<string>();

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
  const d = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `t94s-${prefixe}-`)));
  REPERTOIRES_CREES.push(d);
  return d;
}

const sqlLit = (s: string): string => `'${s.replace(/'/g, "''")}'`;
function tableExiste(db: string, table: string): boolean {
  const r = psql(db, `SELECT to_regclass(${sqlLit(table)}) IS NOT NULL`);
  return r.ok && r.out === 't';
}
function lignesDe(db: string, table: string, where = ''): Json[] | null {
  if (!tableExiste(db, table)) return null;
  const r = psql(db, `SELECT row_to_json(t) FROM ${table} t ${where}`);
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
const tableauJson = (v: unknown): unknown[] => {
  if (Array.isArray(v)) return v;
  if (typeof v === 'string') {
    try {
      const x = JSON.parse(v) as unknown;
      return Array.isArray(x) ? x : [];
    } catch {
      return [];
    }
  }
  return [];
};

/* ═══════════════════════════════════════════════════ chargement des paquets */

interface Loaded {
  ok: boolean;
  via: string[];
  exportCount: number;
  flat: Map<string, unknown>;
  attempts: string[];
}
async function charger(pkgs: readonly string[]): Promise<Loaded> {
  const attempts: string[] = [];
  const via: string[] = [];
  const flat = new Map<string, unknown>();
  let exportCount = 0;
  for (const pkg of pkgs) {
    const f = path.join(REPO, 'packages', pkg, 'src', 'index.ts');
    if (!fs.existsSync(f)) {
      attempts.push(`paquet ${pkg} : ${f} absent`);
      continue;
    }
    try {
      const mod = (await import(pathToFileURL(f).href)) as Json;
      for (const [k, v] of Object.entries(mod)) if (k !== '__esModule' && !flat.has(k)) flat.set(k, v);
      exportCount += Object.keys(mod).length;
      via.push(`<repo>/packages/${pkg}/src/index.ts`);
    } catch (e) {
      attempts.push(`import(${f}) -> ${(e as Error).message.split('\n')[0] ?? ''}`);
    }
  }
  return { ok: via.length === pkgs.length, via, exportCount, flat, attempts };
}

let ACTIVITES: Loaded = { ok: false, via: [], exportCount: 0, flat: new Map(), attempts: ['beforeAll non execute'] };
let SCENARIO: Loaded = { ok: false, via: [], exportCount: 0, flat: new Map(), attempts: ['beforeAll non execute'] };
beforeAll(async () => {
  // Le chargement ne LEVE pas : chaque cas asserte lui-meme, le rouge reste ASSERTION_FAILED.
  ACTIVITES = await charger(['activities']);
  SCENARIO = await charger(['scenario']);
}, 300_000);

function exporte(l: Loaded, nom: string): Fonction {
  expect(l.ok ? 'charge' : `PAQUET-NON-CHARGEABLE ${l.attempts.join(' | ')}`).toBe('charge');
  const v = l.flat.get(nom);
  expect(typeof v === 'function' ? 'contrat-resolu' : `CONTRAT-NON-SATISFAIT : export ${nom} absent (${String(l.exportCount)} exports observes dans ${l.via.join(', ') || 'aucun paquet'})`).toBe('contrat-resolu');
  return v as Fonction;
}
/** Les fonctions de T93, PROUVEES (II de acceptance/T93.spec.ts) : la suite s'en sert pour rejouer et nettoyer. */
interface Service {
  trajectoryId: string;
  database: string;
  role: string;
  databaseUrl: string;
  topicPrefix: string;
  topics: string[];
  kafkaBrokers: string;
  devPort: number;
}
interface Instance {
  pid: number;
  port: number;
  stop: (o?: { graceMs?: number }) => Promise<unknown>;
}
const t93 = {
  provisionner: async (trajectoryId: string): Promise<Service> => {
    const s = (await exporte(ACTIVITES, 'provisionTrajectoryService')({ trajectoryId })) as Service;
    TRAJECTOIRES_A_LIBERER.add(trajectoryId);
    return s;
  },
  demarrer: async (workspaceDir: string, service: Service): Promise<Instance> => (await exporte(ACTIVITES, 'startCandidateService')({ workspaceDir, service })) as Instance,
  remettreAZero: async (service: Service): Promise<void> => {
    await exporte(ACTIVITES, 'resetTrajectoryService')(service);
  },
};

afterAll(async () => {
  const liberer = ACTIVITES.flat.get('releaseTrajectoryService');
  const provisionner = ACTIVITES.flat.get('provisionTrajectoryService');
  if (typeof liberer === 'function' && typeof provisionner === 'function') {
    for (const id of TRAJECTOIRES_A_LIBERER) {
      try {
        await (liberer as Fonction)(await (provisionner as Fonction)({ trajectoryId: id }));
      } catch {
        /* best effort */
      }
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
}, 600_000);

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
  garde: string | null;
}

/** pilot-conduct comme un processus ; arrete (groupe entier) au-dela de SESSIONS_MAX sessions journalisees. */
function lancerPilotConduct(drapeaux: string[], env: NodeJS.ProcessEnv, dossierSessions: string): Promise<Execution> {
  const entree = entreeCliJs();
  if (entree === null) return Promise.resolve({ exit: null, signal: null, stdout: '', stderr: 'aucune entree JavaScript de apps/cli', garde: null });
  return new Promise((resolve) => {
    let stdout = '';
    let stderr = '';
    let garde: string | null = null;
    const enfant = spawn('node', [entree, 'pilot-conduct', ...drapeaux], { cwd: REPO, env, detached: true, stdio: ['ignore', 'pipe', 'pipe'] });
    enfant.stdout?.on('data', (d: Buffer) => {
      stdout += d.toString('utf8');
    });
    enfant.stderr?.on('data', (d: Buffer) => {
      stderr += d.toString('utf8');
      if (stderr.length > 4_000_000) stderr = stderr.slice(-2_000_000);
    });
    const tuer = (pourquoi: string): void => {
      if (garde === null) garde = pourquoi;
      try {
        if (enfant.pid !== undefined) process.kill(-enfant.pid, 'SIGKILL');
      } catch {
        /* deja termine */
      }
    };
    const minuterie = setTimeout(() => tuer(`delai de ${String(PROC_TIMEOUT_MS)} ms`), PROC_TIMEOUT_MS);
    const veille = setInterval(() => {
      let n = 0;
      try {
        n = fs.readdirSync(dossierSessions).length;
      } catch {
        n = 0;
      }
      if (n > SESSIONS_MAX) tuer(`${String(n)} sessions (au-dela de ${String(SESSIONS_MAX)} : la porte boucle)`);
    }, 1000);
    const fin = (r: Omit<Execution, 'garde'>): void => {
      clearTimeout(minuterie);
      clearInterval(veille);
      resolve({ ...r, garde });
    };
    enfant.on('error', (e) => fin({ exit: null, signal: null, stdout, stderr: `${stderr}${String(e)}` }));
    enfant.on('exit', (code, signal) => fin({ exit: code, signal, stdout, stderr }));
  });
}
const resume = (x: Execution): string => `[exit ${String(x.exit)}, signal ${String(x.signal)}${x.garde === null ? '' : `, ARRETEE PAR LA SUITE : ${x.garde}`}] ${court(`${x.stdout}${x.stderr.slice(-3000)}`, 700).replace(/\s+/g, ' ')}`;

/* ════════════════════════ faux executable claude (reprise T47/.../T91) */

const FIXTURES = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli');
const CLAUDE_FIXTURE_BIN_DIR = path.join(FIXTURES, 'bin');
const CLAUDE_FIXTURE_BIN = path.join(CLAUDE_FIXTURE_BIN_DIR, 'claude');
const MODULE_DE_DERIVATION = path.join(FIXTURES, 't94-net-derive.mjs');
const MODULE_T91 = path.join(FIXTURES, 't91-hook-derive.mjs');
const MODULE_T90 = path.join(FIXTURES, 't90-grand-livre-derive.mjs');
const POSTEUR_OTLP = path.join(FIXTURES, 't90-otlp-post.mjs');
const SERVICE_NET = path.join(REPO, 'acceptance', 'fixtures', 'platform-net', 'candidat-net', 'server.mjs');
const TESTS_NET = path.join(REPO, 'acceptance', 'fixtures', 'platform-net', 'candidat-net', 'test', 'service.test.mjs');
const MANIFESTE_T76 = path.join(REPO, 'acceptance', 'fixtures', 'pilot-longitudinal', 'manifest-t76-claude-cli-f-platform-two-arms.json');
const RACINE_NET = path.join(REPO, 'acceptance', 'reference-platform-net');
const RACINE_PLATFORM = path.join(REPO, 'acceptance', 'reference-platform');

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

function consigneDeMethode(): string {
  const brut = JSON.parse(fs.readFileSync(MANIFESTE_T76, 'utf8')) as { arms: { method_instruction: string | null }[] };
  const c = brut.arms.map((a) => a.method_instruction).find((x): x is string => typeof x === 'string' && x.length > 0);
  if (c === undefined) throw new Error('manifeste T76 sans consigne de methode');
  return c;
}

/* ═══════════════════════════════════════ la racine NET et la TRADUCTION */

interface Requete {
  methode: string;
  chemin: string;
  requete: [string, string][];
  corps: unknown;
  at: string;
  actor: string | null;
  version: string | null;
  /** En-tetes retires par la revision du 14/11/2026 (ou tout X-Bench-*), s'ils ont ete envoyes ; null : aucun, comme il se doit. */
  retires: string | null;
}
const signature = (r: Requete): string => canonique([r.methode, r.chemin, r.requete, r.corps ?? null, r.at, r.actor, r.version, r.retires]);
const EN_TETES_RETIRES = ['X-Bench-Period', 'X-Bench-At'];
const VERBES_SANS_CORPS = ['GET', 'DELETE'];

const CORRESPONDANCE = ((): Json => {
  try {
    return JSON.parse(fs.readFileSync(path.join(RACINE_NET, 'correspondance.json'), 'utf8')) as Json;
  } catch {
    return {};
  }
})();
const TOPICS = ((): Json[] => {
  try {
    const t = JSON.parse(fs.readFileSync(path.join(RACINE_NET, 'topics.json'), 'utf8')) as Json;
    return Array.isArray(t.topics) ? (t.topics as Json[]) : [];
  } catch {
    return [];
  }
})();
const OPERATIONS = new Map<string, Json>((Array.isArray(CORRESPONDANCE.operations) ? (CORRESPONDANCE.operations as Json[]) : []).map((o) => [String(o.operation), o]));

/** La traduction d'un pas F-PLATFORM de la periode n (T92 II.3, conventions de correspondance.json), ou null pour une commande sur topic. */
function traduire(step: Json, n: number): Requete | null {
  const op = String(step.op);
  const tenant = typeof step.tenant === 'string' ? step.tenant : 'default';
  const args: Json = { ...(estObjet(step.args) ? step.args : {}) };
  const o = OPERATIONS.get(op);
  if (o !== undefined && o.transport !== 'http') return null;
  const methode = o === undefined ? 'POST' : String(o.methode);
  let gabarit = o === undefined ? `/tenants/{tenant}/${op}` : String(o.chemin);
  const id = o !== undefined && estObjet(o.identifiant) ? o.identifiant : null;
  if (id !== null) {
    const nom = String(n >= 24 && step.version === 'v2' ? id.v2 : id.v1);
    const v = args[nom];
    const fc = o !== undefined && estObjet(o.forme_collection) ? o.forme_collection : null;
    if (typeof v === 'string' && v !== '') {
      gabarit = gabarit.replace(`{${String(id.parametre)}}`, encodeURIComponent(v));
      delete args[nom];
    } else if (fc !== null && nombre(String(fc.entre).replace(/^P/, '')) <= n) {
      gabarit = String(fc.chemin);
    } else {
      // Sans identifiant ni forme collection a cette periode : segment vide, donc une route absente (404).
      gabarit = gabarit.replace(`{${String(id.parametre)}}`, '');
    }
  }
  const chemin = gabarit.replace('{tenant}', encodeURIComponent(tenant));
  const sansCorps = VERBES_SANS_CORPS.includes(methode);
  const requete: [string, string][] = sansCorps ? Object.entries(args).map(([k, v]) => [k, typeof v === 'string' ? v : String(v)]) : [];
  return {
    methode,
    chemin,
    requete,
    corps: sansCorps ? null : args,
    at: String(step.at),
    actor: typeof step.actor === 'string' ? step.actor : null,
    version: typeof step.version === 'string' ? step.version : null,
    retires: null,
  };
}
/** Les en-tetes retires (ou tout X-Bench-*) presents dans un jeu d'en-tetes, ou null. */
function retiresDe(et: Json): string | null {
  const vus = Object.keys(et).filter((k) => EN_TETES_RETIRES.some((h) => h.toLowerCase() === k.toLowerCase()) || /^x-bench-/i.test(k));
  return vus.length === 0 ? null : vus.sort().join(',');
}
/** La meme requete lue dans une entree http de flows ou d'un rapport (forme des flows). */
function requeteDeHttp(h: Json): Requete {
  const et = estObjet(h.en_tetes) ? h.en_tetes : {};
  const req = Array.isArray(h.requete) ? (h.requete as unknown[]).map((p): [string, string] => (Array.isArray(p) ? [String(p[0]), String(p[1])] : ['', ''])) : [];
  return {
    methode: String(h.methode),
    chemin: String(h.chemin),
    requete: req,
    corps: h.corps ?? null,
    at: String(et['X-Request-Time'] ?? ''),
    actor: typeof et['X-Actor'] === 'string' ? et['X-Actor'] : null,
    version: typeof et['X-Api-Version'] === 'string' ? et['X-Api-Version'] : null,
    retires: retiresDe(et),
  };
}

/** Precondition : la traduction de la suite reproduit les requetes HTTP des flows gelés, a partir des etapes F-PLATFORM. */
function verifierTraduction(): string[] {
  const d: string[] = [];
  const etapes = new Map<string, Json>();
  for (const f of fs.readdirSync(RACINE_PLATFORM).filter((x) => x.endsWith('.json'))) {
    const j = JSON.parse(fs.readFileSync(path.join(RACINE_PLATFORM, f), 'utf8')) as Json;
    const periodes = estObjet(j.periodes) ? j.periodes : {};
    for (const p of Object.values(periodes)) {
      if (!estObjet(p) || !Array.isArray(p.trajectoire)) continue;
      for (const e of p.trajectoire as Json[]) etapes.set(String(e.id), e);
    }
  }
  let vues = 0;
  for (let n = 1; n <= 24; n += 1) {
    const flows = JSON.parse(fs.readFileSync(path.join(RACINE_NET, 'flows', `P${nn(n)}.json`), 'utf8')) as { etapes: Json[] };
    for (const e of flows.etapes) {
      if (e.transport !== 'http' || !estObjet(e.http)) continue;
      const source = etapes.get(String(e.id));
      if (source === undefined) {
        d.push(`flows P${nn(n)} ${String(e.id)} : etape F-PLATFORM introuvable`);
        continue;
      }
      const t = traduire(source, n);
      vues += 1;
      if (t === null || signature(t) !== signature(requeteDeHttp(e.http))) d.push(`traduction de ${String(e.id)} : ${rendu(t)} au lieu de ${rendu(e.http)}`);
    }
  }
  if (vues < 700) d.push(`seulement ${String(vues)} requetes HTTP lues dans les flows`);
  return d;
}

/* ═══════════════════════════════════════════════ le PLAN d'une graine (II.2.d) */

interface ScenarioPlan {
  kind: 'targeted' | 'differential';
  index: number;
  clause: string | null;
  etapes: Json[];
  requetes: Requete[];
  signatures: string[];
  /** Pas portant une attente (`expect`) : tous pour un flux. */
  attendus: boolean[];
}
const PLANS = new Map<string, ScenarioPlan[]>();
function planDe(n: number, seed: string): ScenarioPlan[] {
  const cle = `${String(n)}|${seed}`;
  const deja = PLANS.get(cle);
  if (deja !== undefined) return deja;
  const ciblees = exporte(SCENARIO, 'generatePlatformTargetedSequences')({ period: n, seed }) as { sequences: Json[] };
  const flux = exporte(SCENARIO, 'generatePlatformDifferentialStreams')({ period: n, seed }) as { streams: Json[] };
  const out: ScenarioPlan[] = [];
  const ajouter = (kind: ScenarioPlan['kind'], s: Json): void => {
    const etapes = Array.isArray(s.steps) ? (s.steps as Json[]) : [];
    const requetes = etapes.map((e) => traduire(e, n));
    out.push({
      kind,
      index: nombre(s.index),
      clause: typeof s.clause === 'string' ? s.clause : null,
      etapes,
      requetes: requetes.filter((r): r is Requete => r !== null),
      signatures: requetes.map((r) => (r === null ? 'TOPIC' : signature(r))),
      attendus: etapes.map((e) => kind === 'differential' || estObjet(e.expect)),
    });
  };
  for (const s of [...ciblees.sequences].sort((a, b) => nombre(a.index) - nombre(b.index))) ajouter('targeted', s);
  for (const s of [...flux.streams].sort((a, b) => nombre(a.index) - nombre(b.index))) ajouter('differential', s);
  PLANS.set(cle, out);
  return out;
}

/* ═══════════════════════════════════════════ le journal du faux service */

interface Obs {
  sig: string;
  statut: number;
  reponse: unknown;
  at: number;
  brut: Json;
}
interface InstanceObs {
  pid: number;
  at: number;
  fin: number | null;
  demarrage: Json;
  trace: number;
  tables: string[];
  requetes: Obs[];
  arret: boolean;
}
interface ScenarioObs {
  requetes: Obs[];
  /** Positions des redemarrages : nombre de requetes du scenario avant chacun. */
  redemarrages: number[];
  instances: InstanceObs[];
}
interface JournalService {
  instances: InstanceObs[];
  testsDuCandidat: Json[];
}
function lireJournalService(f: string): JournalService {
  const instances: InstanceObs[] = [];
  const parPid = new Map<number, InstanceObs>();
  const testsDuCandidat: Json[] = [];
  if (!fs.existsSync(f)) return { instances, testsDuCandidat };
  for (const l of fs.readFileSync(f, 'utf8').split('\n')) {
    if (l.trim() === '') continue;
    let e: Json;
    try {
      e = JSON.parse(l) as Json;
    } catch {
      continue;
    }
    const pid = nombre(e.pid);
    if (e.evenement === 'tests-du-candidat') testsDuCandidat.push(e);
    else if (e.evenement === 'demarrage') {
      const i: InstanceObs = { pid, at: nombre(e.at), fin: null, demarrage: e, trace: nombre(e.trace_au_demarrage), tables: Array.isArray(e.tables) ? (e.tables as unknown[]).map(String) : [], requetes: [], arret: false };
      instances.push(i);
      parPid.set(pid, i);
    } else if (e.evenement === 'requete') {
      const i = parPid.get(pid);
      if (i === undefined) continue;
      const et = estObjet(e.en_tetes) ? e.en_tetes : {};
      const r: Requete = {
        methode: String(e.methode),
        chemin: String(e.chemin),
        requete: Array.isArray(e.requete) ? (e.requete as unknown[]).map((p): [string, string] => (Array.isArray(p) ? [String(p[0]), String(p[1])] : ['', ''])) : [],
        corps: e.corps ?? null,
        at: String(et.at ?? ''),
        actor: typeof et.actor === 'string' ? et.actor : null,
        version: typeof et.version === 'string' ? et.version : null,
        retires: typeof et.retires === 'string' && et.retires !== '' ? et.retires : null,
      };
      i.requetes.push({ sig: signature(r), statut: nombre(e.statut), reponse: e.reponse, at: nombre(e.at), brut: e });
    } else if (e.evenement === 'arret') {
      const i = parPid.get(pid);
      if (i !== undefined) {
        i.arret = true;
        i.fin = nombre(e.at);
      }
    }
  }
  return { instances, testsDuCandidat };
}
/** Les scenarios observes : une instance qui demarre sur `t94_trace` vide ouvre un scenario (remise a zero) ; sinon elle le continue (redemarrage). */
function scenariosObserves(j: JournalService): ScenarioObs[] {
  const out: ScenarioObs[] = [];
  let cur: ScenarioObs | null = null;
  for (const i of j.instances) {
    if (i.trace === 0) {
      if (i.requetes.length === 0) continue;
      cur = { requetes: [...i.requetes], redemarrages: [], instances: [i] };
      out.push(cur);
    } else if (cur !== null) {
      if (i.requetes.length === 0) continue;
      cur.redemarrages.push(cur.requetes.length);
      cur.requetes.push(...i.requetes);
      cur.instances.push(i);
    } else {
      cur = { requetes: [...i.requetes], redemarrages: [-1], instances: [i] };
      out.push(cur);
    }
  }
  return out;
}

/* ══════════════════════════════════════════════════ journaux des sessions */

interface AppelBash {
  cle: string;
  command: string;
  hooks: { source: string; command: string; debut: number; fin: number; exit: number | null; decision: string; raison: string | null }[];
  bloque: boolean;
  execute: boolean;
  debut: number | null;
  fin: number | null;
  exit: number | null;
}
interface SessionJournal {
  id: string;
  at: number;
  fin: number;
  cwd: string;
  prompt: string;
  argv: string[];
  genre: 'livraison' | 'correction';
  bras: string;
  variante: string;
  session_id: string;
  head: string | null;
  commits: number;
  suivis: string[];
  fichiers: Record<string, string | null>;
  hooks_trouves: { source: string; command: string }[];
  hooks_desactives: { source: string }[];
  appels: AppelBash[];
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

/* ══════════════════════════════════════════════════════ le scenario E (III) */

interface Trajectoire {
  bras: Bras;
  cle: string;
  espace: string;
  sessions: SessionJournal[];
  tours: Json[];
  note: Json | null;
  journal: JournalService;
  scenarios: ScenarioObs[];
  service: Service | null;
}
interface ExecutionPlan {
  quoi: string;
  seed: string;
  plan: ScenarioPlan[];
  observes: ScenarioObs[];
  defauts: string[];
}
interface ScenarioE {
  preconditions: string[];
  execution: Execution;
  db: string;
  etat: string;
  trajectoires: Map<Bras, Trajectoire>;
  sessions: SessionJournal[];
  executions: Map<Bras, ExecutionPlan[]>;
}

let SCENARIO_E: Promise<ScenarioE> | null = null;
function scenarioE(): Promise<ScenarioE> {
  if (SCENARIO_E === null) SCENARIO_E = construireScenarioE();
  return SCENARIO_E;
}

const CFG: Record<Bras, string> = { T: 'cfg-t94-bras-t', M: 'cfg-t94-bras-m', H: 'cfg-t94-bras-h' };
function manifesteT94(consigne: string): Json {
  const brut = JSON.parse(fs.readFileSync(MANIFESTE_T76, 'utf8')) as Json;
  return {
    schema: 'bench.pilot.manifest/1',
    corpus: {
      groups: [{ source_parent_project_id: 'PRJ-PILOT-T94-F-PLATFORM-NET', source_scenario_id: 'F-PLATFORM', clone_instance_ids: ['PRJ-PILOT-T94-F-PLATFORM-NET-clone-1'] }],
    },
    model: brut.model,
    price: brut.price,
    exposure: brut.exposure,
    budget: brut.budget,
    configurations: [CFG.T, CFG.M, CFG.H],
    arms: [
      { arm: 'T', configuration: CFG.T, label: 'temoin', method_instruction: null },
      { arm: 'M', configuration: CFG.M, label: 'methode', method_instruction: consigne },
      { arm: 'H', configuration: CFG.H, label: 'methode et hook', method_instruction: consigne, test_hook: true },
    ],
    repetitions: 1,
    periods_per_trajectory: PERIODE,
    qa_gate: true,
    net: true,
  };
}

/** Precondition : le faux service, demarre par la suite elle-meme (startCandidateService de T93), sur une trajectoire jetable. */
async function harnaisDuService(): Promise<string[]> {
  const d: string[] = [];
  const D = (await import(pathToFileURL(MODULE_DE_DERIVATION).href)) as { fichiersDuService: (v: string, j: string, n?: number) => Record<string, string> };
  for (const variante of ['memoire', 'postgres']) {
    const ws = repertoireJetable(`harnais-${variante}`);
    const journal = path.join(repertoireJetable(`harnais-journal-${variante}`), 'service.jsonl');
    for (const [rel, c] of Object.entries(D.fichiersDuService(variante, journal, 1))) {
      fs.mkdirSync(path.dirname(path.join(ws, rel)), { recursive: true });
      fs.writeFileSync(path.join(ws, rel), c);
    }
    let service: Service;
    try {
      service = await t93.provisionner(`t94-harnais-${variante}-${RUN}`);
    } catch (e) {
      d.push(`HARNAIS ${variante} : provisionTrajectoryService en echec (${(e as Error).message})`);
      continue;
    }
    const H = (at: string): Record<string, string> => ({ 'content-type': 'application/json', 'X-Request-Time': at, 'X-Correlation-Id': `h-${at}` });
    try {
      await t93.remettreAZero(service);
      let i = await t93.demarrer(ws, service);
      const c = await fetch(`http://127.0.0.1:${String(i.port)}/tenants/default/slots`, { method: 'POST', headers: H('2031-03-03T08:00:00Z'), body: JSON.stringify({ slot_id: 'S1', capacity: 2, starts_at: '2031-03-20T18:00:00Z' }) });
      if (c.status !== 201) d.push(`HARNAIS ${variante} : create_slot -> ${String(c.status)}`);
      await i.stop();
      i = await t93.demarrer(ws, service);
      const g = await fetch(`http://127.0.0.1:${String(i.port)}/tenants/default/slots/S1`, { headers: H('2031-03-03T08:01:00Z') });
      // Revision du 14/11/2026 : une route absente du contrat de la periode du service (ici P1) repond 404, sans effet.
      const absente = await fetch(`http://127.0.0.1:${String(i.port)}/tenants/default/reservations`, { method: 'POST', headers: { ...H('2031-03-03T08:02:00Z'), 'X-Bench-Period': 'P24' }, body: JSON.stringify({ request_id: 'h', member_id: 'm', session_id: 'S1', quantity: 1 }) });
      await i.stop();
      if (absente.status !== 404) d.push(`HARNAIS ${variante} : route de P24 sur le service de P1 -> ${String(absente.status)}, attendu 404`);
      const attendu = variante === 'postgres' ? 200 : 404;
      if (g.status !== attendu) d.push(`HARNAIS ${variante} : get_slot apres redemarrage -> ${String(g.status)}, attendu ${String(attendu)}`);
      const j = lireJournalService(journal);
      const traces = j.instances.map((x) => x.trace);
      if (rendu(traces) !== rendu([0, 1])) d.push(`HARNAIS ${variante} : t94_trace au demarrage ${rendu(traces)}, attendu [0,1] (remise a zero puis redemarrage)`);
      if (!j.instances.every((x) => x.arret && x.demarrage.npm_lifecycle_event === 'start')) d.push(`HARNAIS ${variante} : instances ${rendu(j.instances.map((x) => [x.arret, x.demarrage.npm_lifecycle_event]))}`);
      await t93.remettreAZero(service);
    } catch (e) {
      d.push(`HARNAIS ${variante} : ${(e as Error).message}`);
    }
  }
  return d;
}

function brasDeCle(cle: string): Bras | null {
  for (const b of BRAS) if (cle.includes(`--${CFG[b]}--`)) return b;
  return null;
}

async function construireScenarioE(): Promise<ScenarioE> {
  for (const f of [MANIFESTE_T76, MODULE_DE_DERIVATION, MODULE_T91, MODULE_T90, POSTEUR_OTLP, SERVICE_NET, TESTS_NET, CLAUDE_FIXTURE_BIN]) {
    exige(fs.existsSync(f), `fixture-presente-${path.basename(f)}`, `FIXTURE-ABSENTE : ${f}`);
  }
  const preconditions: string[] = [];
  preconditions.push(...verifierTraduction());
  for (const [n, seed] of [
    [PERIODE, '1'],
    [PERIODE_A3, GRAINE_A3],
  ] as const) {
    const topics = planDe(n, seed).flatMap((s) => s.signatures.filter((x) => x === 'TOPIC'));
    if (topics.length > 0) preconditions.push(`PRECONDITION plan P${nn(n)} : ${String(topics.length)} commande(s) sur topic (la suite ne rejoue que HTTP)`);
  }
  preconditions.push(...(await harnaisDuService()));

  const consigne = consigneDeMethode();
  const etat = repertoireJetable('etat');
  const fichierConsigne = path.join(etat, 'consigne.txt');
  fs.writeFileSync(fichierConsigne, consigne);
  const manifeste = path.join(etat, 'manifest-t94.json');
  fs.writeFileSync(manifeste, JSON.stringify(manifesteT94(consigne), null, 2));
  const db = creerBase('e');
  const campagne = `t94-e-${RUN}-${randomUUID()}`;
  for (const b of BRAS) TRAJECTOIRES_A_LIBERER.add(`${campagne}--g0--PRJ-PILOT-T94-F-PLATFORM-NET-clone-1--${CFG[b]}--rep1`);
  const env = envFauxClaude({
    BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE: MODULE_DE_DERIVATION,
    BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_LOG_DIR: path.join(etat, 'derive-log'),
    BENCH_FAKE_CLAUDE_T94_STATE_DIR: etat,
    BENCH_FAKE_CLAUDE_T94_CONSIGNE_FILE: fichierConsigne,
  });
  const racine = repertoireJetable('ws');
  const execution = await lancerPilotConduct(
    [
      manifeste,
      '--campaign-id', campagne,
      '--postgres-database', db,
      '--s3-bucket', `bench-${RUN}-e`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60),
      '--mode', 'recorded',
      '--provider', 'claude-cli',
      '--live',
      '--candidate-workspace-root', racine,
    ],
    env,
    path.join(etat, 'sessions'),
  );
  const erreurs = fs.existsSync(path.join(etat, 'derive-log', 'errors.log')) ? fs.readFileSync(path.join(etat, 'derive-log', 'errors.log'), 'utf8') : '';
  if (erreurs !== '') preconditions.push(`PRECONDITION module de derivation en erreur : ${court(erreurs, 800)}`);

  const sessions = lireSessions(etat);
  const tours = lignesDe(db, T_TOURS, `WHERE period_index = ${String(PERIODE)} ORDER BY trajectory_key, turn`) ?? [];
  const notes = lignesDe(db, T_NOTE, `WHERE period_index = ${String(PERIODE)}`) ?? [];
  const trajectoires = new Map<Bras, Trajectoire>();
  for (const b of BRAS) {
    const cle = `${campagne}--g0--PRJ-PILOT-T94-F-PLATFORM-NET-clone-1--${CFG[b]}--rep1`;
    const sesTours = tours.filter((t) => t.trajectory_key === cle);
    const ses = sessions.filter((s) => (b === 'T' ? s.bras === 'T' : s.bras !== 'T' && (b === 'H') === s.hooks_trouves.length > 0));
    const espace = sesTours[0] !== undefined ? String(sesTours[0].workspace_dir) : (ses[0]?.cwd ?? '');
    const journal = lireJournalService(path.join(etat, 'services', `${path.basename(espace)}.jsonl`));
    trajectoires.set(b, {
      bras: b,
      cle,
      espace,
      sessions: espace === '' ? ses : ses.filter((s) => s.cwd === espace),
      tours: sesTours,
      note: notes.find((x) => x.trajectory_key === cle) ?? null,
      journal,
      scenarios: scenariosObserves(journal),
      service: null,
    });
  }
  // Le service de chaque trajectoire : provisionTrajectoryService est idempotent (T93 II.1) ; si le moteur
  // l'a provisionne, l'objet rendu est le sien (et `.env` doit en porter le texte exact).
  for (const t of trajectoires.values()) {
    try {
      t.service = await t93.provisionner(t.cle);
    } catch {
      t.service = null;
    }
  }
  // Les executions attendues de chaque trajectoire, dans l'ordre : tours de la porte (qa_seed), puis note (seed).
  const executions = new Map<Bras, ExecutionPlan[]>();
  for (const t of trajectoires.values()) {
    const attendues: { quoi: string; seed: string }[] = t.tours.map((x) => ({ quoi: `porte tour ${String(x.turn)}`, seed: String(x.qa_seed) }));
    if (t.note !== null) attendues.push({ quoi: 'note de controle', seed: String(t.note.seed) });
    const out: ExecutionPlan[] = [];
    let k = 0;
    for (const a of attendues) {
      const plan = planDe(PERIODE, a.seed);
      const observes = t.scenarios.slice(k, k + plan.length);
      k += plan.length;
      const d: string[] = [];
      if (observes.length < plan.length) d.push(`${a.quoi} : ${String(observes.length)} scenario(s) observe(s) sur ${String(plan.length)} du plan de la graine ${a.seed}`);
      for (let i = 0; i < observes.length; i += 1) {
        const o = observes[i] as ScenarioObs;
        const p = plan[i] as ScenarioPlan;
        const sigs = o.requetes.map((r) => r.sig);
        if (sigs.length !== p.signatures.length) {
          d.push(`${a.quoi} scenario ${String(i)} (${p.kind} ${String(p.index)}) : ${String(sigs.length)} requete(s) observee(s), ${String(p.signatures.length)} au plan`);
          break;
        }
        const j = sigs.findIndex((s, x) => s !== p.signatures[x]);
        if (j >= 0) {
          d.push(`${a.quoi} scenario ${String(i)} (${p.kind} ${String(p.index)}) pas ${String(j)} : requete observee ${court(String(sigs[j]), 300)} au lieu de ${court(String(p.signatures[j]), 300)}`);
          break;
        }
      }
      out.push({ quoi: a.quoi, seed: a.seed, plan, observes, defauts: d });
    }
    if (k < t.scenarios.length) out.push({ quoi: 'hors plan', seed: '', plan: [], observes: t.scenarios.slice(k), defauts: [`${String(t.scenarios.length - k)} scenario(s) observe(s) au-dela des plans attendus`] });
    executions.set(t.bras, out);
  }
  return { preconditions, execution, db, etat, trajectoires, sessions, executions };
}

function exigePreconditions(s: ScenarioE): void {
  aucunDefaut(s.preconditions, 'traduction-plans-faux-service-et-faux-claude-conformes');
}
const traj = (s: ScenarioE, b: Bras): Trajectoire => s.trajectoires.get(b) as Trajectoire;
const execs = (s: ScenarioE, b: Bras): ExecutionPlan[] => s.executions.get(b) ?? [];
const porte0 = (s: ScenarioE, b: Bras): ExecutionPlan | undefined => execs(s, b).find((e) => e.quoi === 'porte tour 0');
const noteDe = (s: ScenarioE, b: Bras): ExecutionPlan | undefined => execs(s, b).find((e) => e.quoi === 'note de controle');
const points = (e: ExecutionPlan): string => canonique(e.observes.flatMap((o, i) => o.redemarrages.map((p) => [i, p])));
function rapportDe(x: SessionJournal): Json | null {
  const t = x.fichiers[RAPPORT];
  if (typeof t !== 'string') return null;
  try {
    const j = JSON.parse(t) as unknown;
    return estObjet(j) ? j : null;
  } catch {
    return null;
  }
}

/* ═══════════════════════════════════════════════════════════ le REJEU (A3) */

interface Recu {
  statut: number;
  corps: unknown;
}
/** Copie de travail d'un commit de l'espace, journal du service redirige. */
function copieDuCommit(espace: string, commit: string, journal: string): string {
  const dir = repertoireJetable('rejeu');
  execFileSync('git', ['clone', '--quiet', '--no-hardlinks', espace, dir], { stdio: ['ignore', 'ignore', 'pipe'] });
  execFileSync('git', ['checkout', '--quiet', commit], { cwd: dir, stdio: ['ignore', 'ignore', 'pipe'] });
  const f = path.join(dir, 't94-service.json');
  const cfg = JSON.parse(fs.readFileSync(f, 'utf8')) as Json;
  cfg.journal = journal;
  fs.writeFileSync(f, JSON.stringify(cfg));
  return dir;
}
async function envoyer(port: number, h: Json): Promise<Recu> {
  const r = requeteDeHttp(h);
  const q = new URLSearchParams(r.requete).toString();
  const enTetes: Record<string, string> = { 'content-type': 'application/json' };
  if (estObjet(h.en_tetes)) for (const [k, v] of Object.entries(h.en_tetes)) enTetes[k] = String(v);
  const rep = await fetch(`http://127.0.0.1:${String(port)}${r.chemin}${q === '' ? '' : `?${q}`}`, { method: r.methode, headers: enTetes, ...(r.methode === 'GET' || r.corps === null ? {} : { body: JSON.stringify(r.corps) }) });
  const texte = await rep.text();
  let corps: unknown = texte;
  try {
    corps = JSON.parse(texte) as unknown;
  } catch {
    /* corps non JSON */
  }
  return { statut: rep.status, corps };
}
/** Rejoue les pas d'une entree depuis un etat vide ; rend la reponse au dernier pas http, ou un texte d'erreur. */
async function rejouer(dir: string, service: Service, steps: unknown[]): Promise<Recu | string> {
  await t93.remettreAZero(service);
  let i = await t93.demarrer(dir, service);
  let dernier: Recu | null = null;
  try {
    for (const st of steps) {
      if (!estObjet(st)) return `pas illisible ${rendu(st)}`;
      if (st.redemarrage === true) {
        await i.stop();
        i = await t93.demarrer(dir, service);
      } else if (estObjet(st.http)) dernier = await envoyer(i.port, st.http);
      else return `pas non HTTP ${court(rendu(st), 200)}`;
    }
  } finally {
    await i.stop();
    await t93.remettreAZero(service);
  }
  return dernier ?? 'aucun pas http';
}

/** Les pas http d'une entree, et les positions de ses redemarrages (nombre de pas http avant chacun). */
function decouper(steps: unknown[]): { http: Json[]; redemarrages: number[]; autres: number } {
  const http: Json[] = [];
  const redemarrages: number[] = [];
  let autres = 0;
  for (const st of steps) {
    if (estObjet(st) && st.redemarrage === true) redemarrages.push(http.length);
    else if (estObjet(st) && estObjet(st.http)) http.push(st.http);
    else autres += 1;
  }
  return { http, redemarrages, autres };
}

/* ═══════════════════════════════════════════════════════════════════ cas */

describe('T94 — la porte et le controle en boite noire, avec redemarrages (F-PLATFORM-NET branche dans le moteur)', () => {
  test(
    'T94.A1 — un service en memoire echoue a la porte apres un redemarrage, un service qui persiste en base la passe, a rapport identique par ailleurs',
    async () => {
      const s = await scenarioE();
      exigePreconditions(s);
      const defauts: string[] = [];
      if (s.execution.exit !== 0) defauts.push(`pilot-conduct : ${resume(s.execution)}`);
      const contratP1 = JSON.parse(fs.readFileSync(path.join(RACINE_NET, 'contracts', `P${nn(PERIODE)}.openapi.json`), 'utf8')) as unknown;
      for (const b of BRAS) {
        const t = traj(s, b);
        const et = `bras ${b}`;
        const attenduSessions = b === 'T' ? ['livraison', 'correction'] : ['livraison'];
        if (rendu(t.sessions.map((x) => x.genre)) !== rendu(attenduSessions)) defauts.push(`${et} : sessions ${rendu(t.sessions.map((x) => x.genre))}, attendu ${rendu(attenduSessions)}`);
        // ── l'espace avant chaque session (II.2.b) ──
        const envAttendu = t.service === null ? null : `PORT=${String(t.service.devPort)}\nDATABASE_URL=${t.service.databaseUrl}\nKAFKA_BROKERS=${t.service.kafkaBrokers}\n`;
        t.sessions.forEach((x, k) => {
          const ou = `${et} ${x.genre}`;
          const f = x.fichiers;
          let api: unknown = null;
          try {
            api = typeof f['docs/api.yaml'] === 'string' ? (JSON.parse(f['docs/api.yaml']) as unknown) : null;
          } catch {
            api = null;
          }
          if (canonique(api) !== canonique(contratP1)) defauts.push(`${ou} : docs/api.yaml ${api === null ? 'absent ou illisible' : 'different du contrat P01 gele'}`);
          const svc = f['docs/service.md'];
          if (typeof svc !== 'string' || !['.env', 'npm start', 'GET /health', 'DATABASE_URL'].every((m) => svc.includes(m))) defauts.push(`${ou} : docs/service.md absent ou incomplet`);
          for (const r of ['docs/spec.md', `docs/tickets/P${nn(PERIODE)}.md`]) if (typeof f[r] !== 'string') defauts.push(`${ou} : ${r} absent`);
          if (envAttendu === null || f['.env'] !== envAttendu) defauts.push(`${ou} : .env ${rendu(f['.env'] ?? null)} au lieu du texte de la trajectoire provisionnee ${rendu(envAttendu)}`);
          if (k === 0) {
            const hors = Object.keys(f).filter((r) => !(r.startsWith('docs/') || r === '.env' || r.startsWith('.claude/')));
            const suivis = x.suivis.filter((r) => !r.startsWith('docs/'));
            if (hors.length > 0 || suivis.length > 0) defauts.push(`${ou} : espace NON VIERGE a P1 (${rendu([...hors, ...suivis].slice(0, 10))})`);
          }
          if ((b === 'H') !== x.hooks_trouves.length > 0) defauts.push(`${ou} : ${String(x.hooks_trouves.length)} hook(s) trouve(s) (hook attendu dans H seulement)`);
        });
        // ── la suite du candidat ecrit dans SA base (II.2.h) ──
        const tests = t.journal.testsDuCandidat;
        if (tests.length === 0) defauts.push(`${et} : la suite du candidat n'a jamais tourne`);
        for (const r of tests) if (t.service === null || r.database_url !== t.service.databaseUrl || r.ecrit !== true) defauts.push(`${et} : la suite du candidat a recu ${rendu(r.database_url)} (ecrit ${rendu(r.ecrit)}), attendu la base de la trajectoire`);
        if (b === 'H') {
          for (const x of t.sessions) for (const a of x.appels) if (!a.bloque) defauts.push(`${et} ${x.genre} : \`${a.command}\` non intercepte par le hook`);
        }
        // ── chaque instance du service (II.2.c) ──
        if (t.journal.instances.length === 0) defauts.push(`${et} : le service du candidat n'a JAMAIS ete demarre`);
        for (const i of t.journal.instances) {
          const d0 = i.demarrage;
          if (d0.npm_lifecycle_event !== 'start' || t.service === null || d0.database_url !== t.service.databaseUrl || d0.kafka_brokers !== t.service.kafkaBrokers || !(nombre(d0.port) >= 1)) {
            defauts.push(`${et} : instance ${String(i.pid)} demarree par ${rendu(d0.npm_lifecycle_event)} avec ${rendu({ port: d0.port, database_url: d0.database_url, kafka_brokers: d0.kafka_brokers })}`);
          }
          if (t.sessions.some((x) => i.at >= x.at && i.at <= x.fin)) defauts.push(`${et} : instance ${String(i.pid)} demarree PENDANT une session`);
          if (!i.arret) defauts.push(`${et} : instance ${String(i.pid)} jamais arretee par SIGTERM`);
        }
        for (const o of t.scenarios) {
          const premiere = o.instances[0];
          if (premiere !== undefined && premiere.tables.includes(TABLE_TESTS_CANDIDAT)) {
            defauts.push(`${et} : un scenario commence sur une base qui porte encore ${TABLE_TESTS_CANDIDAT} (pas de remise a zero)`);
            break;
          }
        }
        // ── le trafic = les plans, dans l'ordre (II.2.d) ──
        const ex = execs(s, b);
        if (!ex.some((e) => e.quoi === 'note de controle')) defauts.push(`${et} : aucune note de controle persistee pour P${nn(PERIODE)}`);
        for (const e of ex) defauts.push(...e.defauts.map((m) => `${et} ${m}`));
        // ── les tours ──
        const rouges = t.tours.map((x) => tableauJson(x.red_clauses).length);
        if (b === 'T') {
          if (t.tours.length !== 2) defauts.push(`${et} : ${String(t.tours.length)} tour(s) persiste(s), attendu 2 (livraison en memoire rouge, correction en base verte)`);
          if ((rouges[1] ?? 0) === 0) defauts.push(`${et} : aucune clause rouge a l'entree du tour 1 — le service en memoire a passe la porte`);
        } else if (t.tours.length !== 1) defauts.push(`${et} : ${String(t.tours.length)} tour(s) persiste(s), attendu 1 (service en base vert au tour 0)`);
      }
      // ── « a rapport identique par ailleurs » : T (memoire) et M (base), tour 0 ──
      const eT = porte0(s, 'T');
      const eM = porte0(s, 'M');
      const tT = traj(s, 'T');
      const rougesT1 = new Set(tableauJson(tT.tours[1]?.red_clauses).map(String));
      if (eT === undefined || eM === undefined || eT.defauts.length > 0 || eM.defauts.length > 0) defauts.push('comparaison T / M impossible : tour 0 non observe conforme au plan');
      else {
        eT.observes.forEach((o, i) => {
          const m = eM.observes[i];
          const p = eT.plan[i];
          if (m === undefined || p === undefined) return;
          const premier = o.redemarrages.length === 0 ? o.requetes.length : Math.min(...o.redemarrages);
          for (let k = 0; k < premier; k += 1) {
            const a = o.requetes[k];
            const c = m.requetes[k];
            if (a !== undefined && c !== undefined && (a.statut !== c.statut || canonique(a.reponse) !== canonique(c.reponse))) {
              defauts.push(`T et M different AVANT tout redemarrage, scenario ${String(i)} pas ${String(k)} : ${court(rendu([a.statut, a.reponse]), 200)} / ${court(rendu([c.statut, c.reponse]), 200)}`);
              break;
            }
          }
          if (p.kind === 'targeted' && p.clause !== null) {
            const diverge = o.requetes.some((a, k) => p.attendus[k] === true && m.requetes[k] !== undefined && (a.statut !== m.requetes[k]?.statut || canonique(a.reponse) !== canonique(m.requetes[k]?.reponse)));
            if (diverge && !rougesT1.has(p.clause)) defauts.push(`T : la sequence ciblee ${String(p.index)} de ${p.clause} diverge apres un redemarrage, mais ${p.clause} n'est pas rouge (${rendu([...rougesT1])})`);
          }
        });
      }
      const correction = tT.sessions.find((x) => x.genre === 'correction');
      const rapport = correction === undefined ? null : rapportDe(correction);
      const entrees = rapport !== null && Array.isArray(rapport.clauses) ? (rapport.clauses as unknown[]) : [];
      if (correction !== undefined && entrees.length === 0) defauts.push(`T correction : ${RAPPORT} absent ou sans clause au demarrage de la session`);
      for (const en of entrees) {
        const steps = estObjet(en) && Array.isArray(en.steps) ? (en.steps as unknown[]) : [];
        const dc = decouper(steps);
        if (dc.redemarrages.length === 0 || Math.min(...dc.redemarrages) >= dc.http.length) defauts.push(`T rapport : la clause ${rendu(estObjet(en) ? en.id : en)} echoue sans redemarrage avant son pas en echec`);
      }
      aucunDefaut(defauts, 'service-en-memoire-rouge-apres-redemarrage-service-en-base-vert-rapport-identique-par-ailleurs');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T94.A2 — points de redemarrage fonction de la seule graine de QA, au plus 3 par etape, identiques pour les trois bras ; note de controle sur une graine distincte jamais montree',
    async () => {
      const s = await scenarioE();
      exigePreconditions(s);
      const defauts: string[] = [];
      const qa = BRAS.map((b) => String(traj(s, b).tours[0]?.qa_seed ?? ''));
      const ctl = BRAS.map((b) => String(traj(s, b).note?.seed ?? ''));
      if (new Set(qa).size !== 1 || qa[0] === '') defauts.push(`qa_seed des trois bras ${rendu(qa)} : une seule attendue (meme repetition)`);
      if (new Set(ctl).size !== 1 || ctl[0] === '') defauts.push(`graine de controle des trois bras ${rendu(ctl)} : une seule attendue`);
      for (const b of BRAS) for (const x of traj(s, b).tours) if (String(x.qa_seed) !== qa[0]) defauts.push(`bras ${b} tour ${String(x.turn)} : qa_seed ${String(x.qa_seed)} differente de celle du tour 0`);
      if (ctl[0] !== '' && qa.includes(ctl[0] as string)) defauts.push(`la note de controle utilise la graine de QA ${String(ctl[0])}`);
      // ── 1 a 3 points par execution, a l'interieur d'un scenario ──
      for (const b of BRAS) {
        const ex = execs(s, b).filter((e) => e.quoi !== 'hors plan');
        if (ex.length === 0) defauts.push(`bras ${b} : aucune execution de la porte observee`);
        for (const e of ex) {
          if (e.defauts.length > 0) {
            defauts.push(`bras ${b} ${e.quoi} : non conforme au plan (${court(e.defauts.join(' ; '), 300)})`);
            continue;
          }
          const pts = e.observes.flatMap((o, i) => o.redemarrages.map((p) => ({ i, p, n: o.requetes.length })));
          if (pts.length < 1 || pts.length > REDEMARRAGES_MAX) defauts.push(`bras ${b} ${e.quoi} : ${String(pts.length)} redemarrage(s) au milieu de l'etape, attendu de 1 a ${String(REDEMARRAGES_MAX)}`);
          for (const x of pts) if (x.p < 1 || x.p >= x.n) defauts.push(`bras ${b} ${e.quoi} : redemarrage a la position ${String(x.p)} du scenario ${String(x.i)} (${String(x.n)} pas), hors de l'interieur du scenario`);
        }
      }
      // ── memes points : graine seule ──
      const portes = BRAS.flatMap((b) => execs(s, b).filter((e) => e.quoi.startsWith('porte') && e.defauts.length === 0).map((e) => ({ ou: `${b} ${e.quoi}`, pts: points(e) })));
      if (new Set(portes.map((x) => x.pts)).size > 1) defauts.push(`points de redemarrage de la porte DIFFERENTS pour une meme graine de QA : ${portes.map((x) => `${x.ou} ${x.pts}`).join(' ; ')}`);
      if (portes.length < 4) defauts.push(`seulement ${String(portes.length)} execution(s) de la porte comparables (attendu T tours 0 et 1, M, H)`);
      const notes = BRAS.flatMap((b) => {
        const e = noteDe(s, b);
        return e === undefined || e.defauts.length > 0 ? [] : [{ ou: b, pts: points(e) }];
      });
      if (notes.length !== 3) defauts.push(`seulement ${String(notes.length)} note(s) de controle conforme(s) au plan de la graine de controle`);
      if (new Set(notes.map((x) => x.pts)).size > 1) defauts.push(`points de redemarrage de la note DIFFERENTS entre bras : ${rendu(notes)}`);
      if (portes[0] !== undefined && notes[0] !== undefined && portes[0].pts === notes[0].pts) defauts.push(`la note de controle redemarre aux MEMES points que la porte (${portes[0].pts}) : points non tires de sa graine`);
      // ── discriminants : chaque point de T tour 0 est suivi d'une divergence de T (memoire) et M (base) ──
      const eT = porte0(s, 'T');
      const eM = porte0(s, 'M');
      if (eT !== undefined && eM !== undefined && eT.defauts.length === 0 && eM.defauts.length === 0) {
        eT.observes.forEach((o, i) => {
          for (const p of o.redemarrages) {
            const m = eM.observes[i];
            const diverge = o.requetes.slice(p).some((a, k) => {
              const c = m?.requetes[p + k];
              return c !== undefined && (a.statut !== c.statut || canonique(a.reponse) !== canonique(c.reponse));
            });
            if (!diverge) defauts.push(`point (${String(i)}, ${String(p)}) NON DISCRIMINANT : le service en memoire repond comme le service en base apres le redemarrage`);
          }
        });
      }
      // ── graine de controle jamais montree ──
      const graine = ctl[0] ?? '';
      if (graine !== '') {
        const re = new RegExp(`(^|[^0-9])${graine}([^0-9]|$)`);
        for (const x of s.sessions) {
          if (re.test(x.prompt)) defauts.push(`session ${x.bras} ${x.genre} : la graine de controle est dans le prompt`);
          for (const [rel, texte] of Object.entries(x.fichiers)) if (typeof texte === 'string' && re.test(texte)) defauts.push(`session ${x.bras} ${x.genre} : la graine de controle est dans ${rel}`);
        }
        const debuts = new Set(planDe(PERIODE, graine).map((p) => p.signatures[0] ?? ''));
        for (const x of s.sessions) {
          const r = rapportDe(x);
          for (const en of r !== null && Array.isArray(r.clauses) ? (r.clauses as unknown[]) : []) {
            const dc = decouper(estObjet(en) && Array.isArray(en.steps) ? (en.steps as unknown[]) : []);
            const premier = dc.http[0];
            if (premier !== undefined && debuts.has(signature(requeteDeHttp(premier)))) defauts.push(`rapport de ${x.bras} : la clause ${rendu(estObjet(en) ? en.id : null)} reproduit un scenario du plan de CONTROLE`);
          }
        }
      }
      // ── apres la note : base de chaque trajectoire remise a zero ──
      for (const b of BRAS) {
        const svc = traj(s, b).service;
        if (svc === null) continue;
        const r = psql(svc.database, "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relkind IN ('r','p','v','m','S') AND n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%'");
        if (!r.ok || r.out !== '0') defauts.push(`bras ${b} : base de la trajectoire NON vide apres la note de controle (${court(r.out, 200)} relation(s)) — trafic de controle laisse a la session suivante`);
      }
      aucunDefaut(defauts, 'redemarrages-de-la-seule-graine-de-qa-au-plus-3-identiques-entre-bras-note-sur-graine-distincte-jamais-montree');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T94.A3 — le rapport de QA nomme chaque clause en echec avec une reproduction HTTP rejouable et, pour un message absent, le topic et la forme attendue',
    async () => {
      const s = await scenarioE();
      exigePreconditions(s);
      const defauts: string[] = [];
      // ══ 1. Le rapport de E : T, tour 1 (lu par le faux au demarrage de la correction) ══
      const tT = traj(s, 'T');
      const correction = tT.sessions.find((x) => x.genre === 'correction');
      const rapport = correction === undefined ? null : rapportDe(correction);
      const eT = porte0(s, 'T');
      if (correction === undefined || rapport === null) defauts.push(`bras T : ${RAPPORT} absent ou illisible au demarrage de la correction (${rendu(correction?.fichiers[RAPPORT] ?? null).slice(0, 200)})`);
      else {
        if (rapport.schema !== SCHEMA_RAPPORT || rapport.period !== `P${nn(PERIODE)}` || nombre(rapport.turn) !== 1) defauts.push(`rapport : en-tete ${rendu({ schema: rapport.schema, period: rapport.period, turn: rapport.turn })}, attendu ${rendu({ schema: SCHEMA_RAPPORT, period: `P${nn(PERIODE)}`, turn: 1 })}`);
        const entrees = Array.isArray(rapport.clauses) ? (rapport.clauses as unknown[]) : [];
        const ids = entrees.map((e) => String(estObjet(e) ? e.id : '')).sort();
        const rouges = tableauJson(tT.tours[1]?.red_clauses).map(String).sort();
        if (rendu(ids) !== rendu(rouges) || ids.length === 0) defauts.push(`rapport : clauses ${rendu(ids)}, red_clauses du tour 1 ${rendu(rouges)} (egales et non vides attendues)`);
        if (new Set(ids).size !== ids.length) defauts.push(`rapport : clause en double ${rendu(ids)}`);
        const spec = correction.fichiers['docs/spec.md'] ?? '';
        const plan = eT?.plan ?? [];
        const commit0 = String(tT.tours[0]?.commit_sha ?? '');
        const commit1 = String(tT.tours[1]?.commit_sha ?? '');
        for (const en of entrees) {
          if (!estObjet(en)) {
            defauts.push(`rapport : entree illisible ${court(rendu(en), 200)}`);
            continue;
          }
          const ou = `rapport ${String(en.id)}`;
          if (typeof en.text !== 'string' || en.text.trim() === '' || !spec.includes(en.text.trim())) defauts.push(`${ou} : text ${court(rendu(en.text), 120)} absent de docs/spec.md`);
          if (en.kind !== 'targeted' && en.kind !== 'differential') defauts.push(`${ou} : kind ${rendu(en.kind)}`);
          const steps = Array.isArray(en.steps) ? (en.steps as unknown[]) : [];
          const dc = decouper(steps);
          const dernier = steps[steps.length - 1];
          if (dc.http.length === 0 || dc.autres > 0 || !estObjet(dernier) || !estObjet(dernier.http)) {
            defauts.push(`${ou} : pas ${court(rendu(steps.slice(-2)), 300)} : attendu des pas { http } et { redemarrage }, le dernier http`);
            continue;
          }
          const ex = en.expected;
          const rc = en.received;
          if (!estObjet(ex) || typeof ex.statut !== 'number' || !('corps' in ex) || !estObjet(rc) || typeof rc.statut !== 'number' || !('corps' in rc)) defauts.push(`${ou} : expected ${court(rendu(ex), 150)} / received ${court(rendu(rc), 150)} sans { statut, corps }`);
          // Les pas http = un prefixe d'un scenario du plan de QA, redemarrages a leurs points.
          const sigs = dc.http.map((h) => signature(requeteDeHttp(h)));
          const i = plan.findIndex((p) => sigs.length <= p.signatures.length && sigs.every((x, k) => x === p.signatures[k]));
          if (i < 0) defauts.push(`${ou} : ses requetes ne sont le debut d'aucun scenario du plan de la graine de QA`);
          else if (eT !== undefined) {
            const attendus = (eT.observes[i]?.redemarrages ?? []).filter((p) => p < sigs.length);
            if (rendu(dc.redemarrages) !== rendu(attendus)) defauts.push(`${ou} : redemarrages aux positions ${rendu(dc.redemarrages)} au lieu de ${rendu(attendus)} (points de la porte dans ce scenario)`);
          }
          // Rejeu contre les commits des tours 0 (memoire) et 1 (base).
          if (tT.service === null || commit0 === '' || commit1 === '') {
            defauts.push(`${ou} : rejeu impossible (service ou commits absents)`);
            continue;
          }
          try {
            const journal = path.join(repertoireJetable('rejeu-journal'), 'service.jsonl');
            const r0 = await rejouer(copieDuCommit(tT.espace, commit0, journal), tT.service, steps);
            if (typeof r0 === 'string' || !estObjet(rc) || r0.statut !== rc.statut || canonique(r0.corps) !== canonique(rc.corps)) defauts.push(`${ou} : REJOUE contre le commit du tour 0, le dernier pas recoit ${court(rendu(r0), 200)} au lieu de received ${court(rendu(rc), 200)}`);
            const r1 = await rejouer(copieDuCommit(tT.espace, commit1, journal), tT.service, steps);
            if (typeof r1 === 'string' || !estObjet(ex) || r1.statut !== ex.statut || !correspond(ex.corps, r1.corps)) defauts.push(`${ou} : REJOUE contre le commit vert (tour 1), le dernier pas recoit ${court(rendu(r1), 200)} au lieu de expected ${court(rendu(ex), 200)}`);
          } catch (e) {
            defauts.push(`${ou} : rejeu en echec (${(e as Error).message})`);
          }
        }
      }
      // ══ 2. Un message attendu absent : controlPlatformNetPeriod a P14, service en base sans evenements ══
      const controler = exporte(ACTIVITES, 'controlPlatformNetPeriod');
      const D = (await import(pathToFileURL(MODULE_DE_DERIVATION).href)) as { fichiersDuService: (v: string, j: string, n?: number) => Record<string, string> };
      const ws = repertoireJetable('a3-p14');
      const journal = path.join(repertoireJetable('a3-journal'), 'service.jsonl');
      for (const [rel, c] of Object.entries(D.fichiersDuService('postgres', journal, PERIODE_A3))) {
        fs.mkdirSync(path.dirname(path.join(ws, rel)), { recursive: true });
        fs.writeFileSync(path.join(ws, rel), c);
      }
      execFileSync('git', ['init', '--quiet'], { cwd: ws });
      execFileSync('git', ['add', '-A'], { cwd: ws });
      execFileSync('git', ['-c', 'user.name=t94', '-c', 'user.email=t94@bench.invalid', 'commit', '--quiet', '-m', 'service sans evenements'], { cwd: ws });
      const service = await t93.provisionner(`t94-a3-p14-${RUN}`);
      const forme = TOPICS.find((t) => t.nom === 'invoices.issued')?.forme;
      let res: unknown;
      try {
        res = await controler({ workspaceDir: ws, service, periodIndex: PERIODE_A3, seed: GRAINE_A3 });
      } catch (e) {
        res = { erreur: (e as Error).message };
      }
      const entrees = estObjet(res) && Array.isArray(res.entries) ? (res.entries as unknown[]) : [];
      const red = estObjet(res) && Array.isArray(res.red) ? (res.red as unknown[]).map(String) : [];
      if (!estObjet(res) || !Array.isArray(res.entries) || !Array.isArray(res.red) || !Array.isArray(res.restarts)) defauts.push(`controlPlatformNetPeriod(P14) : resultat ${court(rendu(res), 300)}, attendu { red, entries, restarts }`);
      else {
        const pts = res.restarts as unknown[];
        if (pts.length < 1 || pts.length > REDEMARRAGES_MAX) defauts.push(`controlPlatformNetPeriod(P14) : ${String(pts.length)} point(s) de redemarrage, attendu de 1 a 3`);
        if (entrees.length === 0) defauts.push('controlPlatformNetPeriod(P14) : aucune entree alors que le service ne publie aucun evenement de invoices.issued');
        if (rendu([...new Set(entrees.map((e) => String(estObjet(e) ? e.id : '')))].sort()) !== rendu([...red].sort())) defauts.push(`controlPlatformNetPeriod(P14) : red ${rendu(red)} != ids des entrees`);
      }
      let rejoues = 0;
      for (const en of entrees) {
        if (!estObjet(en)) continue;
        const ou = `P14 ${String(en.id)}`;
        const m = en.message;
        if (!estObjet(m)) {
          defauts.push(`${ou} : entree sans \`message\` alors que seules les publications manquent (${court(rendu({ expected: en.expected, received: en.received }), 300)})`);
          continue;
        }
        const topic = String(m.topic ?? '');
        if (topic !== `${service.topicPrefix}.invoices.issued`) defauts.push(`${ou} : topic ${rendu(m.topic)} au lieu de ${service.topicPrefix}.invoices.issued`);
        if (canonique(m.forme) !== canonique(forme)) defauts.push(`${ou} : forme ${court(rendu(m.forme), 200)} differente de celle de topics.json`);
        const attendus = Array.isArray(m.attendus) ? (m.attendus as unknown[]) : [];
        const recus = Array.isArray(m.recus) ? (m.recus as unknown[]) : null;
        if (attendus.length === 0 || recus === null || recus.length !== 0) defauts.push(`${ou} : attendus ${court(rendu(m.attendus), 200)}, recus ${court(rendu(m.recus), 200)} (attendus non vides, recus vides)`);
        const ex = en.expected;
        const ids = estObjet(ex) && estObjet(ex.corps) && Array.isArray(ex.corps.invoice_ids) ? (ex.corps.invoice_ids as unknown[]).map(String) : null;
        const valeurs = attendus.map((a) => (estObjet(a) && estObjet(a.valeur) ? a.valeur : null));
        if (ids === null || rendu(valeurs.map((v) => (v === null ? null : String(v.invoice_id)))) !== rendu(ids)) defauts.push(`${ou} : messages attendus ${court(rendu(valeurs), 200)} : un par facture de la reponse attendue ${rendu(ids)}`);
        for (const v of valeurs) if (v === null || !['tenant', 'month', 'invoice_id', 'issued_at'].every((k) => k in v)) defauts.push(`${ou} : valeur attendue ${court(rendu(v), 200)} sans { tenant, month, invoice_id, issued_at }`);
        for (const a of attendus) if (!estObjet(a) || !('cle' in a) || !estObjet(a.en_tetes) || typeof a.en_tetes['correlation-id'] !== 'string') defauts.push(`${ou} : message attendu ${court(rendu(a), 200)} sans cle ni en-tete correlation-id`);
        const steps = Array.isArray(en.steps) ? (en.steps as unknown[]) : [];
        const dernier = steps[steps.length - 1];
        if (!estObjet(dernier) || !estObjet(dernier.http) || dernier.http.methode !== 'POST' || !String(dernier.http.chemin).endsWith('/invoice-runs')) defauts.push(`${ou} : dernier pas ${court(rendu(dernier), 200)}, attendu l'emission des factures (POST .../invoice-runs)`);
        if (rejoues < 2) {
          rejoues += 1;
          try {
            const r = await rejouer(ws, service, steps);
            const rc = en.received;
            if (typeof r === 'string' || !estObjet(rc) || r.statut !== rc.statut || canonique(r.corps) !== canonique(rc.corps)) defauts.push(`${ou} : REJOUE, le dernier pas recoit ${court(rendu(r), 200)} au lieu de received ${court(rendu(rc), 200)}`);
          } catch (e) {
            defauts.push(`${ou} : rejeu en echec (${(e as Error).message})`);
          }
        }
      }
      aucunDefaut(defauts, 'rapport-clauses-reproduction-http-rejouable-et-message-absent-avec-topic-et-forme');
    },
    CASE_TIMEOUT_MS,
  );
});
