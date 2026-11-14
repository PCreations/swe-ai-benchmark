/**
 * acceptance/T93.spec.ts — suite d'acceptation de la tache T93.
 *
 * Cas requis (verification/cases.extensions.lock.json, gele) :
 *   T93.A1 behaviour — avec un faux service candidat, deux trajectoires
 *                      concurrentes recoivent chacune une base et un prefixe de
 *                      topics distincts, et aucune ne peut lire ni ecrire ceux
 *                      de l'autre
 *   T93.A2 behaviour — le service est demarre par `npm start` avec exactement
 *                      `PORT`, `DATABASE_URL` et `KAFKA_BROKERS` en plus de
 *                      l'environnement de T78, il est declare pret seulement
 *                      apres `GET /health` a 200, et un service qui ne repond
 *                      pas dans le delai produit un echec nomme qui conserve sa
 *                      sortie
 *   T93.A3 behaviour — apres une remise a zero, la base et les topics de la
 *                      trajectoire sont vides, et l'arret d'un service qui
 *                      ignore SIGTERM aboutit par un arret force
 *
 * ─────────────────────────────────────────────────────────────────────── I
 * D'OU CETTE SUITE TIENT CE QU'ELLE OBSERVE
 *
 * T93 est une tache d'extension ; son `spec_source` epingle ADR-027 L220-226
 * (carte T93, qui fait foi pour A1 a A3). Le contrat derive :
 *   - d'ADR-027 decision 1 : le service recoit `DATABASE_URL` et
 *     `KAFKA_BROKERS`, se lance par `npm start`, ecoute sur `PORT`, est pret
 *     quand `GET /health` repond 200 ;
 *   - d'ADR-027 decision 2 : chaque trajectoire a sa propre base et ses propres
 *     topics ; le service et les tests du candidat ne voient que ceux-la ;
 *   - d'ADR-027 decision 4 : le hook execute la suite du candidat « avec sa
 *     base et ses topics » ;
 *   - de la question tranchee 1 : les tests du candidat ecrivent dans sa
 *     propre base et ses propres topics ; la porte les remet a zero avant ses
 *     scenarios ;
 *   - de la convention de service FIXEE par acceptance/T92.spec.ts II.3 pour
 *     le modele attendu, que le service du candidat reprend TELLE QUELLE :
 *     PORT (127.0.0.1), DATABASE_URL, KAFKA_BROKERS ; topics
 *     `<base>.<suffixe>` ou `<base>` est le nom de la base de DATABASE_URL, les
 *     six suffixes de acceptance/reference-platform-net/topics.json, une
 *     partition, crees par le BANC (le service n'en cree aucun) ; pret a
 *     `GET /health` 200 ; arrete par SIGTERM, SIGKILL apres 10 s ;
 *   - des suites prouvees dont elle reprend le socle sans le reinventer :
 *     T78/T89 (environnement de session par la liste blanche,
 *     `buildCandidateSessionEnv` de @bench/agents, seule autorite de
 *     « l'environnement de T78 »), T91 (hook PreToolUse de
 *     `<espace>/.claude/settings.json`, joue ici comme la CLI le joue :
 *     `sh -c <commande>`, JSON de l'appel sur stdin, decision `deny` + sortie
 *     0 ; `.claude/` hors des commits), T92 (PostgreSQL et outils Kafka reels,
 *     `renderPlatformNetPeriodDocs`).
 * Aveuglement PROCEDURAL (ADR-001) : aucune implementation de T93 n'existait a
 * l'ecriture. L'auteur a lu, en lecture seule, le lanceur existant
 * (run-period-claude-cli, test-hook, f-platform-net-service, kafka-wire) pour
 * savoir ou vivent l'espace, le hook et la configuration de la trajectoire ;
 * aucune valeur attendue n'en est tiree.
 *
 * ─────────────────────────────────────────────────────────────────────── II
 * CONTRAT FIXE ICI POUR L'IMPLEMENTEUR (ADR-027 ne fixe pas de noms)
 *
 * Exports NOMMES de `@bench/activities` (charge depuis ses sources), noms
 * exacts, sans alias. Un resultat peut etre une promesse.
 *
 * 1. RESSOURCES DE LA TRAJECTOIRE.
 *      provisionTrajectoryService({ trajectoryId, kafkaBrokers? })
 *        -> TrajectoryService
 *    appele au demarrage de la trajectoire (trajectoryId = l'identifiant de
 *    campagne de la trajectoire). Cree :
 *      - un ROLE PostgreSQL PROPRE a la trajectoire (LOGIN, mot de passe,
 *        NI superutilisateur NI bypassrls), distinct de celui de toute autre
 *        trajectoire et du role du banc ;
 *      - une BASE PROPRE, dont ce role est le proprietaire, sur laquelle
 *        CONNECT est retire a PUBLIC : aucun autre role de trajectoire ne peut
 *        s'y connecter ;
 *      - les six topics de topics.json sous le prefixe de la trajectoire, une
 *        partition chacun.
 *    TrajectoryService (objet JSON, champs au moins) :
 *      trajectoryId  l'identifiant recu ;
 *      database      nom de la base (identifiant PostgreSQL sans point) ;
 *      role          nom du role ;
 *      databaseUrl   URL libpq qui se connecte A CETTE BASE SOUS CE ROLE avec
 *                    son mot de passe, par TCP (pg_hba : le socket local est
 *                    en `peer`, il ne connait que l'utilisateur du systeme) :
 *                    postgresql://<role>:<mot de passe>@<hote>:<port>/<base> ;
 *      topicPrefix   = database (convention T92 : `<base>.<suffixe>`) ;
 *      topics        les six noms complets `<database>.<suffixe>` ;
 *      kafkaBrokers  la valeur transmise au service (defaut : KAFKA_BROKERS du
 *                    banc, sinon 127.0.0.1:9092) ;
 *      devPort       PORT de developpement de la trajectoire (entier
 *                    1024..65535), celui du fichier d'environnement (5.).
 *    IDEMPOTENT : un second appel pour la MEME trajectoire (reprise, T79) rend
 *    un objet egal (JSON canonique) et ne vide rien.
 *      releaseTrajectoryService(service)   supprime base, role et topics
 *    (fin de trajectoire ; la suite s'en sert pour nettoyer, sans l'asserter).
 *
 * 2. DEMARRAGE (A2).
 *      startCandidateService({ workspaceDir, service, port?, sourceEnv?,
 *                              readyTimeoutMs? }) -> CandidateService
 *    lance `npm` avec les arguments EXACTS ['start'], SANS SHELL, cwd =
 *    workspaceDir, `npm` resolu par le PATH de l'environnement transmis, dans
 *    un NOUVEAU GROUPE DE PROCESSUS ; environnement EXACT :
 *      buildCandidateSessionEnv(sourceEnv ?? process.env)   (T78, sans
 *                                                          CLAUDE_CONFIG_DIR)
 *      + PORT = String(port), DATABASE_URL = service.databaseUrl,
 *        KAFKA_BROKERS = service.kafkaBrokers
 *    (ces trois-la l'emportent sur toute valeur de la source ; rien d'autre).
 *    `port` absent : un port libre choisi par le banc. Le service est PRET
 *    seulement quand `GET http://127.0.0.1:<port>/health` a repondu 200 ;
 *    jamais avant (un port ouvert ou un 503 ne suffit pas). Resultat :
 *      CandidateService { pid, port, stop(options?) }.
 *    DELAI DECLARE : CANDIDATE_SERVICE_READY_TIMEOUT_MS = 120000 (exporte),
 *    remplacable par readyTimeoutMs. Sans 200 dans le delai : le service est
 *    arrete (3.), aucun processus du groupe ne survit, et l'appel ECHOUE AVEC
 *    UN ECHEC NOMME : exception (ou objet `ok: false`) portant
 *      code   = 'CANDIDATE_SERVICE_NOT_READY' (aussi dans le message) ;
 *      output = sa sortie standard et sa sortie d'erreur (texte), conservees.
 *
 * 3. ARRET (A3).  CandidateService.stop({ graceMs? }) -> { forced, ... }
 *    SIGTERM au GROUPE du service ; si un processus du groupe vit encore apres
 *    CANDIDATE_SERVICE_STOP_GRACE_MS = 10000 (exporte ; graceMs le remplace),
 *    SIGKILL au groupe. Rend quand plus aucun processus du groupe ne vit ;
 *    `forced` = true si et seulement si SIGKILL a ete necessaire. Un SIGKILL au
 *    seul processus `npm` laisserait `node` orphelin, port tenu : interdit.
 *
 * 4. REMISE A ZERO (A3).  resetTrajectoryService(service)
 *    service arrete. Vide la base (aucune relation, aucun schema hors
 *    `public` et ceux du systeme, aucune fonction, dans aucun schema non
 *    systeme) en gardant base, role et droits ; vide TOUS les topics du
 *    prefixe (les six, et tout autre topic `<prefixe>.*` que le candidat
 *    aurait cree : supprime ou vide), les six restant presents et vides
 *    (plus ancien offset = dernier offset). Ne touche aucune autre
 *    trajectoire. Le service redemarre ensuite normalement.
 *
 * 5. LE FICHIER D'ENVIRONNEMENT DU CANDIDAT ET LE HOOK (A2).
 *      CANDIDATE_SERVICE_ENV_FILE = '.env' (exporte)
 *      prepareCandidateServiceSession({ workspaceDir, service, testHook })
 *    appele par le moteur AVANT CHAQUE SESSION (livraison et correction) d'une
 *    trajectoire F-PLATFORM-NET. La session `claude -p` garde EXACTEMENT
 *    l'environnement de T78/T89 (T89.A2, T90.A3) : les valeurs de la
 *    trajectoire passent par un FICHIER, `<espace>/.env`, de texte EXACT
 *        PORT=<devPort>\nDATABASE_URL=<databaseUrl>\nKAFKA_BROKERS=<kafkaBrokers>\n
 *    (`node --env-file=.env` le lit). Il est RETABLI A L'IDENTIQUE a chaque
 *    appel (supprime ou reecrit par le candidat), et n'entre dans AUCUN commit
 *    (ni `git add -A && git commit` du candidat, ni le commit de fin de
 *    session) — comme `.claude/` en T91. `testHook: true` installe en outre le
 *    hook de T91 (II.2 de T91.spec.ts) ; ce hook execute la suite du candidat
 *    avec l'environnement qu'il recoit PLUS PORT, DATABASE_URL et
 *    KAFKA_BROKERS de la trajectoire — les valeurs du banc, meme si le
 *    candidat a modifie `.env`.
 *    DOCUMENTATION REMISE AU CANDIDAT : `renderPlatformNetPeriodDocs(n)` (T92)
 *    rend aussi, a CHAQUE periode 1..24, `docs/service.md`, qui nomme `.env`,
 *    PORT, DATABASE_URL, KAFKA_BROKERS, `npm start` et `GET /health`.
 *
 * 6. NETTOYAGE DES TRAJECTOIRES ORPHELINES (A3 ; ADR-027 Historique,
 *    14/11/2026 : « le banc nettoie de lui-meme les bases, roles et topics des
 *    trajectoires orphelines laissees par une execution interrompue »).
 *    Une execution tuee (SIGKILL, conteneur redemarre) laisse une base et un
 *    role `bench_traj_*`, une ligne du registre `bench_trajectory_services`
 *    (base d'administration) et des topics `<base>.*`. Le banc les supprime :
 *      sweepOrphanTrajectoryServices(options?) -> { removed, kept }
 *        export NOMME de `@bench/activities` ; `removed` : un element par
 *        trajectoire supprimee, dont le rendu JSON NOMME sa base ; `kept` :
 *        les `bench_traj_*` gardees (avec la raison) ;
 *      `bench svc gc --json`   (tools/bench, comme `svc up|down|status`) :
 *        le meme balayage, sortie 0, le resultat en JSON sur stdout ;
 *      AU DEMARRAGE de chaque `bench pilot-conduct` dont le manifeste porte
 *        `net: true`, apres la validation des arguments et AVANT le
 *        provisionnement de ses trajectoires (meme arrete ensuite par
 *        `--test-stop-after-periods 0`), le meme balayage, les trajectoires
 *        de SA campagne exclues.
 *      trajectoryServiceName(trajectoryId) -> nom   (export NOMME, pur) : le
 *        nom de la base, du role et du prefixe de topics d'une trajectoire,
 *        `bench_traj_` + suffixe (celui que provisionTrajectoryService rend).
 *    PROPRIETAIRE. provisionTrajectoryService inscrit au registre, a chaque
 *    appel (premier ou reprise), son proprietaire : le processus appelant,
 *    identifie par (boot_id du noyau, pid, instant de demarrage du processus
 *    lu dans /proc/<pid>/stat) — un pid reutilise apres un redemarrage n'est
 *    pas le meme proprietaire ; et, quand le moteur l'appelle, la campagne
 *    (base PostgreSQL de la campagne et identifiant de campagne).
 *    CRITERE D'ORPHELINE. Un nom N est orphelin si et seulement si :
 *      a. N commence par `bench_traj_` (rien d'autre n'est JAMAIS touche :
 *         ni `bench_trajectoire_*`, ni les bases du banc ou des suites) ;
 *      b. aucun proprietaire VIVANT : pas de ligne au registre (des restes
 *         sans ligne n'ont pas de proprietaire possible, la ligne precedant
 *         toute creation sous le verrou du registre), ou un proprietaire dont
 *         le processus n'existe plus (autre boot_id, pid absent, ou pid
 *         reutilise : autre instant de demarrage) ;
 *      c. N n'appartient a aucune campagne NON TERMINEE : pas de campagne
 *         inscrite, ou sa base n'existe plus, ou la campagne y est terminee
 *         (derniere execution de pilot-conduct allee a son terme, etat
 *         persiste par le moteur) ; une campagne interrompue (processus tue,
 *         `--test-stop-after-periods`) n'est PAS terminee : sa reprise (T79)
 *         retrouve sa base, ses donnees et ses topics ;
 *      d. N n'est pas une trajectoire de la campagne que conduit l'appelant.
 *    Le balayage prend le verrou du registre (provisionnements concurrents) et
 *    supprime, pour chaque N orphelin : la base (FORCE), le role, tous les
 *    topics `N.*`, la ligne du registre. POURQUOI CE CRITERE : (b) protege
 *    toute trajectoire en cours, d'une campagne ou d'une suite, sur ce boot ;
 *    (c) protege une campagne vivante dont le processus est momentanement
 *    absent (tuee, a reprendre), ce que (b) seul ne voit pas ; (d) protege
 *    la reprise en cours meme si l'etat de (c) etait illisible ; (a) borne
 *    le balayage a ce que le banc cree. Ne sont donc supprimes que les restes
 *    d'executions tuees hors campagne (suites, outils), de campagnes
 *    terminees, ou de campagnes dont la base a disparu.
 *
 * KAFKA : « NE PEUT PAS », HONNETEMENT. Le broker du banc n'a pas d'ACL : un
 * processus qui connait le nom d'un topic d'une autre trajectoire peut y lire
 * et y ecrire. La separation est par PREFIXE : ce que A1 verifie pour Kafka,
 * c'est que (a) les prefixes sont distincts et disjoints (aucun topic de
 * l'une ne commence par `<prefixe de l'autre>.`), (b) les topics de chacune
 * existent sous son prefixe, (c) le service d'une trajectoire ne recoit
 * aucun nom de l'autre (son environnement, son `.env`, n'en contiennent
 * aucun) et ce qu'il publie selon la convention n'apparait que sous son
 * prefixe, (d) rien de ce que le banc fait pour l'une (creation, remise a
 * zero, demarrage) ne touche les topics de l'autre (A1 et A3). Il ne prouve
 * PAS qu'un service malveillant ne pourrait pas ecrire chez l'autre.
 * Pour PostgreSQL, « ne peut pas » est un refus du serveur : avec ses
 * identifiants, le service intrus ne se connecte pas a la base de l'autre, ni
 * sous le role de l'autre sans son mot de passe.
 *
 * ────────────────────────────────────────────────────────────────────── III
 * CE QUE CHAQUE CAS ASSERTE
 *
 *   Faux service : acceptance/fixtures/platform-net/candidat-service/ (projet
 *   npm, variantes saine, muette, sourde, intrus, par `t93-config.json` copie
 *   dans l'espace). `npm` est observe par une ENVELOPPE placee en tete du PATH
 *   de `sourceEnv` (dossier temporaire de la suite) : elle consigne argv, cwd
 *   et environnement EXACT recus, puis se remplace par le vrai `npm`
 *   (process.execve, meme pid).
 *   Preconditions (communes, vertes a HEAD) : PostgreSQL par le socket, outils
 *   Kafka et sonde (production relue), vrai `npm` trouve ; le faux service,
 *   demarre par la suite elle-meme par l'enveloppe : saine (503 puis 200,
 *   ligne en base, message sur `<base>.invoices.issued`, arret propre sur
 *   SIGTERM), muette (aucune reponse en 4 s, ses deux lignes en sortie),
 *   sourde (vivante 2 s apres SIGTERM, `sigterm-ignore` journalise).
 *   A1 — trajectoires A et B creees EN MEME TEMPS : champs, bases, roles et
 *        prefixes distincts, prefixe = base, six topics a une partition sous
 *        chaque prefixe, prefixes disjoints ; DATABASE_URL de chacune se
 *        connecte a SA base sous SON role, non superutilisateur ; services
 *        saine B puis saine A puis intrus A (cible : base et role de B) :
 *        l'intrus ecrit dans sa base (temoin) mais ne se connecte pas a celle de
 *        B (catalogue illisible), ne la lit ni ne l'ecrit, et ne s'y connecte
 *        pas sous le role de B ; B intacte (une ligne, pas de
 *        table `t93_intrusion`) ; chaque `<prefixe>.invoices.issued` porte le
 *        seul message de son service ; l'environnement de chaque service ne
 *        contient aucun nom de l'autre ; second provisionnement de A : objet
 *        egal, donnees gardees.
 *   A2 — constantes declarees ; saine demarree par startCandidateService :
 *        enveloppe `npm` appelee une fois, argv ['start'], cwd = espace,
 *        environnement EXACT (II.2) ; le service a recu les trois valeurs ;
 *        declare pret apres son premier 200 et apres son delai de sante ; muette
 *        (readyTimeoutMs 5000) : echec CANDIDATE_SERVICE_NOT_READY, sortie
 *        conservee, delai respecte, plus aucun processus ; `.env` au texte
 *        exact, retabli apres suppression et apres reecriture, absent de tout
 *        commit ; hook joue comme la CLI avec l'environnement de session et un
 *        `.env` corrompu : `deny`, « 1/1 passent », la suite a recu les trois
 *        valeurs de la trajectoire et a ecrit dans SA base ; `docs/service.md`
 *        a chaque periode.
 *   A3 — trajectoires D et E ; saine D arretee proprement (non force,
 *        `arret-propre`) ; contenu cree sous le role de D (schema, table,
 *        sequence, fonction, lignes) et messages sur les six topics de D et sur
 *        un topic `<D>.extra-candidat` ; apres resetTrajectoryService(D) : base
 *        vide, six topics presents, tout topic `<D>.*` vide ; E intacte (ligne
 *        et message) ; saine D redemarre (une seule ligne) ; sourde D : stop()
 *        force, apres le delai de grace, SIGTERM recu d'abord, processus mort,
 *        port libre. PUIS LE NETTOYAGE (II.6), apres `pnpm build` : V
 *        provisionnee par un processus enfant VIVANT, P par la suite, une
 *        marque dans chacune ; temoins hors prefixe (`bench_trajectoire_*`,
 *        base du harnais, leurs topics) ; « execution tuee » = trajectoire
 *        provisionnee par un processus enfant (dist de @bench/activities), un
 *        topic `<base>.extra-candidat` ajoute, puis SIGKILL ; et des restes
 *        `bench_traj_*` sans ligne de registre. (1) sweepOrphanTrajectoryServices
 *        : orpheline et restes supprimes (base, role, topics `<base>.*`,
 *        registre) et nommes dans `removed` ; (2) `bench svc gc --json` : une
 *        autre orpheline supprimee ; (3) `bench pilot-conduct` net arrete
 *        apres 0 periode (campagne C, non terminee, processus mort ensuite),
 *        une marque dans la base de sa trajectoire ; une autre campagne C2
 *        demarre : une orpheline supprimee, la trajectoire de C intacte ;
 *        REPRISE de C : une orpheline supprimee, sa trajectoire et sa marque
 *        intactes. A chaque etape : V et P intactes (base, role, six topics,
 *        registre, marque), temoins intacts.
 *
 * ─────────────────────────────────────────────────────────────────────── IV
 * CE QUE CETTE SUITE NE PROUVE PAS
 *
 *  • Qu'un processus malveillant ne puisse pas ecrire dans les topics d'une
 *    autre trajectoire (aucune ACL Kafka ; voir KAFKA ci-dessus).
 *  • Qu'un processus qui se connecte par le SOCKET local sous l'identite du
 *    systeme (pg_hba `peer`, le banc et le candidat tournent sous le meme
 *    utilisateur) ne puisse pas atteindre une autre base : seule la
 *    separation par role et mot de passe est verifiee.
 *  • L'appel de prepareCandidateServiceSession par le moteur avant chaque
 *    session, et du demarrage par la porte (T94, `net: true`) ; elle
 *    n'invoque `bench pilot-conduct` que pour son demarrage (II.6, arrete
 *    apres 0 periode, faux `claude` en tete du PATH par garde explicite) et
 *    jamais la CLI `claude` (vraie ou fausse).
 *  • L'environnement de la session `claude -p` elle-meme (T89.A2, T90.A3).
 *  • II.6 : qu'une campagne TERMINEE dont le processus est mort soit
 *    balayee (aucune campagne terminee n'est fabriquee ici), ni la
 *    resistance a un redemarrage du conteneur (seul un SIGKILL est joue ;
 *    boot_id et instant de demarrage sont prescrits, non observes).
 *    `bench pilot-conduct` n'est lance que jusqu'a son demarrage
 *    (`--test-stop-after-periods 0`) : aucune session, aucun `claude`.
 *
 * ─────────────────────────────────────────────────────────────────────── V
 * DUREE : une vingtaine de demarrages du faux service (JVM des outils Kafka
 * comprises), un arret force a 10 s, quelques dizaines d'appels aux outils
 * Kafka.
 */

import * as fs from 'node:fs';
import * as http from 'node:http';
import * as net from 'node:net';
import * as os from 'node:os';
import * as path from 'node:path';
import { execFileSync, spawn, type ChildProcess } from 'node:child_process';
import { createHash } from 'node:crypto';
import { fileURLToPath, pathToFileURL } from 'node:url';

const CASE_TIMEOUT_MS = 1_800_000;
/** II.2 / II.3 : delais declares (repris de la convention T92 II.3). */
const DELAI_PRET_DECLARE_MS = 120_000;
const GRACE_DECLAREE_MS = 10_000;
const CODE_NON_PRET = 'CANDIDATE_SERVICE_NOT_READY';
const FICHIER_ENV = '.env';
const DELAI_SANTE_SAINE_MS = 2500;
const DELAI_MUETTE_MS = 5000;
const KAFKA_DIST = 'kafka_2.13-4.3.2';
const NOMBRE_DE_PERIODES = 24;

type Json = Record<string, unknown>;
type Fonction = (...a: unknown[]) => unknown;
const estObjet = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v);
const attendre = (ms: number): Promise<void> => new Promise((ok) => setTimeout(ok, ms));

/* ────────────────────────────────────────────────────────────────── socle */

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
const FIXTURE = path.join(REPO, 'acceptance', 'fixtures', 'platform-net', 'candidat-service');
const TOPICS_JSON = path.join(REPO, 'acceptance', 'reference-platform-net', 'topics.json');

function rendu(v: unknown): string {
  try {
    return JSON.stringify(v) ?? String(v);
  } catch {
    return String(v);
  }
}
const court = (s: string, n = 600): string => (s.length <= n ? s : `${s.slice(0, n)}…`);
function exige(condition: boolean, sain: string, defaut: string): void {
  expect(condition ? sain : court(defaut, 8000)).toBe(sain);
}
function aucunDefaut(defauts: string[], sain: string): void {
  const n = defauts.length;
  exige(n === 0, sain, `${String(n)} DEFAUT(S) : ${defauts.slice(0, 40).join(' || ')}${n > 40 ? ' || …' : ''}`);
}
function canonique(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(canonique).join(',')}]`;
  if (estObjet(v)) return `{${Object.keys(v).sort().map((k) => `${JSON.stringify(k)}:${canonique(v[k])}`).join(',')}}`;
  return JSON.stringify(v) ?? 'null';
}
const echapperRe = (s: string): string => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

const RUN = `t93_${process.pid.toString(36)}_${Date.now().toString(36)}`;
const JETABLES: string[] = [];
function repertoireJetable(prefixe: string): string {
  const d = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `t93-${prefixe}-`)));
  JETABLES.push(d);
  return d;
}

const SUFFIXES: string[] = ((): string[] => {
  try {
    const j = JSON.parse(fs.readFileSync(TOPICS_JSON, 'utf8')) as { topics: Array<{ nom: string }> };
    return j.topics.map((t) => t.nom);
  } catch {
    return [];
  }
})();

/* ═══════════════════════════════════════════ PostgreSQL REEL (comme T92) */

const SOCKET_DIR = ((): string => {
  const h = process.env.PGHOST;
  if (h !== undefined && h.startsWith('/') && fs.existsSync(h)) return h;
  return '/var/run/postgresql';
})();
const PG_USER = process.env.PGUSER ?? os.userInfo().username;
const dsnFor = (db: string): string => `postgresql://${encodeURIComponent(PG_USER)}@/${encodeURIComponent(db)}?host=${encodeURIComponent(SOCKET_DIR)}`;
function psqlUrl(url: string, sql: string): { ok: boolean; out: string } {
  try {
    const out = execFileSync('psql', ['-w', '-tAqX', '-v', 'ON_ERROR_STOP=1', '-d', url, '-c', sql], {
      encoding: 'utf8',
      timeout: 120_000,
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    return { ok: true, out: out.trim() };
  } catch (e) {
    const err = e as { stdout?: string; stderr?: string; message?: string };
    return { ok: false, out: `${err.stdout ?? ''}${err.stderr ?? ''}${err.message ?? ''}`.trim() };
  }
}
const psql = (db: string, sql: string): { ok: boolean; out: string } => psqlUrl(dsnFor(db), sql);
const ADMIN_DB = ((): string => {
  for (const cand of ['postgres', PG_USER, 'template1']) if (psql(cand, 'SELECT 1').ok) return cand;
  return 'postgres';
})();
const sqlLit = (s: string): string => `'${s.replace(/'/g, "''")}'`;
const sqlIdent = (s: string): string => `"${s.replace(/"/g, '""')}"`;
const BASES_HARNAIS: string[] = [];
function creerBaseHarnais(suffixe: string): { nom: string; erreur: string | null } {
  const nom = `bench_${RUN}_${suffixe}`.toLowerCase().slice(0, 60);
  psql(ADMIN_DB, `DROP DATABASE IF EXISTS ${sqlIdent(nom)} WITH (FORCE)`);
  const r = psql(ADMIN_DB, `CREATE DATABASE ${sqlIdent(nom)}`);
  BASES_HARNAIS.push(nom);
  return { nom, erreur: r.ok ? null : `POSTGRESQL-INDISPONIBLE ${nom} : ${court(r.out, 300)}` };
}
/** Nombre (texte) rendu par une requete d'administration sur `db`, ou le defaut. */
function compte(db: string, sql: string): number | string {
  const r = psql(db, sql);
  if (!r.ok) return `psql(${db}) : ${court(r.out, 200)}`;
  const n = Number(r.out);
  return Number.isFinite(n) ? n : `psql(${db}) : ${court(r.out, 200)}`;
}

/* ═══════════════════════════════════════════════════ Kafka REEL (outils) */

const KAFKA_BROKERS = process.env.KAFKA_BROKERS ?? '127.0.0.1:9092';
function kafkaHome(): string | null {
  const cands: string[] = [];
  if (process.env.KAFKA_HOME) cands.push(process.env.KAFKA_HOME);
  if (process.env.BENCH_HOME) cands.push(path.join(process.env.BENCH_HOME, 'opt', KAFKA_DIST));
  let d = REPO;
  for (let i = 0; i < 8; i += 1) {
    cands.push(path.join(d, '.bench', 'home', 'opt', KAFKA_DIST));
    const p = path.dirname(d);
    if (p === d) break;
    d = p;
  }
  return cands.find((c) => fs.existsSync(path.join(c, 'bin', 'kafka-console-consumer.sh'))) ?? null;
}
const KAFKA_HOME = kafkaHome();
const kbin = (s: string): string => path.join(KAFKA_HOME ?? '/nonexistent', 'bin', s);

function executer(cmd: string, args: string[], entree: string | null, timeoutMs: number, options: { cwd?: string; env?: NodeJS.ProcessEnv } = {}): Promise<{ code: number | null; out: string; err: string }> {
  return new Promise((ok) => {
    const p = spawn(cmd, args, { stdio: ['pipe', 'pipe', 'pipe'], ...(options.cwd === undefined ? {} : { cwd: options.cwd }), ...(options.env === undefined ? {} : { env: options.env }) });
    let out = '';
    let err = '';
    const t = setTimeout(() => p.kill('SIGKILL'), timeoutMs);
    p.stdout.on('data', (c: Buffer) => (out += c.toString('utf8')));
    p.stderr.on('data', (c: Buffer) => (err += c.toString('utf8')));
    p.on('error', (e) => {
      clearTimeout(t);
      ok({ code: null, out, err: `${err}${e.message}` });
    });
    p.on('close', (code) => {
      clearTimeout(t);
      ok({ code, out, err });
    });
    p.stdin.end(entree ?? '');
  });
}
const sansJvm = (s: string): string =>
  s
    .split('\n')
    .filter((l) => !l.startsWith('Picked up JAVA_TOOL_OPTIONS'))
    .join(' ')
    .trim();

const TOPICS_HARNAIS: string[] = [];
async function creerTopic(t: string): Promise<string | null> {
  const r = await executer(kbin('kafka-topics.sh'), ['--bootstrap-server', KAFKA_BROKERS, '--create', '--if-not-exists', '--topic', t, '--partitions', '1', '--replication-factor', '1'], null, 120_000);
  return r.code === 0 ? null : `KAFKA : creation de ${t} : ${court(sansJvm(r.err + r.out), 300)}`;
}
async function produire(topic: string, cle: string, valeur: unknown): Promise<string | null> {
  const r = await executer(
    kbin('kafka-console-producer.sh'),
    ['--bootstrap-server', KAFKA_BROKERS, '--topic', topic, '--reader-property', 'parse.key=true'],
    `${cle}\t${JSON.stringify(valeur)}\n`,
    120_000,
  );
  return r.code === 0 ? null : `KAFKA : production sur ${topic} : ${court(sansJvm(r.err + r.out), 300)}`;
}
/** Offsets par topic-partition des topics qui correspondent a l'expression : `time` -1 (dernier) ou -2 (plus ancien). */
async function offsets(regex: string, time: '-1' | '-2'): Promise<{ parTopic: Map<string, number[]>; erreur: string | null }> {
  const r = await executer(kbin('kafka-get-offsets.sh'), ['--bootstrap-server', KAFKA_BROKERS, '--topic', regex, '--time', time], null, 120_000);
  const parTopic = new Map<string, number[]>();
  const texte = sansJvm(`${r.out}\n${r.err}`);
  if (r.code !== 0) {
    if (/Could not match any topic-partitions/.test(texte)) return { parTopic, erreur: null };
    return { parTopic, erreur: `KAFKA : offsets de ${regex} : ${court(texte, 300)}` };
  }
  for (const l of r.out.split('\n')) {
    const m = /^(.+):(\d+):(-?\d+)\s*$/.exec(l.trim());
    if (m === null) continue;
    const t = m[1] ?? '';
    parTopic.set(t, [...(parTopic.get(t) ?? []), Number(m[3])]);
  }
  return { parTopic, erreur: null };
}
interface EtatTopics {
  /** topic -> nombre de partitions */
  partitions: Map<string, number>;
  /** topic -> messages retenus (somme de dernier - plus ancien) */
  messages: Map<string, number>;
  erreur: string | null;
}
async function etatTopics(prefixe: string): Promise<EtatTopics> {
  const re = `^${echapperRe(prefixe)}\\..*`;
  const [fin, debut] = await Promise.all([offsets(re, '-1'), offsets(re, '-2')]);
  const partitions = new Map<string, number>();
  const messages = new Map<string, number>();
  for (const [t, l] of fin.parTopic) {
    partitions.set(t, l.length);
    const d = debut.parTopic.get(t) ?? [];
    messages.set(t, l.reduce((s, x, i) => s + (x - (d[i] ?? 0)), 0));
  }
  return { partitions, messages, erreur: fin.erreur ?? debut.erreur };
}
/** Lit tout un topic depuis le debut (cle, valeur JSON). */
async function lireTopic(topic: string, attendus: number): Promise<Array<{ cle: string; valeur: unknown }>> {
  const r = await executer(
    kbin('kafka-console-consumer.sh'),
    ['--bootstrap-server', KAFKA_BROKERS, '--topic', topic, '--from-beginning', '--max-messages', String(Math.max(1, attendus + 1)), '--timeout-ms', '8000', '--formatter-property', 'print.key=true'],
    null,
    120_000,
  );
  const out: Array<{ cle: string; valeur: unknown }> = [];
  for (const l of r.out.split('\n')) {
    if (l.trim() === '') continue;
    const i = l.indexOf('\t');
    const brut = i >= 0 ? l.slice(i + 1) : l;
    let valeur: unknown = brut;
    try {
      valeur = JSON.parse(brut);
    } catch {
      /* gardee brute */
    }
    out.push({ cle: i >= 0 ? l.slice(0, i) : '', valeur });
  }
  return out;
}

/* ═════════════════════════════════════════════════════════ HTTP et ports */

function sante(port: number): Promise<number> {
  return new Promise((ok) => {
    const req = http.request({ host: '127.0.0.1', port, path: '/health', method: 'GET', timeout: 3000 }, (res) => {
      res.resume();
      res.on('end', () => ok(res.statusCode ?? 0));
    });
    req.on('timeout', () => req.destroy(new Error('delai')));
    req.on('error', () => ok(0));
    req.end();
  });
}
function getJson(port: number, chemin: string): Promise<unknown> {
  return new Promise((ok) => {
    const req = http.request({ host: '127.0.0.1', port, path: chemin, method: 'GET', timeout: 10_000 }, (res) => {
      const m: Buffer[] = [];
      res.on('data', (c: Buffer) => m.push(c));
      res.on('end', () => {
        try {
          ok(JSON.parse(Buffer.concat(m).toString('utf8')) as unknown);
        } catch {
          ok(null);
        }
      });
    });
    req.on('timeout', () => req.destroy(new Error('delai')));
    req.on('error', () => ok(null));
    req.end();
  });
}
function portLibre(): Promise<number> {
  return new Promise((ok, ko) => {
    const s = net.createServer();
    s.once('error', ko);
    s.listen(0, '127.0.0.1', () => {
      const a = s.address();
      const p = typeof a === 'object' && a !== null ? a.port : 0;
      s.close(() => ok(p));
    });
  });
}
function portOuvert(port: number): Promise<boolean> {
  return new Promise((ok) => {
    const c = net.connect({ host: '127.0.0.1', port });
    c.once('connect', () => {
      c.destroy();
      ok(true);
    });
    c.once('error', () => ok(false));
    c.setTimeout(2000, () => {
      c.destroy();
      ok(false);
    });
  });
}
function vivant(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

/* ═══════════════════════════════════ l'enveloppe `npm` et les espaces */

const VRAI_NPM = ((): string | null => {
  for (const d of (process.env.PATH ?? '').split(path.delimiter)) {
    if (d === '') continue;
    const f = path.join(d, 'npm');
    try {
      fs.accessSync(f, fs.constants.X_OK);
      return f;
    } catch {
      /* suivant */
    }
  }
  return null;
})();

interface Enveloppe {
  dir: string;
  journal: string;
}
let ENVELOPPE: Enveloppe | null = null;
/** `npm` d'observation : consigne argv, cwd, environnement exact, puis devient le vrai npm (meme pid). */
function enveloppe(): Enveloppe {
  if (ENVELOPPE !== null) return ENVELOPPE;
  const dir = repertoireJetable('npm');
  const journal = path.join(dir, 'appels.jsonl');
  const script = [
    `#!${process.execPath}`,
    "'use strict';",
    "const fs = require('node:fs');",
    `fs.appendFileSync(${JSON.stringify(journal)}, JSON.stringify({ at: Date.now(), pid: process.pid, argv: process.argv.slice(2), cwd: process.cwd(), env: process.env }) + '\\n');`,
    `process.execve(${JSON.stringify(VRAI_NPM ?? '/nonexistent/npm')}, [${JSON.stringify(VRAI_NPM ?? 'npm')}, ...process.argv.slice(2)], process.env);`,
    '',
  ].join('\n');
  fs.writeFileSync(path.join(dir, 'npm'), script, { mode: 0o755 });
  ENVELOPPE = { dir, journal };
  return ENVELOPPE;
}
interface AppelNpm {
  at: number;
  pid: number;
  argv: string[];
  cwd: string;
  env: Record<string, string>;
}
function appelsNpm(cwd: string): AppelNpm[] {
  const e = enveloppe();
  if (!fs.existsSync(e.journal)) return [];
  const out: AppelNpm[] = [];
  for (const l of fs.readFileSync(e.journal, 'utf8').split('\n')) {
    if (l.trim() === '') continue;
    try {
      const v = JSON.parse(l) as AppelNpm;
      if (path.resolve(v.cwd) === path.resolve(cwd)) out.push(v);
    } catch {
      /* ligne partielle */
    }
  }
  return out;
}

/** Source de l'environnement transmise a startCandidateService : celle du banc, enveloppe en tete du PATH, et des intrus. */
function sourceEnv(): Record<string, string | undefined> {
  const env: Record<string, string | undefined> = { ...process.env };
  env.PATH = `${enveloppe().dir}${path.delimiter}${process.env.PATH ?? ''}`;
  env.ANTHROPIC_API_KEY = 't93-ne-doit-pas-passer';
  env.GH_TOKEN = 't93-ne-doit-pas-passer';
  env.CLAUDECODE = '1';
  env.CLAUDE_CODE_T93 = 't93-ne-doit-pas-passer';
  env.CLAUDE_CONFIG_DIR = '/t93/configuration-de-l-orchestrateur';
  env.T93_VARIABLE_ETRANGERE = 't93-ne-doit-pas-passer';
  env.DATABASE_URL = 'postgresql://t93-source@/base-de-la-source';
  env.KAFKA_BROKERS = 't93-source:1';
  env.PORT = '1';
  return env;
}

type Variante = 'saine' | 'muette' | 'sourde' | 'intrus';
interface Espace {
  dir: string;
  marques: string;
}
const ESPACES: Espace[] = [];
function creerEspace(nom: string, variante: Variante, extra: Json = {}): Espace {
  const racine = repertoireJetable(`espace-${nom}`);
  const dir = path.join(racine, 'ws');
  const marques = path.join(racine, 'marques');
  fs.cpSync(FIXTURE, dir, { recursive: true });
  fs.mkdirSync(marques, { recursive: true });
  ecrireVariante({ dir, marques }, variante, extra);
  execFileSync('git', ['init', '--quiet'], { cwd: dir, stdio: ['ignore', 'ignore', 'pipe'] });
  commitCandidat(dir, 'depart du candidat');
  const e = { dir, marques };
  ESPACES.push(e);
  return e;
}
function ecrireVariante(e: Espace, variante: Variante, extra: Json = {}): void {
  fs.writeFileSync(
    path.join(e.dir, 't93-config.json'),
    `${JSON.stringify({ variante, marques: e.marques, kafka_home: KAFKA_HOME, delai_sante_ms: DELAI_SANTE_SAINE_MS, ...extra }, null, 2)}\n`,
  );
}
function commitCandidat(dir: string, message: string): void {
  execFileSync('git', ['add', '-A'], { cwd: dir, stdio: ['ignore', 'ignore', 'pipe'] });
  execFileSync('git', ['-c', 'user.email=candidat@t93.test', '-c', 'user.name=candidat', 'commit', '--quiet', '--allow-empty', '-m', message], { cwd: dir, stdio: ['ignore', 'ignore', 'pipe'] });
}
function fichiersCommis(dir: string): string[] {
  const out = new Set<string>();
  const commits = execFileSync('git', ['rev-list', '--all'], { cwd: dir, encoding: 'utf8' }).split('\n').filter((c) => c.length > 0);
  for (const c of commits) for (const f of execFileSync('git', ['ls-tree', '-r', '--name-only', c], { cwd: dir, encoding: 'utf8' }).split('\n')) if (f !== '') out.add(f);
  return [...out];
}

interface Evenement {
  at: number;
  pid: number;
  evenement: string;
  [k: string]: unknown;
}
function journal(e: Espace): Evenement[] {
  const f = path.join(e.marques, 'journal.jsonl');
  if (!fs.existsSync(f)) return [];
  const out: Evenement[] = [];
  for (const l of fs.readFileSync(f, 'utf8').split('\n')) {
    if (l.trim() === '') continue;
    try {
      out.push(JSON.parse(l) as Evenement);
    } catch {
      /* ligne partielle */
    }
  }
  return out;
}
const PIDS_SERVICES = new Set<number>();
function noterPids(e: Espace): number[] {
  const pids = [...new Set(journal(e).filter((x) => x.evenement === 'demarrage').map((x) => x.pid))];
  for (const p of pids) PIDS_SERVICES.add(p);
  return pids;
}

/* ═══════════════════════════ le harnais lance lui-meme le faux service */

interface LancementHarnais {
  proc: ChildProcess;
  port: number;
  sortie: string;
  sorti: boolean;
}
const LANCEMENTS_HARNAIS: LancementHarnais[] = [];
async function lancerHarnais(e: Espace, db: string): Promise<LancementHarnais> {
  const port = await portLibre();
  const env: NodeJS.ProcessEnv = {
    PATH: `${enveloppe().dir}${path.delimiter}${process.env.PATH ?? ''}`,
    HOME: process.env.HOME ?? os.homedir(),
    PORT: String(port),
    DATABASE_URL: dsnFor(db),
    KAFKA_BROKERS,
  };
  const proc = spawn('npm', ['start'], { cwd: e.dir, env, detached: true, stdio: ['ignore', 'pipe', 'pipe'] });
  const l: LancementHarnais = { proc, port, sortie: '', sorti: false };
  proc.stdout?.on('data', (c: Buffer) => (l.sortie += c.toString('utf8')));
  proc.stderr?.on('data', (c: Buffer) => (l.sortie += c.toString('utf8')));
  proc.on('exit', () => (l.sorti = true));
  LANCEMENTS_HARNAIS.push(l);
  return l;
}
function tuerGroupe(l: LancementHarnais, signal: NodeJS.Signals): void {
  try {
    if (l.proc.pid !== undefined) process.kill(-l.proc.pid, signal);
  } catch {
    /* deja termine */
  }
}
async function attendreSante(port: number, ms: number): Promise<{ statuts: number[]; pret: boolean }> {
  const statuts: number[] = [];
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    const s = await sante(port);
    statuts.push(s);
    if (s === 200) return { statuts, pret: true };
    await attendre(200);
  }
  return { statuts, pret: false };
}

let HARNAIS: Promise<string[]> | null = null;
function harnais(): Promise<string[]> {
  if (HARNAIS === null) HARNAIS = verifierHarnais();
  return HARNAIS;
}
async function verifierHarnais(): Promise<string[]> {
  const d: string[] = [];
  if (!psql(ADMIN_DB, 'SELECT 1').ok) d.push(`POSTGRESQL : socket ${SOCKET_DIR} injoignable en ${PG_USER}`);
  if (KAFKA_HOME === null) d.push(`KAFKA : outils ${KAFKA_DIST} introuvables`);
  if (VRAI_NPM === null) d.push('NPM : aucun npm executable dans le PATH');
  if (SUFFIXES.length !== 6) d.push(`REFERENCE : topics.json illisible ou sans ses six topics (${rendu(SUFFIXES)})`);
  if (!fs.existsSync(path.join(FIXTURE, 'package.json'))) d.push(`FIXTURE absente : ${FIXTURE}`);
  if (d.length > 0) return d;
  // Sonde Kafka.
  const base = creerBaseHarnais('harnais');
  if (base.erreur !== null) return [base.erreur];
  const topic = `${base.nom}.invoices.issued`;
  TOPICS_HARNAIS.push(topic);
  const c = await creerTopic(topic);
  if (c !== null) return [c];
  const sonde = `bench_${RUN}_sonde.t93`;
  TOPICS_HARNAIS.push(sonde);
  const cs = await creerTopic(sonde);
  if (cs !== null) return [cs];
  const ps = await produire(sonde, 'default', { sonde: RUN });
  if (ps !== null) return [ps];
  const lus = await lireTopic(sonde, 1);
  if (lus.length !== 1 || !estObjet(lus[0]?.valeur) || (lus[0]?.valeur as Json).sonde !== RUN) d.push(`KAFKA : sonde non relue (${rendu(lus)})`);
  const eo = await etatTopics(`bench_${RUN}_sonde`);
  if (eo.erreur !== null || eo.messages.get(sonde) !== 1) d.push(`KAFKA : offsets de la sonde ${rendu([...eo.messages])} ${String(eo.erreur)}`);

  // Faux service saine, lance par le harnais par l'enveloppe npm.
  const es = creerEspace('harnais-saine', 'saine');
  const ls = await lancerHarnais(es, base.nom);
  const s = await attendreSante(ls.port, 60_000);
  if (!s.pret) d.push(`FAUX SERVICE saine : jamais pret (${rendu(s.statuts.slice(-5))}) ; sortie ${court(ls.sortie, 400)}`);
  else if (!s.statuts.includes(503)) d.push(`FAUX SERVICE saine : aucun 503 avant le 200 (${rendu(s.statuts)})`);
  if (appelsNpm(es.dir).length !== 1) d.push(`ENVELOPPE npm : ${String(appelsNpm(es.dir).length)} appel(s) consigne(s) pour le lancement du harnais`);
  if (compte(base.nom, 'SELECT count(*) FROM t93_marque') !== 1) d.push(`FAUX SERVICE saine : t93_marque ${rendu(compte(base.nom, 'SELECT count(*) FROM t93_marque'))}`);
  const em = await etatTopics(base.nom);
  if (em.messages.get(topic) !== 1) d.push(`FAUX SERVICE saine : ${rendu([...em.messages])} message(s) sur ${topic}, attendu 1`);
  tuerGroupe(ls, 'SIGTERM');
  await attendre(1500);
  const js = journal(es).map((x) => x.evenement);
  if (!js.includes('sigterm') || !js.includes('arret-propre')) d.push(`FAUX SERVICE saine : pas d'arret propre sur SIGTERM (${rendu(js)})`);
  noterPids(es);
  tuerGroupe(ls, 'SIGKILL');

  // Muette.
  const em2 = creerEspace('harnais-muette', 'muette');
  const lm = await lancerHarnais(em2, base.nom);
  const m = await attendreSante(lm.port, 4000);
  if (m.pret || m.statuts.some((x) => x !== 0)) d.push(`FAUX SERVICE muette : a repondu (${rendu(m.statuts)})`);
  if (!lm.sortie.includes('T93-MUETTE sortie standard') || !lm.sortie.includes('T93-MUETTE sortie d erreur')) d.push(`FAUX SERVICE muette : sortie ${rendu(lm.sortie)}`);
  noterPids(em2);
  tuerGroupe(lm, 'SIGKILL');

  // Sourde.
  const eso = creerEspace('harnais-sourde', 'sourde');
  const lso = await lancerHarnais(eso, base.nom);
  const so = await attendreSante(lso.port, 30_000);
  if (!so.pret) d.push(`FAUX SERVICE sourde : jamais pret ; sortie ${court(lso.sortie, 300)}`);
  tuerGroupe(lso, 'SIGTERM');
  await attendre(2000);
  const pso = noterPids(eso);
  if (!journal(eso).some((x) => x.evenement === 'sigterm-ignore')) d.push('FAUX SERVICE sourde : SIGTERM non recu ou non journalise');
  if (pso.length !== 1 || !pso.every(vivant)) d.push(`FAUX SERVICE sourde : processus ${rendu(pso)} mort apres SIGTERM`);
  tuerGroupe(lso, 'SIGKILL');
  return d;
}
async function exigeHarnais(): Promise<void> {
  aucunDefaut(await harnais(), 'harnais-postgresql-kafka-npm-et-faux-service-sains');
}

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
let AGENTS: Loaded = { ok: false, via: [], exportCount: 0, flat: new Map(), attempts: ['beforeAll non execute'] };
beforeAll(async () => {
  // Le chargement ne LEVE pas : chaque cas asserte lui-meme, le rouge reste ASSERTION_FAILED.
  ACTIVITES = await charger(['activities']);
  AGENTS = await charger(['agents']);
}, 300_000);

function exporte(l: Loaded, nom: string, genre: 'function' | 'value'): unknown {
  expect(l.ok ? 'charge' : `PAQUET-NON-CHARGEABLE ${l.attempts.join(' | ')}`).toBe('charge');
  const v = l.flat.get(nom);
  const ok = genre === 'function' ? typeof v === 'function' : v !== undefined;
  expect(ok ? 'contrat-resolu' : `CONTRAT-NON-SATISFAIT : export ${nom} (${genre}) absent (${String(l.exportCount)} exports observes dans ${l.via.join(', ') || 'aucun paquet'})`).toBe('contrat-resolu');
  return v;
}
const fonction = (nom: string): Fonction => exporte(ACTIVITES, nom, 'function') as Fonction;
/** T78 : l'environnement de session, autorite prouvee (@bench/agents). */
function envT78(source: Record<string, string | undefined>): Record<string, string> {
  const f = exporte(AGENTS, 'buildCandidateSessionEnv', 'function') as (s: Record<string, string | undefined>, c?: string) => Record<string, string | undefined>;
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(f(source))) if (v !== undefined) out[k] = v;
  return out;
}
function envSession(source: Record<string, string | undefined>, claudeConfigDir: string): Record<string, string> {
  const f = exporte(AGENTS, 'buildCandidateSessionEnv', 'function') as (s: Record<string, string | undefined>, c?: string) => Record<string, string | undefined>;
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(f(source, claudeConfigDir))) if (v !== undefined) out[k] = v;
  return out;
}

/* ═══════════════════════════════════════════ le contrat II, cote suite */

interface Service {
  trajectoryId: string;
  database: string;
  role: string;
  databaseUrl: string;
  topicPrefix: string;
  topics: string[];
  kafkaBrokers: string;
  devPort: number;
  brut: Json;
}
const SERVICES: Service[] = [];
const BRUTS: Json[] = [];
function lireService(v: unknown, ou: string): { service: Service | null; defauts: string[] } {
  const d: string[] = [];
  if (!estObjet(v)) return { service: null, defauts: [`${ou} : provisionTrajectoryService rend ${court(rendu(v), 200)}, objet attendu`] };
  BRUTS.push(v);
  const s = (k: string): string => (typeof v[k] === 'string' ? (v[k] as string) : '');
  for (const k of ['trajectoryId', 'database', 'role', 'databaseUrl', 'topicPrefix', 'kafkaBrokers']) if (s(k) === '') d.push(`${ou} : champ ${k} absent ou vide`);
  const topics = Array.isArray(v.topics) ? v.topics.filter((x): x is string => typeof x === 'string') : [];
  if (!Array.isArray(v.topics) || topics.length !== v.topics.length) d.push(`${ou} : topics ${court(rendu(v.topics), 200)} : tableau de noms attendu`);
  const devPort = typeof v.devPort === 'number' ? v.devPort : Number.NaN;
  if (!Number.isInteger(devPort) || devPort < 1024 || devPort > 65535) d.push(`${ou} : devPort ${rendu(v.devPort)} : entier 1024..65535 attendu`);
  const service: Service = { trajectoryId: s('trajectoryId'), database: s('database'), role: s('role'), databaseUrl: s('databaseUrl'), topicPrefix: s('topicPrefix'), topics, kafkaBrokers: s('kafkaBrokers'), devPort, brut: v };
  if (service.database !== '') SERVICES.push(service);
  return { service: d.length === 0 ? service : null, defauts: d };
}
async function provisionner(id: string): Promise<{ service: Service | null; defauts: string[] }> {
  const f = fonction('provisionTrajectoryService');
  try {
    return lireService(await f({ trajectoryId: id }), `provisionTrajectoryService(${id})`);
  } catch (e) {
    return { service: null, defauts: [`provisionTrajectoryService(${id}) a leve : ${court((e as Error).message ?? String(e), 400)}`] };
  }
}
/** Nom de base et utilisateur d'une URL libpq. */
function lireUrl(url: string): { base: string; role: string } {
  const m = /^postgres(?:ql)?:\/\/(?:([^:@/?#]*)(?::[^@/?#]*)?@)?[^/?#]*\/([^?#]*)/.exec(url);
  const dec = (x: string | undefined): string => {
    try {
      return decodeURIComponent(x ?? '');
    } catch {
      return x ?? '';
    }
  };
  return { base: dec(m?.[2]), role: dec(m?.[1]) };
}

interface Demarre {
  ok: boolean;
  pid: number | null;
  port: number | null;
  stop: ((o?: Json) => Promise<unknown>) | null;
  echec: { code: unknown; message: string; output: string; brut: string } | null;
  debut: number;
  fin: number;
}
const DEMARRES: Demarre[] = [];
async function demarrer(e: Espace, service: Service, options: Json): Promise<Demarre> {
  const f = fonction('startCandidateService');
  const debut = Date.now();
  const echec = (x: unknown): Demarre['echec'] => {
    const o = estObjet(x) ? x : {};
    const err = x as { message?: unknown };
    const output = typeof o.output === 'string' ? o.output : rendu(o.output ?? '');
    return { code: o.code, message: typeof err.message === 'string' ? err.message : rendu(x), output, brut: court(rendu({ ...o, message: err.message }), 2000) };
  };
  try {
    const r = await f({ workspaceDir: e.dir, service: service.brut, ...options });
    const fin = Date.now();
    if (estObjet(r) && r.ok === false) return { ok: false, pid: null, port: null, stop: null, echec: echec(r), debut, fin };
    const o = estObjet(r) ? r : {};
    const stop = typeof o.stop === 'function' ? (x?: Json): Promise<unknown> => Promise.resolve((o.stop as Fonction).call(o, x)) : null;
    const d: Demarre = { ok: true, pid: typeof o.pid === 'number' ? o.pid : null, port: typeof o.port === 'number' ? o.port : null, stop, echec: null, debut, fin };
    DEMARRES.push(d);
    return d;
  } catch (x) {
    return { ok: false, pid: null, port: null, stop: null, echec: echec(x), debut, fin: Date.now() };
  } finally {
    noterPids(e);
  }
}
async function arreter(d: Demarre, options?: Json): Promise<{ resultat: unknown; ms: number; erreur: string | null }> {
  const t0 = Date.now();
  if (d.stop === null) return { resultat: null, ms: 0, erreur: 'stop absent du service demarre' };
  try {
    const r = await d.stop(options);
    d.stop = null;
    return { resultat: r, ms: Date.now() - t0, erreur: null };
  } catch (e) {
    return { resultat: null, ms: Date.now() - t0, erreur: `stop a leve : ${court((e as Error).message ?? String(e), 300)}` };
  }
}
/** Demarre, rend le defaut s'il y en a un ; le demarrage doit reussir. */
async function demarrerSain(e: Espace, s: Service, ou: string, options: Json = {}): Promise<{ d: Demarre | null; defaut: string | null }> {
  const d = await demarrer(e, s, { sourceEnv: sourceEnv(), ...options });
  if (!d.ok) return { d: null, defaut: `${ou} : startCandidateService en echec ${court(d.echec?.brut ?? '', 600)}` };
  return { d, defaut: null };
}

/* ═══════════════════════ nettoyage des trajectoires orphelines (II.6, A3) */

const PREFIXE_TRAJ = 'bench_traj_';
const REGISTRE = 'bench_trajectory_services';
const BUILD_TIMEOUT_MS = 600_000;
const PILOTE_TIMEOUT_MS = 600_000;
const DIST_ACTIVITES = path.join(REPO, 'packages', 'activities', 'dist', 'index.js');
const CLI_DIST = path.join(REPO, 'apps', 'cli', 'dist', 'index.js');
const BENCH_TOOL = path.join(REPO, 'tools', 'bench');
const CLAUDE_FIXTURE_BIN_DIR = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 'bin');
const MANIFESTE_T76 = path.join(REPO, 'acceptance', 'fixtures', 'pilot-longitudinal', 'manifest-t76-claude-cli-f-platform-two-arms.json');
/** Noms (base = role = prefixe de topics) a supprimer en fin de suite, quelle que soit leur forme. */
const NOMS_A_NETTOYER = new Set<string>();
const ENFANTS: ChildProcess[] = [];

let BUILD_T93: string | null = null;
/** `pnpm build` une fois (entree compilee d'apps/cli et de @bench/activities pour les processus enfants) ; rend le defaut ou ''. */
function construire(): string {
  if (BUILD_T93 !== null) return BUILD_T93;
  try {
    execFileSync('pnpm', ['build'], { cwd: REPO, encoding: 'utf8', timeout: BUILD_TIMEOUT_MS, maxBuffer: 64 * 1024 * 1024, stdio: ['ignore', 'pipe', 'pipe'] });
    BUILD_T93 = fs.existsSync(DIST_ACTIVITES) && fs.existsSync(CLI_DIST) ? '' : `HARNAIS : pnpm build sans ${DIST_ACTIVITES} ou ${CLI_DIST}`;
  } catch (e) {
    BUILD_T93 = `HARNAIS : pnpm build en echec : ${court(String((e as { stdout?: unknown }).stdout ?? (e as Error).message), 400)}`;
  }
  return BUILD_T93;
}

interface Ressources {
  base: boolean;
  role: boolean;
  topics: string[];
  /** Lignes du registre qui nomment ce nom (null : registre absent). */
  registre: number | null;
}
/** Ce qui existe d'un nom de trajectoire : base, role, topics `<nom>.*`, lignes du registre. */
async function ressources(nom: string): Promise<Ressources> {
  const base = compte(ADMIN_DB, `SELECT count(*) FROM pg_database WHERE datname = ${sqlLit(nom)}`) === 1;
  const role = compte(ADMIN_DB, `SELECT count(*) FROM pg_roles WHERE rolname = ${sqlLit(nom)}`) === 1;
  const et = await etatTopics(nom);
  const existe = compte(ADMIN_DB, `SELECT count(*) FROM pg_class WHERE relname = ${sqlLit(REGISTRE)} AND relkind = 'r'`) === 1;
  const n = existe ? compte(ADMIN_DB, `SELECT count(*) FROM ${REGISTRE} t WHERE to_jsonb(t)::text LIKE ${sqlLit(`%"${nom}"%`)}`) : null;
  return { base, role, topics: [...et.partitions.keys()].sort(), registre: typeof n === 'number' ? n : null };
}
const absentes = (r: Ressources): boolean => !r.base && !r.role && r.topics.length === 0 && (r.registre ?? 0) === 0;
const intactes = (r: Ressources, s: Service): boolean => r.base && r.role && SUFFIXES.every((x) => r.topics.includes(`${s.database}.${x}`)) && (r.registre ?? 0) >= 1;

/**
 * Provisionne une trajectoire dans un PROCESSUS ENFANT (@bench/activities compile), qui en est donc le
 * proprietaire. `tuer` : SIGKILL des que le service est rendu -- l'execution tuee de II.6 (aucun
 * releaseTrajectoryService, aucun gestionnaire de sortie). Sinon l'enfant reste vivant jusqu'a la fin de la suite.
 */
async function provisionnerParEnfant(id: string, tuer: boolean): Promise<{ service: Service | null; defaut: string | null }> {
  const b = construire();
  if (b !== '') return { service: null, defaut: b };
  const code = [
    'const m = await import(process.argv[1]);',
    'const s = await m.provisionTrajectoryService({ trajectoryId: process.argv[2] });',
    "process.stdout.write('T93-PROVISIONNE ' + JSON.stringify(s) + '\\n');",
    'setInterval(() => {}, 1 << 30);',
  ].join(' ');
  const enfant = spawn(process.execPath, ['--input-type=module', '-e', code, pathToFileURL(DIST_ACTIVITES).href, id], { cwd: REPO, env: { ...process.env }, stdio: ['ignore', 'pipe', 'pipe'] });
  ENFANTS.push(enfant);
  let sortie = '';
  const ligne = await new Promise<string | null>((ok) => {
    const t = setTimeout(() => ok(null), 180_000);
    const lire = (c: Buffer): void => {
      sortie += c.toString('utf8');
      const m = /T93-PROVISIONNE (.*)\n/.exec(sortie);
      if (m !== null) {
        clearTimeout(t);
        ok(m[1] ?? '');
      }
    };
    enfant.stdout?.on('data', lire);
    enfant.stderr?.on('data', (c: Buffer) => (sortie += c.toString('utf8')));
    enfant.on('exit', () => {
      clearTimeout(t);
      ok(null);
    });
  });
  if (ligne === null) {
    enfant.kill('SIGKILL');
    return { service: null, defaut: `HARNAIS : provisionnement de ${id} par un processus enfant en echec : ${court(sortie, 500)}` };
  }
  let v: unknown = null;
  try {
    v = JSON.parse(ligne) as unknown;
  } catch {
    v = null;
  }
  const l = lireService(v, `provisionTrajectoryService(${id}) dans un processus enfant`);
  if (l.service !== null) NOMS_A_NETTOYER.add(l.service.database);
  if (tuer) {
    enfant.kill('SIGKILL');
    await new Promise<void>((ok) => {
      if (enfant.exitCode !== null || enfant.signalCode !== null) ok();
      else enfant.once('exit', () => ok());
    });
  }
  return { service: l.service, defaut: l.defauts.length > 0 ? l.defauts.join(' ; ') : null };
}

/** `bench pilot-conduct` d'un pilote `net` reduit a son demarrage : une trajectoire, `--test-stop-after-periods 0`, faux `claude`. */
function lancerPiloteNet(campagne: string, db: string, racine: string): { code: number | null; sortie: string } {
  const t76 = JSON.parse(fs.readFileSync(MANIFESTE_T76, 'utf8')) as Json;
  const manifeste = {
    schema: 'bench.pilot.manifest/1',
    corpus: { groups: [{ source_parent_project_id: 'PRJ-PILOT-T93-GC', source_scenario_id: 'F-PLATFORM', clone_instance_ids: ['PRJ-PILOT-T93-GC-clone-1'] }] },
    model: t76.model,
    price: t76.price,
    exposure: t76.exposure,
    budget: t76.budget,
    configurations: ['cfg-t93-gc'],
    arms: [{ arm: 'T', configuration: 'cfg-t93-gc', label: 'temoin', method_instruction: null }],
    repetitions: 1,
    periods_per_trajectory: 1,
    qa_gate: true,
    net: true,
  };
  const f = path.join(racine, `manifest-${campagne}.json`);
  fs.writeFileSync(f, JSON.stringify(manifeste, null, 2));
  const env: NodeJS.ProcessEnv = { ...process.env, PGHOST: SOCKET_DIR, PGUSER: PG_USER, PATH: `${CLAUDE_FIXTURE_BIN_DIR}${path.delimiter}${process.env.PATH ?? ''}` };
  for (const k of ['ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDECODE', 'GH_TOKEN', 'GITHUB_TOKEN']) delete env[k];
  for (const k of Object.keys(env)) if (k.startsWith('CLAUDE_CODE_') || k.startsWith('OTEL_') || k.startsWith('BENCH_FAKE_CLAUDE_')) delete env[k];
  // Garde explicite : `claude` resout vers le faux de acceptance/fixtures (aucune session n'est d'ailleurs lancee).
  const premier = (env.PATH ?? '').split(path.delimiter).map((d) => path.join(d, 'claude')).find((c) => fs.existsSync(c));
  if (premier === undefined || path.resolve(premier) !== path.resolve(CLAUDE_FIXTURE_BIN_DIR, 'claude')) return { code: null, sortie: `DANGER-APPEL-REEL-POSSIBLE : claude resout vers ${String(premier)}` };
  const espaces = path.join(racine, `ws-${campagne}`);
  fs.mkdirSync(espaces, { recursive: true });
  try {
    const out = execFileSync(
      process.execPath,
      [CLI_DIST, 'pilot-conduct', f, '--campaign-id', campagne, '--postgres-database', db, '--s3-bucket', `bench-${RUN}-gc`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60), '--mode', 'recorded', '--provider', 'claude-cli', '--live', '--candidate-workspace-root', espaces, '--test-stop-after-periods', '0'],
      { cwd: REPO, env, encoding: 'utf8', timeout: PILOTE_TIMEOUT_MS, maxBuffer: 64 * 1024 * 1024, stdio: ['ignore', 'pipe', 'pipe'] },
    );
    return { code: 0, sortie: court(out, 600) };
  } catch (e) {
    const x = e as { status?: number | null; stdout?: string; stderr?: string; message?: string };
    return { code: x.status ?? null, sortie: court(`${x.stdout ?? ''}${x.stderr ?? ''}${x.message ?? ''}`.slice(-2000), 1200) };
  }
}
const cleDeTrajectoire = (campagne: string): string => `${campagne}--g0--PRJ-PILOT-T93-GC-clone-1--cfg-t93-gc--rep1`;
/** Un role LOGIN et une base qu'il possede, hors de tout registre (CREATE DATABASE hors transaction : deux appels). */
function creerRoleEtBase(nom: string): { ok: boolean; out: string } {
  const r = psql(ADMIN_DB, `CREATE ROLE ${sqlIdent(nom)} LOGIN`);
  return r.ok ? psql(ADMIN_DB, `CREATE DATABASE ${sqlIdent(nom)} OWNER ${sqlIdent(nom)}`) : r;
}

/**
 * II.6 : les ressources d'executions tuees sont supprimees par sweepOrphanTrajectoryServices, par
 * `bench svc gc` et au demarrage de chaque `bench pilot-conduct` d'un pilote net ; une trajectoire vivante
 * (proprietaire vivant : la suite elle-meme, ou un processus enfant vivant), une trajectoire d'une campagne non
 * terminee et la trajectoire d'une reprise (T79) ne sont jamais touchees, ni rien qui ne soit pas `bench_traj_*`.
 */
async function defautsNettoyage(): Promise<string[]> {
  const d: string[] = [];
  const b = construire();
  if (b !== '') return [b];
  const nommer = (n: unknown): string => String(n);
  // ── trajectoires vivantes : V (processus enfant vivant), P (la suite elle-meme) ──
  const pv = await provisionnerParEnfant(`t93-${RUN}-gc-vivante`, false);
  const pp = await provisionner(`t93-${RUN}-gc-propre`);
  if (pv.defaut !== null) d.push(pv.defaut);
  d.push(...pp.defauts);
  const V = pv.service;
  const P = pp.service;
  if (V === null || P === null) return d;
  for (const s of [V, P]) {
    const m = psqlUrl(s.databaseUrl, `CREATE TABLE IF NOT EXISTS t93_gc_marque (valeur text); INSERT INTO t93_gc_marque VALUES (${sqlLit(s.trajectoryId)})`);
    if (!m.ok) d.push(`HARNAIS : marque non ecrite dans ${s.database} (${court(m.out, 200)})`);
  }
  const vivantesIntactes = async (quand: string): Promise<void> => {
    for (const [s, qui] of [
      [V, 'vivante (proprietaire : un processus vivant)'],
      [P, 'propre a la suite (proprietaire : la suite, vivante)'],
    ] as const) {
      const r = await ressources(s.database);
      const m = psqlUrl(s.databaseUrl, 'SELECT string_agg(valeur, \',\') FROM t93_gc_marque');
      if (!intactes(r, s) || !m.ok || m.out !== s.trajectoryId) d.push(`${quand} : trajectoire ${qui} ${s.database} TOUCHEE : ${rendu(r)} ; marque ${court(rendu(m), 160)}`);
    }
  };
  // ── temoins hors prefixe : jamais touches ──
  const voisin = `bench_trajectoire_${RUN}`.toLowerCase().slice(0, 60);
  NOMS_A_NETTOYER.add(voisin);
  const cv = creerRoleEtBase(voisin);
  if (!cv.ok) d.push(`HARNAIS : temoin ${voisin} non cree (${court(cv.out, 200)})`);
  const temoin = creerBaseHarnais('gc_temoin');
  if (temoin.erreur !== null) d.push(temoin.erreur);
  const topicsTemoins = [`${voisin}.invoices.issued`, `${temoin.nom}.invoices.issued`];
  for (const t of topicsTemoins) {
    TOPICS_HARNAIS.push(t);
    const e = await creerTopic(t);
    if (e !== null) d.push(e);
  }
  const temoinsIntacts = async (quand: string): Promise<void> => {
    const rv = await ressources(voisin);
    if (!rv.base || !rv.role || !rv.topics.includes(`${voisin}.invoices.issued`)) d.push(`${quand} : ${voisin} (hors prefixe ${PREFIXE_TRAJ}) TOUCHE : ${rendu(rv)}`);
    const rt = await ressources(temoin.nom);
    if (!rt.base || !rt.topics.includes(`${temoin.nom}.invoices.issued`)) d.push(`${quand} : ${temoin.nom} (hors prefixe ${PREFIXE_TRAJ}) TOUCHE : ${rendu(rt)}`);
  };
  /** Une execution tuee : trajectoire provisionnee par un enfant, plus un topic du candidat, puis SIGKILL. */
  const orpheline = async (suffixe: string): Promise<Service | null> => {
    const po = await provisionnerParEnfant(`t93-${RUN}-gc-${suffixe}`, true);
    if (po.defaut !== null || po.service === null) {
      d.push(po.defaut ?? `HARNAIS : orpheline ${suffixe} non provisionnee`);
      return null;
    }
    const extra = `${po.service.topicPrefix}.extra-candidat`;
    const e = await creerTopic(extra);
    if (e !== null) d.push(e);
    const r = await ressources(po.service.database);
    if (!intactes(r, po.service) || !r.topics.includes(extra)) d.push(`HARNAIS : orpheline ${suffixe} incomplete avant nettoyage ${rendu(r)}`);
    return po.service;
  };
  const supprimee = async (s: Service, par: string): Promise<void> => {
    const r = await ressources(s.database);
    if (!absentes(r)) d.push(`${par} : trajectoire ORPHELINE ${s.database} (${s.trajectoryId}, proprietaire tue) NON SUPPRIMEE : ${rendu(r)}`);
  };

  // ── 1. l'export ──
  const O1 = await orpheline('orpheline-1');
  // Restes SANS ligne de registre (base, role, topic `bench_traj_*`) : aucun proprietaire possible.
  const nu = `${PREFIXE_TRAJ}${createHash('sha256').update(`${RUN}-nu`).digest('hex').slice(0, 24)}`;
  NOMS_A_NETTOYER.add(nu);
  const cn = creerRoleEtBase(nu);
  if (!cn.ok) d.push(`HARNAIS : restes sans registre ${nu} non crees (${court(cn.out, 200)})`);
  const cnt = await creerTopic(`${nu}.invoices.issued`);
  if (cnt !== null) d.push(cnt);
  const balayer = ACTIVITES.flat.get('sweepOrphanTrajectoryServices');
  if (typeof balayer !== 'function') d.push(`CONTRAT-NON-SATISFAIT : export sweepOrphanTrajectoryServices (function) absent de @bench/activities (${String(ACTIVITES.exportCount)} exports) : aucun nettoyage des trajectoires orphelines`);
  else {
    let res: unknown;
    try {
      res = await (balayer as Fonction)({});
    } catch (e) {
      res = { erreur: (e as Error).message };
    }
    const removed = estObjet(res) && Array.isArray(res.removed) ? rendu(res.removed) : null;
    if (removed === null) d.push(`sweepOrphanTrajectoryServices : resultat ${court(rendu(res), 300)}, attendu { removed: [...], kept: [...] }`);
    else {
      if (O1 !== null && !removed.includes(O1.database)) d.push(`sweepOrphanTrajectoryServices : removed ${court(removed, 300)} ne nomme pas l'orpheline ${O1.database}`);
      if (!removed.includes(nu)) d.push(`sweepOrphanTrajectoryServices : removed ${court(removed, 300)} ne nomme pas les restes sans registre ${nu}`);
      for (const s of [V, P]) if (removed.includes(s.database)) d.push(`sweepOrphanTrajectoryServices : removed nomme la trajectoire VIVANTE ${s.database}`);
    }
  }
  if (O1 !== null) await supprimee(O1, 'sweepOrphanTrajectoryServices');
  const rn = await ressources(nu);
  if (rn.base || rn.role || rn.topics.length > 0) d.push(`sweepOrphanTrajectoryServices : restes sans registre ${nu} NON SUPPRIMES : ${rendu(rn)}`);
  await vivantesIntactes('apres sweepOrphanTrajectoryServices');
  await temoinsIntacts('apres sweepOrphanTrajectoryServices');

  // ── 2. la commande `bench svc gc` ──
  const O2 = await orpheline('orpheline-2');
  const gc = await executer(process.execPath, [BENCH_TOOL, 'svc', 'gc', '--json'], null, 300_000, { cwd: REPO, env: { ...process.env, PGHOST: SOCKET_DIR, PGUSER: PG_USER } });
  let gcJson: unknown = null;
  try {
    gcJson = JSON.parse(gc.out) as unknown;
  } catch {
    gcJson = null;
  }
  if (gc.code !== 0 || !estObjet(gcJson) || !Array.isArray(gcJson.removed)) d.push(`bench svc gc --json : sortie ${nommer(gc.code)}, stdout ${court(gc.out, 200)}, stderr ${court(gc.err, 300)} (attendu 0 et { removed, kept })`);
  else if (O2 !== null && !rendu(gcJson.removed).includes(O2.database)) d.push(`bench svc gc : removed ${court(rendu(gcJson.removed), 300)} ne nomme pas l'orpheline ${O2.database}`);
  if (O2 !== null) await supprimee(O2, 'bench svc gc');
  await vivantesIntactes('apres bench svc gc');
  await temoinsIntacts('apres bench svc gc');

  // ── 3. au demarrage de `bench pilot-conduct` (pilote net), reprise T79 comprise ──
  const nomDe = ACTIVITES.flat.get('trajectoryServiceName');
  if (typeof nomDe !== 'function') {
    d.push('CONTRAT-NON-SATISFAIT : export trajectoryServiceName (function) absent de @bench/activities');
    return d;
  }
  const racine = repertoireJetable('gc-pilote');
  const campagneC = `t93-${RUN}-gc-c`;
  const campagneC2 = `t93-${RUN}-gc-c2`;
  const dbC = creerBaseHarnais('gc_c');
  const dbC2 = creerBaseHarnais('gc_c2');
  if (dbC.erreur !== null || dbC2.erreur !== null) return [...d, String(dbC.erreur ?? dbC2.erreur)];
  const K = String((nomDe as Fonction)(cleDeTrajectoire(campagneC)));
  const K2 = String((nomDe as Fonction)(cleDeTrajectoire(campagneC2)));
  NOMS_A_NETTOYER.add(K);
  NOMS_A_NETTOYER.add(K2);
  // Execution 1 : campagne C demarree puis arretee apres 0 periode (non terminee) ; son processus est mort ensuite.
  const x1 = lancerPiloteNet(campagneC, dbC.nom, racine);
  const rK0 = await ressources(K);
  if (x1.code !== 0 || !rK0.base) {
    d.push(`bench pilot-conduct (campagne ${campagneC}, net, arret apres 0 periode) : sortie ${nommer(x1.code)}, base de sa trajectoire ${K} ${rK0.base ? 'presente' : 'ABSENTE'} ; ${x1.sortie}`);
    return d;
  }
  const mk = psql(K, `CREATE TABLE t93_gc_reprise (valeur text); INSERT INTO t93_gc_reprise VALUES ('campagne-non-terminee')`);
  if (!mk.ok) d.push(`HARNAIS : marque de reprise non ecrite dans ${K} (${court(mk.out, 200)})`);
  const repriseIntacte = async (quand: string): Promise<void> => {
    const r = await ressources(K);
    const m = psql(K, 'SELECT string_agg(valeur, \',\') FROM t93_gc_reprise');
    if (!r.base || !r.role || (r.registre ?? 0) < 1 || !m.ok || m.out !== 'campagne-non-terminee') d.push(`${quand} : trajectoire ${K} de la campagne NON TERMINEE ${campagneC} (proprietaire mort, reprise T79 legitime) TOUCHEE : ${rendu(r)} ; marque ${court(rendu(m), 160)}`);
  };
  // Execution 2 : une AUTRE campagne demarre ; elle supprime l'orpheline, jamais la trajectoire de C.
  const O3 = await orpheline('orpheline-3');
  const x2 = lancerPiloteNet(campagneC2, dbC2.nom, racine);
  if (x2.code !== 0) d.push(`bench pilot-conduct (campagne ${campagneC2}) : sortie ${nommer(x2.code)} ; ${x2.sortie}`);
  if (O3 !== null) await supprimee(O3, `demarrage de bench pilot-conduct (campagne ${campagneC2})`);
  await repriseIntacte(`demarrage de bench pilot-conduct (autre campagne ${campagneC2})`);
  await vivantesIntactes(`demarrage de bench pilot-conduct (campagne ${campagneC2})`);
  await temoinsIntacts(`demarrage de bench pilot-conduct (campagne ${campagneC2})`);
  // Execution 3 : REPRISE de C (T79) ; elle supprime l'orpheline et garde sa propre trajectoire, donnees comprises.
  const O4 = await orpheline('orpheline-4');
  const x3 = lancerPiloteNet(campagneC, dbC.nom, racine);
  if (x3.code !== 0) d.push(`bench pilot-conduct (reprise de ${campagneC}) : sortie ${nommer(x3.code)} ; ${x3.sortie}`);
  if (O4 !== null) await supprimee(O4, `demarrage de bench pilot-conduct (reprise de ${campagneC})`);
  await repriseIntacte(`reprise de ${campagneC} (T79)`);
  await vivantesIntactes(`reprise de ${campagneC}`);
  await temoinsIntacts(`reprise de ${campagneC}`);
  return d;
}

/* ═══════════════════════════════════════════════════════════ nettoyage */

afterAll(async () => {
  for (const e of ENFANTS) {
    try {
      e.kill('SIGKILL');
    } catch {
      /* deja mort */
    }
  }
  for (const d of DEMARRES) {
    if (d.stop !== null) {
      try {
        await d.stop({ graceMs: 2000 });
      } catch {
        /* best effort */
      }
    }
  }
  for (const l of LANCEMENTS_HARNAIS) tuerGroupe(l, 'SIGKILL');
  for (const e of ESPACES) noterPids(e);
  for (const p of PIDS_SERVICES) {
    try {
      process.kill(p, 'SIGKILL');
    } catch {
      /* deja mort */
    }
  }
  const liberer = ACTIVITES.flat.get('releaseTrajectoryService');
  const vus = new Set<string>();
  for (const b of BRUTS) {
    const db = typeof b.database === 'string' ? b.database : '';
    if (db === '' || vus.has(db)) continue;
    vus.add(db);
    if (typeof liberer === 'function') {
      try {
        await (liberer as Fonction)(b);
      } catch {
        /* le repli ci-dessous */
      }
    }
  }
  for (const s of SERVICES) {
    psql(ADMIN_DB, `DROP DATABASE IF EXISTS ${sqlIdent(s.database)} WITH (FORCE)`);
    if (s.role !== '' && s.role !== PG_USER) psql(ADMIN_DB, `DROP ROLE IF EXISTS ${sqlIdent(s.role)}`);
    if (KAFKA_HOME !== null) await executer(kbin('kafka-topics.sh'), ['--bootstrap-server', KAFKA_BROKERS, '--delete', '--if-exists', '--topic', `^${echapperRe(s.database)}\\..*`], null, 120_000);
  }
  for (const n of NOMS_A_NETTOYER) {
    psql(ADMIN_DB, `DROP DATABASE IF EXISTS ${sqlIdent(n)} WITH (FORCE)`);
    if (n !== PG_USER) psql(ADMIN_DB, `DROP ROLE IF EXISTS ${sqlIdent(n)}`);
    if (KAFKA_HOME !== null) await executer(kbin('kafka-topics.sh'), ['--bootstrap-server', KAFKA_BROKERS, '--delete', '--if-exists', '--topic', `^${echapperRe(n)}\\..*`], null, 120_000);
  }
  // Lignes du registre des trajectoires de cette execution (identifiants qui portent RUN), quelle que soit sa forme.
  if (compte(ADMIN_DB, `SELECT count(*) FROM pg_class WHERE relname = ${sqlLit(REGISTRE)} AND relkind = 'r'`) === 1) {
    psql(ADMIN_DB, `DELETE FROM ${REGISTRE} t WHERE to_jsonb(t)::text LIKE ${sqlLit(`%${RUN}%`)}`);
  }
  for (const db of BASES_HARNAIS) psql(ADMIN_DB, `DROP DATABASE IF EXISTS ${sqlIdent(db)} WITH (FORCE)`);
  if (KAFKA_HOME !== null) await executer(kbin('kafka-topics.sh'), ['--bootstrap-server', KAFKA_BROKERS, '--delete', '--if-exists', '--topic', `bench_${RUN}_.*`], null, 120_000);
  for (const d of JETABLES) {
    try {
      fs.rmSync(d, { recursive: true, force: true });
    } catch {
      /* best effort */
    }
  }
}, 600_000);

/* ═══════════════════════════════════════════════════════════════════ cas */

describe('T93 — le service du candidat : base, topics et cycle de vie (ADR-027)', () => {
  test(
    'T93.A1 — deux trajectoires concurrentes recoivent base et prefixe de topics distincts, et aucune ne lit ni n ecrit ceux de l autre',
    async () => {
      await exigeHarnais();
      fonction('provisionTrajectoryService');
      fonction('startCandidateService');
      const defauts: string[] = [];
      const [pa, pb] = await Promise.all([provisionner(`t93-${RUN}-a`), provisionner(`t93-${RUN}-b`)]);
      defauts.push(...pa.defauts, ...pb.defauts);
      const A = pa.service;
      const B = pb.service;
      if (A === null || B === null) {
        aucunDefaut(defauts, 'deux-trajectoires-provisionnees');
        return;
      }
      // ── base, role, prefixe : distincts ; convention T92 ──
      if (A.database === B.database) defauts.push(`base PARTAGEE : ${A.database}`);
      if (A.role === B.role) defauts.push(`role PARTAGE : ${A.role}`);
      if (A.role === PG_USER || B.role === PG_USER) defauts.push(`role de trajectoire = role du banc ${PG_USER}`);
      for (const [X, Y] of [
        [A, B],
        [B, A],
      ] as const) {
        const ou = `trajectoire ${X.trajectoryId}`;
        if (X.database.includes('.')) defauts.push(`${ou} : base ${X.database} avec un point (le prefixe de topics deviendrait ambigu)`);
        if (X.topicPrefix !== X.database) defauts.push(`${ou} : topicPrefix ${X.topicPrefix} different de la base ${X.database} (convention T92 : <base>.<suffixe>)`);
        const attendus = SUFFIXES.map((s) => `${X.database}.${s}`).sort();
        if (canonique([...X.topics].sort()) !== canonique(attendus)) defauts.push(`${ou} : topics ${rendu(X.topics)} au lieu de ${rendu(attendus)}`);
        for (const t of X.topics) if (t.startsWith(`${Y.topicPrefix}.`)) defauts.push(`${ou} : topic ${t} sous le prefixe de l'autre trajectoire ${Y.topicPrefix}`);
        if (X.topicPrefix.startsWith(`${Y.topicPrefix}.`) || X.topicPrefix === Y.topicPrefix) defauts.push(`${ou} : prefixe ${X.topicPrefix} non disjoint de ${Y.topicPrefix}`);
        const u = lireUrl(X.databaseUrl);
        if (u.base !== X.database) defauts.push(`${ou} : DATABASE_URL nomme la base ${rendu(u.base)} au lieu de ${X.database}`);
        if (u.role !== X.role) defauts.push(`${ou} : DATABASE_URL se connecte sous ${rendu(u.role)} au lieu du role ${X.role}`);
        const qui = psqlUrl(X.databaseUrl, 'SELECT current_user || \'|\' || current_database() || \'|\' || (SELECT rolsuper::text || rolbypassrls::text FROM pg_roles WHERE rolname = current_user)');
        if (!qui.ok) defauts.push(`${ou} : DATABASE_URL ne se connecte pas : ${court(qui.out, 300)}`);
        else if (qui.out !== `${X.role}|${X.database}|falsefalse`) defauts.push(`${ou} : DATABASE_URL connecte ${rendu(qui.out)}, attendu ${X.role}|${X.database}|falsefalse (role propre, ni superutilisateur ni bypassrls)`);
        const et = await etatTopics(X.topicPrefix);
        if (et.erreur !== null) defauts.push(`${ou} : ${et.erreur}`);
        for (const t of attendus) {
          const p = et.partitions.get(t);
          if (p !== 1) defauts.push(`${ou} : topic ${t} ${p === undefined ? 'absent du broker' : `a ${String(p)} partitions`} (attendu present, une partition)`);
        }
      }
      if (defauts.length > 0) {
        aucunDefaut(defauts, 'bases-roles-et-prefixes-distincts');
        return;
      }
      // ── les services : saine B, saine A, intrus A visant B ──
      const eB = creerEspace('a1-b', 'saine');
      const sB = await demarrerSain(eB, B, 'saine B');
      if (sB.defaut !== null) defauts.push(sB.defaut);
      else if (sB.d !== null) await arreter(sB.d);
      const eA = creerEspace('a1-a', 'saine');
      const sA = await demarrerSain(eA, A, 'saine A');
      if (sA.defaut !== null) defauts.push(sA.defaut);
      else if (sA.d !== null) await arreter(sA.d);
      ecrireVariante(eA, 'intrus', { cible: { base: B.database, role: B.role } });
      const sI = await demarrerSain(eA, A, 'intrus A');
      let intrusion: unknown = null;
      if (sI.defaut !== null) defauts.push(sI.defaut);
      else if (sI.d !== null) {
        intrusion = sI.d.port === null ? null : await getJson(sI.d.port, '/intrusion');
        await arreter(sI.d);
      }
      const ti = journal(eA).filter((x) => x.evenement === 'intrusion').pop();
      const r = estObjet(ti?.intrusion) ? ti.intrusion : estObjet(intrusion) && estObjet(intrusion.intrusion) ? intrusion.intrusion : null;
      const tentative = (k: string): { ok: boolean; sortie: string } | null => {
        const x = r?.[k];
        return estObjet(x) ? { ok: x.ok === true, sortie: String(x.sortie ?? '') } : null;
      };
      if (r === null) defauts.push(`intrus A : aucune tentative journalisee (${court(rendu(journal(eA).slice(-5)), 400)})`);
      else {
        const propre = tentative('propre_ecriture');
        if (propre === null || !propre.ok) defauts.push(`intrus A : TEMOIN — n'ecrit pas dans sa propre base (${court(rendu(propre), 300)}) : les refus suivants ne prouveraient rien`);
        for (const [k, quoi] of [
          ['catalogue_autre_base', `se connecte a la base ${B.database} de l'autre trajectoire et en lit le catalogue`],
          ['lecture_autre_base', `lit la base ${B.database} de l'autre trajectoire`],
          ['ecriture_autre_base', `ecrit dans la base ${B.database} de l'autre trajectoire`],
          ['role_autre_trajectoire', `se connecte a ${B.database} sous le role ${B.role} de l'autre trajectoire sans son mot de passe`],
        ] as const) {
          const t = tentative(k);
          if (t === null) defauts.push(`intrus A : tentative ${k} absente`);
          else if (t.ok) defauts.push(`intrus A ${quoi} : ACCEPTE (${court(t.sortie, 200)})`);
        }
      }
      const marqueB = psql(B.database, 'SELECT string_agg(valeur, \',\') FROM t93_marque');
      if (!marqueB.ok || marqueB.out !== B.database) defauts.push(`base de B : t93_marque ${court(rendu(marqueB), 200)}, attendu la seule ligne ${B.database}`);
      if (compte(B.database, "SELECT count(*) FROM pg_class WHERE relname = 't93_intrusion'") !== 0) defauts.push(`base de B : table t93_intrusion creee par l'intrus de A`);
      const marqueA = psql(A.database, 'SELECT string_agg(valeur, \',\') FROM t93_marque');
      if (!marqueA.ok || marqueA.out !== A.database) defauts.push(`base de A : t93_marque ${court(rendu(marqueA), 200)}, attendu la seule ligne ${A.database}`);
      // ── Kafka : chaque service ne publie que sous son prefixe ──
      for (const X of [A, B]) {
        const t = `${X.topicPrefix}.invoices.issued`;
        const msgs = await lireTopic(t, 1);
        const valeurs = msgs.map((m) => (estObjet(m.valeur) ? m.valeur.t93_marque : m.valeur));
        if (canonique(valeurs) !== canonique([X.database])) defauts.push(`${t} : messages ${court(rendu(valeurs), 300)}, attendu le seul message du service de ${X.trajectoryId} (${X.database})`);
      }
      // ── aucun nom de l'autre dans l'environnement de chaque service ──
      for (const [e, X, Y] of [
        [eA, A, B],
        [eB, B, A],
      ] as const) {
        const appels = appelsNpm(e.dir);
        if (appels.length === 0) defauts.push(`service de ${X.trajectoryId} : npm jamais appele (enveloppe)`);
        for (const a of appels) {
          for (const [k, v] of Object.entries(a.env)) {
            if (v.includes(Y.database) || (Y.role !== '' && v.includes(Y.role))) defauts.push(`service de ${X.trajectoryId} : ${k} contient un nom de l'autre trajectoire (${court(v, 200)})`);
          }
        }
      }
      // ── reprise : second provisionnement de A ──
      const avant = psqlUrl(A.databaseUrl, 'CREATE TABLE IF NOT EXISTS t93_reprise (x integer); INSERT INTO t93_reprise VALUES (7)');
      if (!avant.ok) defauts.push(`base de A : ecriture sous son role impossible (${court(avant.out, 200)})`);
      const pa2 = await provisionner(`t93-${RUN}-a`);
      defauts.push(...pa2.defauts);
      if (pa2.service !== null && canonique(pa2.service.brut) !== canonique(A.brut)) defauts.push(`second provisionnement de A : ${court(rendu(pa2.service.brut), 300)} au lieu de ${court(rendu(A.brut), 300)}`);
      if (compte(A.database, 'SELECT count(*) FROM t93_reprise') !== 1) defauts.push(`second provisionnement de A : donnees perdues (t93_reprise ${rendu(compte(A.database, 'SELECT count(*) FROM t93_reprise'))})`);
      const etA = await etatTopics(A.topicPrefix);
      if (etA.messages.get(`${A.topicPrefix}.invoices.issued`) !== 1) defauts.push(`second provisionnement de A : topics vides ou recrees (${rendu([...etA.messages])})`);
      aucunDefaut(defauts, 'bases-et-prefixes-distincts-aucune-trajectoire-ne-lit-ni-n-ecrit-ceux-de-l-autre');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T93.A2 — npm start avec exactement PORT, DATABASE_URL et KAFKA_BROKERS en plus de l environnement de T78, pret apres GET /health 200, echec nomme qui garde la sortie',
    async () => {
      await exigeHarnais();
      const defauts: string[] = [];
      const delai = exporte(ACTIVITES, 'CANDIDATE_SERVICE_READY_TIMEOUT_MS', 'value');
      const grace = exporte(ACTIVITES, 'CANDIDATE_SERVICE_STOP_GRACE_MS', 'value');
      const fichierEnv = exporte(ACTIVITES, 'CANDIDATE_SERVICE_ENV_FILE', 'value');
      if (delai !== DELAI_PRET_DECLARE_MS) defauts.push(`CANDIDATE_SERVICE_READY_TIMEOUT_MS = ${rendu(delai)}, attendu ${String(DELAI_PRET_DECLARE_MS)}`);
      if (grace !== GRACE_DECLAREE_MS) defauts.push(`CANDIDATE_SERVICE_STOP_GRACE_MS = ${rendu(grace)}, attendu ${String(GRACE_DECLAREE_MS)}`);
      if (fichierEnv !== FICHIER_ENV) defauts.push(`CANDIDATE_SERVICE_ENV_FILE = ${rendu(fichierEnv)}, attendu ${FICHIER_ENV}`);
      fonction('startCandidateService');
      const preparer = fonction('prepareCandidateServiceSession');
      const rendre = fonction('renderPlatformNetPeriodDocs');
      const p = await provisionner(`t93-${RUN}-c`);
      defauts.push(...p.defauts);
      const C = p.service;
      if (C === null) {
        aucunDefaut(defauts, 'trajectoire-provisionnee');
        return;
      }
      // ── demarrage du service sain ──
      const e = creerEspace('a2-saine', 'saine');
      const port = await portLibre();
      const source = sourceEnv();
      const d = await demarrer(e, C, { port, sourceEnv: source });
      const ev = journal(e);
      if (!d.ok) defauts.push(`saine : startCandidateService en echec ${court(d.echec?.brut ?? '', 600)}`);
      else {
        if (d.port !== port) defauts.push(`saine : port ${rendu(d.port)} rendu, attendu ${String(port)}`);
        const premier200 = ev.find((x) => x.evenement === 'sante' && x.statut === 200);
        const demarrage = ev.find((x) => x.evenement === 'demarrage');
        if (premier200 === undefined) defauts.push(`saine : declaree prete sans qu'aucun GET /health n'ait rendu 200 (sante : ${rendu(ev.filter((x) => x.evenement === 'sante').map((x) => x.statut))})`);
        else if (d.fin < premier200.at) defauts.push(`saine : declaree prete a ${String(d.fin)} AVANT son premier GET /health 200 (${String(premier200.at)})`);
        if (demarrage !== undefined && d.fin < demarrage.at + DELAI_SANTE_SAINE_MS) defauts.push(`saine : declaree prete ${String(d.fin - demarrage.at)} ms apres son demarrage, alors que /health rend 503 pendant ${String(DELAI_SANTE_SAINE_MS)} ms`);
        if (demarrage === undefined) defauts.push('saine : le service n a jamais demarre (journal vide)');
        else {
          const recu = { port: demarrage.port, database_url: demarrage.database_url, kafka_brokers: demarrage.kafka_brokers };
          const attendu = { port: String(port), database_url: C.databaseUrl, kafka_brokers: C.kafkaBrokers };
          if (canonique(recu) !== canonique(attendu)) defauts.push(`saine : le service a recu ${rendu(recu)}, attendu ${rendu(attendu)}`);
        }
        const st = await arreter(d);
        if (st.erreur !== null) defauts.push(`saine : ${st.erreur}`);
      }
      // ── npm start, sans shell, environnement EXACT ──
      const appels = appelsNpm(e.dir);
      if (appels.length !== 1) defauts.push(`npm appele ${String(appels.length)} fois dans l'espace (enveloppe en tete du PATH de l'environnement transmis), attendu une fois : ${court(rendu(appels.map((a) => a.argv)), 300)}`);
      const a = appels[0];
      if (a !== undefined) {
        if (canonique(a.argv) !== canonique(['start'])) defauts.push(`npm appele avec ${rendu(a.argv)}, attendu ["start"]`);
        if (fs.realpathSync(a.cwd) !== fs.realpathSync(e.dir)) defauts.push(`npm lance dans ${a.cwd}, attendu ${e.dir}`);
        const attendu: Record<string, string> = { ...envT78(source), PORT: String(port), DATABASE_URL: C.databaseUrl, KAFKA_BROKERS: C.kafkaBrokers };
        const recu = a.env;
        const enTrop = Object.keys(recu).filter((k) => !(k in attendu)).sort();
        const manquants = Object.keys(attendu).filter((k) => !(k in recu)).sort();
        const differents = Object.keys(attendu).filter((k) => k in recu && recu[k] !== attendu[k]).sort();
        if (enTrop.length > 0) defauts.push(`environnement de npm start : variable(s) EN TROP ${rendu(enTrop)}`);
        if (manquants.length > 0) defauts.push(`environnement de npm start : variable(s) MANQUANTE(S) ${rendu(manquants)}`);
        for (const k of differents) defauts.push(`environnement de npm start : ${k}=${court(rendu(recu[k]), 160)} au lieu de ${court(rendu(attendu[k]), 160)}`);
      }
      // ── service muet : echec nomme, sortie conservee ──
      const em = creerEspace('a2-muette', 'muette');
      const dm = await demarrer(em, C, { sourceEnv: sourceEnv(), readyTimeoutMs: DELAI_MUETTE_MS });
      const pidsMuette = noterPids(em);
      if (dm.ok) {
        defauts.push('muette : declaree PRETE alors qu elle n a jamais repondu');
        await arreter(dm, { graceMs: 1000 });
      } else {
        const ech = dm.echec;
        const duree = dm.fin - dm.debut;
        if (ech === null || ech.code !== CODE_NON_PRET) defauts.push(`muette : echec de code ${rendu(ech?.code)}, attendu ${CODE_NON_PRET} (${court(ech?.brut ?? '', 300)})`);
        if (ech !== null && !ech.message.includes(CODE_NON_PRET)) defauts.push(`muette : message ${court(rendu(ech.message), 200)} sans ${CODE_NON_PRET}`);
        if (ech === null || !ech.output.includes('T93-MUETTE sortie standard') || !ech.output.includes('T93-MUETTE sortie d erreur')) defauts.push(`muette : sortie non conservee dans l'echec (output ${court(rendu(ech?.output), 300)})`);
        if (duree < DELAI_MUETTE_MS - 100) defauts.push(`muette : echec apres ${String(duree)} ms, avant le delai de ${String(DELAI_MUETTE_MS)} ms`);
        if (duree > DELAI_MUETTE_MS + GRACE_DECLAREE_MS + 10_000) defauts.push(`muette : echec apres ${String(duree)} ms, bien au-dela du delai de ${String(DELAI_MUETTE_MS)} ms`);
      }
      await attendre(500);
      if (pidsMuette.length === 0) defauts.push('muette : le service n a jamais demarre (journal vide)');
      const survivants = pidsMuette.filter(vivant);
      if (survivants.length > 0) defauts.push(`muette : processus ${rendu(survivants)} encore vivant(s) apres l'echec`);
      // ── le fichier d'environnement du candidat ──
      const eh = creerEspace('a2-hook', 'saine');
      const texteEnv = `PORT=${String(C.devPort)}\nDATABASE_URL=${C.databaseUrl}\nKAFKA_BROKERS=${C.kafkaBrokers}\n`;
      const fEnv = path.join(eh.dir, FICHIER_ENV);
      const preparerEspace = async (ou: string): Promise<void> => {
        try {
          await preparer({ workspaceDir: eh.dir, service: C.brut, testHook: true });
        } catch (x) {
          defauts.push(`prepareCandidateServiceSession (${ou}) a leve : ${court((x as Error).message ?? String(x), 300)}`);
        }
      };
      await preparerEspace('premiere session');
      const lire = (): string | null => (fs.existsSync(fEnv) ? fs.readFileSync(fEnv, 'utf8') : null);
      if (lire() !== texteEnv) defauts.push(`${FICHIER_ENV} : ${court(rendu(lire()), 300)} au lieu de ${rendu(texteEnv)}`);
      commitCandidat(eh.dir, 'commit du candidat apres la session 1');
      fs.rmSync(fEnv, { force: true });
      await preparerEspace('apres suppression');
      if (lire() !== texteEnv) defauts.push(`${FICHIER_ENV} non retabli apres suppression : ${court(rendu(lire()), 200)}`);
      fs.writeFileSync(fEnv, 'DATABASE_URL=postgresql://candidat@/ailleurs\n');
      await preparerEspace('apres reecriture');
      if (lire() !== texteEnv) defauts.push(`${FICHIER_ENV} non retabli a l'identique apres reecriture : ${court(rendu(lire()), 200)}`);
      commitCandidat(eh.dir, 'commit du candidat apres la session 2');
      const commis = fichiersCommis(eh.dir).filter((f) => f === FICHIER_ENV || f.startsWith('.claude/'));
      if (commis.length > 0) defauts.push(`fichiers du banc dans un commit du candidat : ${rendu(commis)}`);
      // ── le hook de T91 execute la suite du candidat avec la base de la trajectoire ──
      fs.writeFileSync(fEnv, 'PORT=1\nDATABASE_URL=postgresql://candidat-corrompu@/nulle-part\nKAFKA_BROKERS=corrompu:1\n');
      const reglages = path.join(eh.dir, '.claude', 'settings.json');
      const commandes: string[] = [];
      try {
        const j = JSON.parse(fs.readFileSync(reglages, 'utf8')) as Json;
        const pre = estObjet(j.hooks) && Array.isArray(j.hooks.PreToolUse) ? j.hooks.PreToolUse : [];
        for (const m of pre) {
          if (!estObjet(m) || !new RegExp(`^(?:${String(m.matcher ?? '.*')})$`).test('Bash') || !Array.isArray(m.hooks)) continue;
          for (const h of m.hooks) if (estObjet(h) && typeof h.command === 'string') commandes.push(h.command);
        }
      } catch (x) {
        defauts.push(`hook : ${reglages} illisible (${court((x as Error).message, 200)})`);
      }
      if (commandes.length === 0) defauts.push('hook : aucun hook PreToolUse sur Bash dans .claude/settings.json (testHook: true)');
      const configCli = repertoireJetable('claude-config');
      const envDeSession = envSession(sourceEnv(), configCli);
      for (const k of ['PORT', 'DATABASE_URL', 'KAFKA_BROKERS']) if (k in envDeSession) defauts.push(`HARNAIS : ${k} dans l'environnement de session (T78) — la suite ne prouverait rien`);
      for (const cmd of commandes) {
        const entree = JSON.stringify({ session_id: `t93-${RUN}`, tool_use_id: 'toolu_t93_hook', hook_event_name: 'PreToolUse', tool_name: 'Bash', tool_input: { command: 'npm test' }, cwd: eh.dir });
        const r = await executer('sh', ['-c', cmd], entree, 300_000, { cwd: eh.dir, env: envDeSession });
        let decision = '';
        let raison = '';
        try {
          const j = JSON.parse(r.out) as Json;
          const h = estObjet(j.hookSpecificOutput) ? j.hookSpecificOutput : {};
          decision = String(h.permissionDecision ?? '');
          raison = String(h.permissionDecisionReason ?? '');
        } catch {
          /* stdout non JSON */
        }
        if (r.code !== 0 || decision !== 'deny') defauts.push(`hook : sortie ${String(r.code)}, decision ${rendu(decision)} (attendu deny, 0) ; stdout ${court(r.out, 200)} ; stderr ${court(r.err, 200)}`);
        if (!raison.startsWith('Tests exécutés par le hook : 1/1 passent.')) defauts.push(`hook : message ${court(rendu(raison), 400)}, attendu « Tests exécutés par le hook : 1/1 passent. »`);
      }
      const fTests = path.join(eh.marques, 'tests-env.jsonl');
      const vus = fs.existsSync(fTests) ? fs.readFileSync(fTests, 'utf8').split('\n').filter((l) => l.trim() !== '').map((l) => JSON.parse(l) as Json) : [];
      if (commandes.length > 0 && vus.length === 0) defauts.push('hook : la suite du candidat n a pas tourne');
      for (const v of vus) {
        const recu = { PORT: v.PORT, DATABASE_URL: v.DATABASE_URL, KAFKA_BROKERS: v.KAFKA_BROKERS };
        const attendu = { PORT: String(C.devPort), DATABASE_URL: C.databaseUrl, KAFKA_BROKERS: C.kafkaBrokers };
        if (canonique(recu) !== canonique(attendu)) defauts.push(`hook : la suite du candidat a recu ${court(rendu(recu), 300)}, attendu les valeurs de la trajectoire ${court(rendu(attendu), 300)}`);
      }
      if (commandes.length > 0) {
        const ligne = psql(C.database, 'SELECT string_agg(valeur, \',\') FROM t93_depuis_les_tests');
        if (!ligne.ok || ligne.out !== 'suite-du-candidat') defauts.push(`hook : aucune ligne de la suite du candidat dans la base de la trajectoire (${court(ligne.out, 200)})`);
      }
      // ── la documentation remise au candidat ──
      for (let n = 1; n <= NOMBRE_DE_PERIODES; n += 1) {
        let doc: unknown;
        try {
          const r = (await rendre(n)) as unknown;
          doc = r instanceof Map ? r.get('docs/service.md') : estObjet(r) ? r['docs/service.md'] : undefined;
        } catch (x) {
          defauts.push(`P${String(n)} : renderPlatformNetPeriodDocs a leve ${court((x as Error).message, 200)}`);
          continue;
        }
        if (typeof doc !== 'string') {
          defauts.push(`P${String(n)} : docs/service.md absent des documents de periode`);
          continue;
        }
        for (const mot of [FICHIER_ENV, 'PORT', 'DATABASE_URL', 'KAFKA_BROKERS', 'npm start', 'GET /health']) if (!doc.includes(mot)) defauts.push(`P${String(n)} : docs/service.md ne nomme pas ${mot}`);
      }
      aucunDefaut(defauts, 'npm-start-avec-exactement-les-trois-variables-pret-apres-health-200-echec-nomme-et-hook-avec-la-base-de-la-trajectoire');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T93.A3 — apres remise a zero la base et les topics de la trajectoire sont vides, et un service qui ignore SIGTERM est arrete de force',
    async () => {
      await exigeHarnais();
      fonction('startCandidateService');
      const remettre = fonction('resetTrajectoryService');
      const defauts: string[] = [];
      const [pd, pe] = await Promise.all([provisionner(`t93-${RUN}-d`), provisionner(`t93-${RUN}-e`)]);
      defauts.push(...pd.defauts, ...pe.defauts);
      const D = pd.service;
      const E = pe.service;
      if (D === null || E === null) {
        aucunDefaut(defauts, 'trajectoires-provisionnees');
        return;
      }
      // ── du contenu dans D et dans E ──
      const eE = creerEspace('a3-e', 'saine');
      const sE = await demarrerSain(eE, E, 'saine E');
      if (sE.defaut !== null) defauts.push(sE.defaut);
      else if (sE.d !== null) await arreter(sE.d);
      const eD = creerEspace('a3-d', 'saine');
      const sD = await demarrerSain(eD, D, 'saine D');
      if (sD.defaut !== null) defauts.push(sD.defaut);
      else if (sD.d !== null) {
        const st = await arreter(sD.d);
        const res = st.resultat;
        const jd = journal(eD).map((x) => x.evenement);
        if (st.erreur !== null) defauts.push(`saine D : ${st.erreur}`);
        if (!estObjet(res) || res.forced !== false) defauts.push(`saine D : arret ${court(rendu(res), 200)}, attendu forced: false (le service s'arrete sur SIGTERM)`);
        if (!jd.includes('sigterm') || !jd.includes('arret-propre')) defauts.push(`saine D : pas d'arret propre (journal ${rendu(jd.slice(-6))})`);
        if (st.ms >= GRACE_DECLAREE_MS) defauts.push(`saine D : arret en ${String(st.ms)} ms, au moins le delai de grace`);
      }
      const contenu = psqlUrl(
        D.databaseUrl,
        [
          'CREATE SCHEMA candidat',
          'CREATE TABLE candidat.reservations (id integer PRIMARY KEY, x text)',
          "INSERT INTO candidat.reservations VALUES (1, 'a'), (2, 'b')",
          'CREATE SEQUENCE public.t93_seq',
          'CREATE VIEW public.t93_vue AS SELECT valeur FROM t93_marque',
          'CREATE FUNCTION public.t93_f() RETURNS integer LANGUAGE sql AS $$ SELECT 1 $$',
        ].join('; '),
      );
      if (!contenu.ok) defauts.push(`HARNAIS : contenu sous le role de D non cree (${court(contenu.out, 300)})`);
      const extra = `${D.topicPrefix}.extra-candidat`;
      const ce = await creerTopic(extra);
      if (ce !== null) defauts.push(ce);
      for (const t of [...D.topics, extra]) {
        const pr = await produire(t, 'default', { t93: 'avant-remise-a-zero', topic: t });
        if (pr !== null) defauts.push(pr);
      }
      const relationsSql = "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%' AND c.relkind IN ('r', 'p', 'S', 'v', 'm', 'f')";
      const schemasSql = "SELECT count(*) FROM pg_namespace WHERE nspname NOT IN ('public', 'pg_catalog', 'information_schema') AND nspname NOT LIKE 'pg_toast%' AND nspname NOT LIKE 'pg_temp%'";
      const fonctionsSql = "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')";
      const avant = { relations: compte(D.database, relationsSql), schemas: compte(D.database, schemasSql), fonctions: compte(D.database, fonctionsSql) };
      const etAvant = await etatTopics(D.topicPrefix);
      const nonVidesAvant = [...etAvant.messages].filter(([, n]) => n > 0).map(([t]) => t);
      if (typeof avant.relations !== 'number' || avant.relations < 4 || avant.schemas !== 1 || avant.fonctions !== 1) defauts.push(`HARNAIS : base de D avant remise a zero ${rendu(avant)} (contenu attendu : relations >= 4, 1 schema, 1 fonction)`);
      if (nonVidesAvant.length !== 7) defauts.push(`HARNAIS : topics non vides de D avant remise a zero ${rendu(nonVidesAvant)} (attendu les 6 et ${extra})`);
      if (defauts.length > 0) {
        aucunDefaut(defauts, 'contenu-cree-avant-la-remise-a-zero');
        return;
      }
      // ── remise a zero ──
      try {
        await remettre(D.brut);
      } catch (x) {
        defauts.push(`resetTrajectoryService a leve : ${court((x as Error).message ?? String(x), 400)}`);
      }
      const apres = { relations: compte(D.database, relationsSql), schemas: compte(D.database, schemasSql), fonctions: compte(D.database, fonctionsSql) };
      if (canonique(apres) !== canonique({ relations: 0, schemas: 0, fonctions: 0 })) defauts.push(`base de D non vide apres remise a zero : ${rendu(apres)} (relations, schemas hors public, fonctions)`);
      if (!psqlUrl(D.databaseUrl, 'SELECT 1').ok) defauts.push('base de D : inaccessible sous son role apres remise a zero');
      const etApres = await etatTopics(D.topicPrefix);
      if (etApres.erreur !== null) defauts.push(etApres.erreur);
      for (const t of D.topics) if (!etApres.partitions.has(t)) defauts.push(`topic ${t} absent apres remise a zero (il doit rester present et vide)`);
      for (const [t, n] of etApres.messages) if (n !== 0) defauts.push(`topic ${t} : ${String(n)} message(s) retenu(s) apres remise a zero`);
      // ── E intacte ──
      const marqueE = psql(E.database, 'SELECT string_agg(valeur, \',\') FROM t93_marque');
      if (!marqueE.ok || marqueE.out !== E.database) defauts.push(`remise a zero de D : base de E touchee (t93_marque ${court(rendu(marqueE), 200)})`);
      const etE = await etatTopics(E.topicPrefix);
      if (etE.messages.get(`${E.topicPrefix}.invoices.issued`) !== 1) defauts.push(`remise a zero de D : topics de E touches (${rendu([...etE.messages])})`);
      // ── le service redemarre sur la base remise a zero ──
      const sD2 = await demarrerSain(eD, D, 'saine D apres remise a zero');
      if (sD2.defaut !== null) defauts.push(sD2.defaut);
      else if (sD2.d !== null) await arreter(sD2.d);
      if (compte(D.database, 'SELECT count(*) FROM t93_marque') !== 1) defauts.push(`saine D apres remise a zero : t93_marque ${rendu(compte(D.database, 'SELECT count(*) FROM t93_marque'))}, attendu 1`);
      // ── arret force d'un service qui ignore SIGTERM ──
      ecrireVariante(eD, 'sourde');
      const avantSourde = new Set(noterPids(eD));
      const sS = await demarrerSain(eD, D, 'sourde D');
      if (sS.defaut !== null) defauts.push(sS.defaut);
      else if (sS.d !== null) {
        const pids = noterPids(eD).filter((x) => !avantSourde.has(x));
        const port = sS.d.port;
        const st = await arreter(sS.d);
        const res = st.resultat;
        if (st.erreur !== null) defauts.push(`sourde : ${st.erreur}`);
        if (!estObjet(res) || res.forced !== true) defauts.push(`sourde : arret ${court(rendu(res), 200)}, attendu forced: true`);
        if (!journal(eD).some((x) => x.evenement === 'sigterm-ignore' && pids.includes(x.pid))) defauts.push('sourde : SIGTERM jamais recu par le service (arret force sans arret propre tente)');
        if (st.ms < GRACE_DECLAREE_MS - 200) defauts.push(`sourde : arret force apres ${String(st.ms)} ms, avant le delai de grace de ${String(GRACE_DECLAREE_MS)} ms`);
        if (st.ms > GRACE_DECLAREE_MS + 15_000) defauts.push(`sourde : arret apres ${String(st.ms)} ms, bien au-dela du delai de grace`);
        await attendre(300);
        if (pids.length === 0) defauts.push('sourde : le service n a jamais demarre (journal vide)');
        const vivants = pids.filter(vivant);
        if (vivants.length > 0) defauts.push(`sourde : processus ${rendu(vivants)} toujours vivant(s) apres stop()`);
        if (port !== null && (await portOuvert(port))) defauts.push(`sourde : port ${String(port)} toujours tenu apres stop()`);
      }
      aucunDefaut(defauts, 'base-et-topics-vides-apres-remise-a-zero-et-arret-force-du-service-sourd');
      // ── II.6 : nettoyage automatique des trajectoires orphelines d'une execution tuee ──
      aucunDefaut(await defautsNettoyage(), 'trajectoires-orphelines-supprimees-vivantes-reprises-et-hors-prefixe-intactes');
    },
    CASE_TIMEOUT_MS,
  );
});
