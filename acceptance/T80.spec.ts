/**
 * acceptance/T80.spec.ts — suite d'acceptation de la tache T80.
 *
 * Cas requis (verification/tasks.extensions.json, ADR-022 L78, docs/specs/T80.md) :
 *   T80.A1 — `bench red <tache>` refuse de s'executer, AVANT de lancer la moindre suite,
 *            quand l'arbre de travail porte une modification suivie ou un fichier non suivi
 *            et non ignore, et le refus nomme ces chemins ;
 *   T80.A2 — sur un arbre propre, la suite de la porte rouge s'execute dans un checkout neuf
 *            du commit courant, de sorte qu'un `dist/` ou tout autre fichier ignore present
 *            dans l'arbre de travail ne change pas son verdict.
 *
 * ─────────────────────────────────────────────────────────────────────── I
 * D'OU CETTE SUITE TIENT CE QU'ELLE OBSERVE
 *
 *   - ADR-022, constat 3 et decision 3 : « `bench red` exécute la suite sur l'arbre de
 *     travail courant. Pendant T75, un `dist/` reconstruit depuis une implémentation non
 *     commise a fait juger « vide de sens » un cas qui était rouge au commit des tests » ;
 *     « `bench red` refuse un arbre de travail sale et exécute la suite sur un checkout
 *     neuf du commit courant ». Le scenario de A2 rejoue EXACTEMENT ce constat : un fichier
 *     ignore sous `dist/` fait passer au vert des cas rouges au commit, donc rend la porte
 *     VACUOUS si la suite lit l'arbre de travail ;
 *   - l'interface existante, lue en lecture seule : `node tools/bench red <Txx>` (verdict
 *     imprime `PORTE ROUGE <Txx> — <VERDICT>`, sortie 0 si et seulement si RED_RECORDED),
 *     l'enregistrement `red/<Txx>/<commit>.json` (schema bench.red/1) sur la branche
 *     orpheline `<branche>-ledger`, le registre lu par `loadRegistry`.
 * Aveuglement PROCEDURAL (ADR-001) : aucune implementation de T80 n'existait a l'ecriture.
 *
 * ─────────────────────────────────────────────────────────────────────── II
 * DISPOSITIF — LE DEPOT REEL N'EST JAMAIS TOUCHE
 *
 *   1. CLONE JETABLE. Pour chaque cas, `git clone --local --no-checkout` du depot dans un
 *      repertoire de os.tmpdir(), origine RETIREE aussitot (`git remote remove origin`) : ni
 *      ref, ni ledger, ni push ne peuvent remonter vers le depot reel. Jamais de
 *      `git worktree add` sur le depot reel. Le clone est checkoute sur une branche
 *      `sonde-t80` au commit HEAD du depot, puis recoit les fichiers de l'arbre de travail
 *      du depot qui different de HEAD (suivis modifies ou supprimes, non suivis non
 *      ignores) : la suite juge donc le socle tel qu'il est sous les yeux de qui l'execute
 *      (identique a HEAD dans le clean-room de `bench accept`).
 *   2. TACHE SYNTHETIQUE. Dans le clone SEULEMENT, `acceptance/T80.spec.ts` est remplacee par
 *      une suite minuscule (III) ; l'entree T80 du registre (acceptance_entry, cas requis
 *      T80.A1/T80.A2, `requires: [node22]`) reste celle du depot. Le tout est committe dans
 *      le clone : l'arbre du clone est alors PROPRE. Une branche orpheline vide
 *      `sonde-t80-ledger` y est creee (le ledger que `bench red` exige).
 *   3. DEPENDANCES. `pnpm install --frozen-lockfile --prefer-offline` dans le clone (comme la
 *      preparation du clean-room de `bench accept`) : `node_modules/` y est ignore, donc
 *      n'est pas une salete. C'est le dispositif fidele le moins cher : un vrai depot, le
 *      vrai `tools/bench`, le vrai registre, une suite qui tourne en quelques secondes.
 *
 * ─────────────────────────────────────────────────────────────────────── III
 * LA SUITE SYNTHETIQUE ET SON TEMOIN
 *
 *   Elle declare `T80.A1 …` et `T80.A2 …`, chacun ROUGE si et seulement si le fichier
 *   `dist/sonde-t80.txt` est absent a cote d'elle (chemin resolu depuis son propre
 *   import.meta.url). Au commit du clone ce fichier n'existe pas (dist/ est ignore) : le
 *   verdict d'un checkout neuf est donc RED_RECORDED, deux cas ROUGE sur ASSERTION_FAILED.
 *   A son CHARGEMENT, elle ajoute une ligne JSON a un fichier TEMOIN situe HORS du clone
 *   (chemin absolu ecrit en dur dans la suite synthetique) : le repertoire depuis lequel
 *   elle a ete chargee, et si la sonde y etait visible. Ce temoin est l'observable de
 *   « une suite a ete lancee » (A1 : il ne doit pas exister) et de « ou » (A2 : ailleurs que
 *   dans l'arbre de travail du clone). Il ne depend d'aucun detail du runner (repertoire de
 *   run, rapport Jest, sortie console).
 *
 * ─────────────────────────────────────────────────────────────────────── IV
 * POURQUOI CHAQUE CAS EST ROUGE A L'ECRITURE (T80 non implementee)
 *
 *   A1 : `bench red` ne regarde pas l'arbre : la suite est lancee (temoin ecrit), la porte
 *        rend RED_RECORDED (sortie 0) et le refus attendu n'existe pas.
 *   A2 : la suite tourne dans l'arbre de travail du clone, y voit `dist/sonde-t80.txt`, ses
 *        deux cas passent au vert sans contre-epreuve : INVALID_RED / VACUOUS_CASES
 *        (sortie 1), au lieu du RED_RECORDED du checkout neuf.
 */
import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { execFileSync, spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

/* ────────────────────────────────────────────────────────────────── constantes */

const TACHE = 'T80';
const BRANCHE = 'sonde-t80';
const LEDGER = `${BRANCHE}-ledger`;
const SONDE_IGNOREE = 'dist/sonde-t80.txt'; // relative a la racine du clone
const SUITE_SYNTHETIQUE = `acceptance/${TACHE}.spec.ts`;
const BORNE_BENCH_MS = 8 * 60 * 1000;
const BORNE_CAS_MS = 25 * 60 * 1000;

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

/** Environnement des commandes lancees dans le clone : sans trace du Jest englobant. */
function envPropre(): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = { ...process.env };
  for (const k of Object.keys(env)) {
    if (k.startsWith('JEST_') || k === 'BENCH_REGISTRY') delete env[k];
  }
  // Commits du clone : identite et signature locales, aucun crochet du depot reel.
  env.GIT_AUTHOR_NAME = 'sonde T80';
  env.GIT_AUTHOR_EMAIL = 'sonde-t80@invalid';
  env.GIT_COMMITTER_NAME = 'sonde T80';
  env.GIT_COMMITTER_EMAIL = 'sonde-t80@invalid';
  return env;
}

function g(cwd: string, args: string[], input?: string): string {
  return execFileSync('git', ['-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=/dev/null', ...args], {
    cwd,
    encoding: 'utf8',
    env: envPropre(),
    stdio: ['pipe', 'pipe', 'pipe'],
    maxBuffer: 64 * 1024 * 1024,
    ...(input !== undefined ? { input } : {}),
  }).trimEnd();
}

function gOuNull(cwd: string, args: string[]): string | null {
  try {
    return g(cwd, args);
  } catch {
    return null;
  }
}

function lignesZ(s: string): string[] {
  return s.split('\0').filter((x) => x !== '');
}

function reel(p: string): string {
  try {
    return fs.realpathSync(p);
  } catch {
    return path.resolve(p);
  }
}

/* ────────────────────────────────────────────────────────────── clone jetable */

interface Clone {
  racine: string; // repertoire temporaire, supprime en fin de cas
  depot: string; // l'arbre de travail du clone
  temoin: string; // fichier temoin HORS du clone
  commit: string; // HEAD du clone apres le commit de la suite synthetique
}

function suiteSynthetique(temoin: string): string {
  return `// Suite SYNTHETIQUE de acceptance/T80.spec.ts (depot reel) : n'existe que dans un clone jetable.
import * as fs from 'node:fs';
import * as path from 'node:path';
import { fileURLToPath } from 'node:url';

const ICI = path.dirname(fileURLToPath(import.meta.url));
const RACINE = path.resolve(ICI, '..');
const SONDE = path.join(RACINE, ${JSON.stringify(SONDE_IGNOREE)});
const VUE = fs.existsSync(SONDE);
fs.appendFileSync(${JSON.stringify(temoin)}, JSON.stringify({ racine: RACINE, sonde_visible: VUE, pid: process.pid }) + '\\n');

test('T80.A1 sonde synthetique : rouge tant que ${SONDE_IGNOREE} est absent', () => {
  expect(fs.existsSync(SONDE)).toBe(true);
});

test('T80.A2 sonde synthetique : rouge tant que ${SONDE_IGNOREE} est absent', () => {
  expect(fs.existsSync(SONDE)).toBe(true);
});
`;
}

function fabriquerClone(etiquette: string): Clone {
  const racine = fs.mkdtempSync(path.join(os.tmpdir(), `bench-t80-${etiquette}-`));
  const depot = path.join(racine, 'depot');
  const temoin = path.join(racine, 'suite-chargee.jsonl');
  const head = g(REPO, ['rev-parse', 'HEAD']);

  g(racine, ['clone', '--quiet', '--local', '--no-checkout', REPO, depot]);
  // Plus aucun lien vers le depot reel : ni ledger `origin/...`, ni push possible.
  g(depot, ['remote', 'remove', 'origin']);
  g(depot, ['checkout', '--quiet', '-b', BRANCHE, head]);

  // Report de l'arbre de travail du depot reel (ce qui differe de HEAD).
  const modifies = lignesZ(g(REPO, ['diff', '--name-only', '-z', 'HEAD']));
  const nonSuivis = lignesZ(g(REPO, ['ls-files', '-z', '--others', '--exclude-standard']));
  for (const rel of [...modifies, ...nonSuivis]) {
    if (rel === SUITE_SYNTHETIQUE) continue;
    const src = path.join(REPO, rel);
    const dst = path.join(depot, rel);
    if (fs.existsSync(src) && fs.statSync(src).isFile()) {
      fs.mkdirSync(path.dirname(dst), { recursive: true });
      fs.copyFileSync(src, dst);
    } else if (!fs.existsSync(src)) {
      fs.rmSync(dst, { force: true });
    }
  }

  fs.writeFileSync(path.join(depot, SUITE_SYNTHETIQUE), suiteSynthetique(temoin));
  g(depot, ['add', '-A']);
  g(depot, ['commit', '--quiet', '--no-verify', '-m', 'sonde T80 : suite synthetique']);

  // Ledger orphelin vide, comme une branche de travail neuve.
  const arbreVide = g(depot, ['mktree'], '');
  const racineLedger = g(depot, ['commit-tree', arbreVide, '-m', 'ledger de la sonde T80']);
  g(depot, ['update-ref', `refs/heads/${LEDGER}`, racineLedger]);

  const inst = spawnSync('pnpm', ['install', '--frozen-lockfile', '--prefer-offline', '--reporter=silent'], {
    cwd: depot,
    encoding: 'utf8',
    env: envPropre(),
    timeout: BORNE_BENCH_MS,
  });
  if (inst.status !== 0) {
    throw new Error(`DISPOSITIF : pnpm install a echoue dans le clone (code ${inst.status}) : ${(inst.stdout ?? '') + (inst.stderr ?? '')}`);
  }

  const sale = g(depot, ['status', '--porcelain']);
  if (sale !== '') throw new Error(`DISPOSITIF : le clone n'est pas propre apres preparation :\n${sale}`);
  return { racine, depot, temoin, commit: g(depot, ['rev-parse', 'HEAD']) };
}

function detruire(c: Clone | null): void {
  if (c) fs.rmSync(c.racine, { recursive: true, force: true });
}

/* ────────────────────────────────────────────────────────────── observations */

interface Passage {
  code: number | null;
  sortie: string; // stdout + stderr
  verdict: string | null; // lu sur la ligne `PORTE ROUGE <Txx> — <VERDICT>`
}

function benchRed(c: Clone): Passage {
  const r = spawnSync('node', ['tools/bench', 'red', TACHE], {
    cwd: c.depot,
    encoding: 'utf8',
    env: envPropre(),
    timeout: BORNE_BENCH_MS,
    maxBuffer: 64 * 1024 * 1024,
  });
  const sortie = `${r.stdout ?? ''}\n${r.stderr ?? ''}`;
  const m = new RegExp(`PORTE ROUGE ${TACHE}\\s+\\S+\\s+([A-Z_]+)`).exec(sortie);
  return { code: r.status, sortie, verdict: m ? m[1]! : null };
}

interface Chargement {
  racine: string;
  sonde_visible: boolean;
}

function chargements(c: Clone): Chargement[] {
  if (!fs.existsSync(c.temoin)) return [];
  return fs
    .readFileSync(c.temoin, 'utf8')
    .split('\n')
    .filter((l) => l.trim() !== '')
    .map((l) => JSON.parse(l) as Chargement);
}

function pointeLedger(c: Clone): string | null {
  return gOuNull(c.depot, ['rev-parse', '--verify', `refs/heads/${LEDGER}`]);
}

function enregistrementRouge(c: Clone): Record<string, unknown> | null {
  const brut = gOuNull(c.depot, ['show', `refs/heads/${LEDGER}:red/${TACHE}/${c.commit}.json`]);
  if (brut === null) return null;
  try {
    return JSON.parse(brut) as Record<string, unknown>;
  } catch {
    return null;
  }
}

function extrait(s: string, n = 1500): string {
  return s.length <= n ? s : `…${s.slice(-n)}`;
}

/* ────────────────────────────────────────────────────────────────── cas */

describe('T80 — la porte rouge sur un arbre propre (ADR-022 decision 3)', () => {
  test(
    'T80.A1 bench red refuse un arbre sale avant toute suite et nomme les chemins',
    () => {
      let c: Clone | null = null;
      try {
        c = fabriquerClone('a1');
        const depot = c.depot;
        const SUIVI = 'README.md';
        const NON_SUIVI = 'brouillon-sonde-t80.txt';
        // Preconditions du dispositif : le chemin suivi l'est, le non suivi n'est pas ignore.
        expect(gOuNull(depot, ['ls-files', '--error-unmatch', SUIVI])).not.toBeNull();
        expect(gOuNull(depot, ['check-ignore', '-q', NON_SUIVI])).toBeNull();

        const original = fs.readFileSync(path.join(depot, SUIVI), 'utf8');
        const salir = (suivi: boolean, nonSuivi: boolean): void => {
          if (suivi) fs.appendFileSync(path.join(depot, SUIVI), '\nmodification non commise (sonde T80)\n');
          if (nonSuivi) fs.writeFileSync(path.join(depot, NON_SUIVI), 'fichier non suivi (sonde T80)\n');
        };
        const nettoyer = (): void => {
          fs.writeFileSync(path.join(depot, SUIVI), original);
          fs.rmSync(path.join(depot, NON_SUIVI), { force: true });
          fs.rmSync(c!.temoin, { force: true });
        };

        const scenarios: Array<{ nom: string; suivi: boolean; nonSuivi: boolean }> = [
          { nom: 'modification suivie seule', suivi: true, nonSuivi: false },
          { nom: 'fichier non suivi seul', suivi: false, nonSuivi: true },
          { nom: 'modification suivie + fichier non suivi', suivi: true, nonSuivi: true },
        ];

        const defauts: string[] = [];
        for (const s of scenarios) {
          nettoyer();
          salir(s.suivi, s.nonSuivi);
          const porcelaine = g(depot, ['status', '--porcelain']);
          // Precondition : l'arbre est sale exactement comme annonce.
          expect(porcelaine.includes(SUIVI)).toBe(s.suivi);
          expect(porcelaine.includes(NON_SUIVI)).toBe(s.nonSuivi);

          const ledgerAvant = pointeLedger(c);
          const p = benchRed(c);
          const lances = chargements(c);
          const ledgerApres = pointeLedger(c);

          const d: string[] = [];
          if (p.code === 0) d.push(`bench red a reussi (code 0, verdict ${p.verdict ?? '?'}) sur un arbre sale`);
          if (p.code === null) d.push('bench red n a rendu aucun code (tue ?)');
          if (lances.length > 0)
            d.push(`une suite a ete lancee avant le refus (${lances.length} chargement(s) de la suite : ${lances.map((l) => l.racine).join(', ')})`);
          if (ledgerApres !== ledgerAvant) d.push(`le ledger a bouge (${ledgerAvant} -> ${ledgerApres}) : une porte a ete enregistree`);
          if (s.suivi && !p.sortie.includes(SUIVI)) d.push(`le refus ne nomme pas le chemin modifie ${SUIVI}`);
          if (s.nonSuivi && !p.sortie.includes(NON_SUIVI)) d.push(`le refus ne nomme pas le fichier non suivi ${NON_SUIVI}`);
          if (d.length > 0) defauts.push(`[${s.nom}] ${d.join(' ; ')}\n  sortie : ${extrait(p.sortie, 600)}`);
        }
        nettoyer();

        if (defauts.length > 0) throw new Error(`${defauts.length} DEFAUT(S) :\n${defauts.join('\n')}`);
        expect(defauts).toEqual([]);
      } finally {
        detruire(c);
      }
    },
    BORNE_CAS_MS,
  );

  test(
    'T80.A2 sur un arbre propre, un fichier ignore ne change pas le verdict : la suite tourne sur un checkout neuf',
    () => {
      let c: Clone | null = null;
      try {
        c = fabriquerClone('a2');
        const depot = c.depot;

        // REFERENCE : l'arbre du clone ne porte que node_modules/ (ignore) ; la sonde
        // n'existe pas au commit. Verdict attendu d'un checkout neuf : RED_RECORDED.
        const ref = benchRed(c);
        const refEnr = enregistrementRouge(c);
        const refCas = (refEnr?.cases as Array<{ id: string; state: string }> | undefined) ?? [];
        if (ref.code !== 0 || ref.verdict !== 'RED_RECORDED')
          throw new Error(
            `DISPOSITIF : la porte de reference (arbre propre, sans fichier ignore plante) devait rendre RED_RECORDED (code 0) ; ` +
              `observe code ${ref.code}, verdict ${ref.verdict ?? '?'}\n${extrait(ref.sortie)}`,
          );
        expect(refEnr?.verdict).toBe('RED_RECORDED');
        expect(refCas.map((r) => `${r.id}:${r.state}`).sort()).toEqual(['T80.A1:RED', 'T80.A2:RED']);
        fs.rmSync(c.temoin, { force: true });

        // PLANTATION d'un artefact ignore qui ferait passer les cas au vert si la suite
        // lisait l'arbre de travail : exactement le dist/ du constat 3 d'ADR-022.
        const sonde = path.join(depot, SONDE_IGNOREE);
        fs.mkdirSync(path.dirname(sonde), { recursive: true });
        fs.writeFileSync(sonde, 'artefact ignore, jamais committe (sonde T80)\n');
        expect(gOuNull(depot, ['check-ignore', '-q', SONDE_IGNOREE])).not.toBeNull();
        expect(g(depot, ['status', '--porcelain'])).toBe(''); // l'arbre reste PROPRE

        const p = benchRed(c);
        const enr = enregistrementRouge(c);
        const cas = (enr?.cases as Array<{ id: string; state: string }> | undefined) ?? [];
        const lances = chargements(c);

        const d: string[] = [];
        if (p.code !== ref.code || p.verdict !== ref.verdict)
          d.push(
            `verdict change par le fichier ignore : checkout neuf ${ref.verdict} (code ${ref.code}), ` +
              `avec ${SONDE_IGNOREE} dans l'arbre ${p.verdict ?? '?'} (code ${p.code})`,
          );
        if (enr?.verdict !== 'RED_RECORDED' || enr?.subject_commit !== c.commit)
          d.push(`enregistrement du ledger : verdict ${String(enr?.verdict)}, commit ${String(enr?.subject_commit)} (attendu RED_RECORDED sur ${c.commit})`);
        const etats = cas.map((r) => `${r.id}:${r.state}`).sort();
        if (JSON.stringify(etats) !== JSON.stringify(['T80.A1:RED', 'T80.A2:RED']))
          d.push(`etats des cas enregistres : ${JSON.stringify(etats)} (attendu les deux RED, comme au checkout neuf)`);
        if (lances.length === 0) d.push("la suite n'a pas ete chargee du tout");
        for (const l of lances) {
          if (reel(l.racine) === reel(depot)) d.push(`la suite a ete chargee depuis l'arbre de travail lui-meme (${l.racine}), pas depuis un checkout neuf`);
          if (l.sonde_visible) d.push(`le fichier ignore ${SONDE_IGNOREE} etait visible depuis la suite (${l.racine})`);
        }
        if (!fs.existsSync(sonde)) d.push(`le fichier ignore ${SONDE_IGNOREE} a ete retire de l'arbre de travail`);

        if (d.length > 0) throw new Error(`${d.length} DEFAUT(S) :\n${d.join('\n')}\n  sortie : ${extrait(p.sortie, 800)}`);
        expect(d).toEqual([]);
      } finally {
        detruire(c);
      }
    },
    BORNE_CAS_MS,
  );
});
