/**
 * acceptance/fixtures/platform-net/faux-service-memoire.ts — FAUX SERVICE de
 * la suite acceptance/T92.spec.ts (temoin du harnais de A2).
 *
 * Un serveur HTTP en processus qui sert le modele attendu F-PLATFORM EXISTANT
 * (`createPlatformModel` de @bench/oracle, prouve par T70-T72) derriere la
 * correspondance gelee de acceptance/reference-platform-net, en gardant son
 * etat EN MEMOIRE. Il ne parle ni a PostgreSQL ni a Kafka : ce n'est PAS le
 * modele attendu de T92 et il ne sert jamais a le remplacer.
 *
 * Il sert deux controles du harnais, avant que A2 juge le vrai modele :
 *   1. sans redemarrage, il reproduit chaque fait de P1-P3 traduit en HTTP :
 *      la traduction (routes, identifiants de chemin, en-tetes, parametres,
 *      codes HTTP) et la comparaison de la suite sont saines ;
 *   2. un redemarrage lui fait perdre son etat, et le rejeu diverge : le
 *      controle de persistance de A2 mord sur un service qui ne persiste pas.
 *
 * Il decode une requete selon `correspondance.json` (conventions, revision du
 * 14/11/2026) : il est DEPLOYE pour une periode (`deployer(n)`, qui garde son
 * etat : un temoin, pas un service) et ne sert que les routes et formes
 * collection actives a cette periode, sinon 404 ; identifiant du chemin remis
 * sous le nom de la version (v2 a partir de P24 sous X-Api-Version v2, v1
 * sinon) ; arguments GET/DELETE par parametres de requete (types des contrats
 * de periode), POST/PUT par corps JSON ; instant = X-Request-Time, sinon
 * l'horloge systeme ; aucun en-tete de periode lu ; reponse = la reponse
 * F-PLATFORM, code HTTP par la table.
 */
import * as http from 'node:http';

type Json = Record<string, unknown>;

export interface ModeleMemoire {
  apply(step: Json): Json;
}

export interface FauxService {
  readonly url: string;
  /** Perd tout l'etat : un nouveau modele neuf, comme un processus relance sans base. */
  redemarrer(): void;
  /** Change la periode servie SANS perdre l'etat (temoin de traduction seulement). */
  deployer(n: number): void;
  arreter(): Promise<void>;
}

interface Route {
  operation: string;
  methode: string;
  /** Gabarit de la route, ou de sa forme collection (c'est aussi la cle du contrat qui decrit ses parametres). */
  gabarit: string;
  succes: number;
  entre: number;
  identifiant: { parametre: string; v1: string; v2: string } | null;
}

const estObjet = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v);
const numero = (p: string): number => Number(p.replace(/^P/, ''));
const SANS_CORPS = ['GET', 'DELETE'];

function routesHttp(correspondance: Json): Route[] {
  const ops = Array.isArray(correspondance.operations) ? (correspondance.operations as Json[]) : [];
  const out: Route[] = [];
  for (const o of ops) {
    if (o.transport !== 'http') continue;
    const id = estObjet(o.identifiant) ? { parametre: String(o.identifiant.parametre), v1: String(o.identifiant.v1), v2: String(o.identifiant.v2) } : null;
    const base = { operation: String(o.operation), methode: String(o.methode), succes: Number(o.succes) };
    out.push({ ...base, gabarit: String(o.chemin), entre: numero(String(o.entre)), identifiant: id });
    const fc = o.forme_collection;
    if (estObjet(fc)) out.push({ ...base, gabarit: String(fc.chemin), entre: numero(String(fc.entre)), identifiant: null });
  }
  return out;
}

function correspondre(modele: string, chemin: string): Record<string, string> | null {
  const a = modele.split('/');
  const b = chemin.split('/');
  if (a.length !== b.length) return null;
  const params: Record<string, string> = {};
  for (let i = 0; i < a.length; i += 1) {
    const m = /^\{(.+)\}$/.exec(a[i] ?? '');
    if (m) params[m[1] ?? ''] = decodeURIComponent(b[i] ?? '');
    else if (a[i] !== b[i]) return null;
  }
  return params;
}

/** Type declare d'un parametre de requete par le contrat de la periode. */
function typeParametre(contrat: Json | undefined, chemin: string, methode: string, nom: string): string | null {
  const p = estObjet(contrat) && estObjet(contrat.paths) ? (contrat.paths as Json)[chemin] : undefined;
  const o = estObjet(p) ? p[methode.toLowerCase()] : undefined;
  const params = estObjet(o) && Array.isArray(o.parameters) ? (o.parameters as unknown[]) : [];
  for (const x of params) {
    if (estObjet(x) && x.in === 'query' && x.name === nom && estObjet(x.schema)) {
      const t = x.schema.type;
      return typeof t === 'string' ? t : null;
    }
  }
  return null;
}

export async function demarrerFauxServiceMemoire(
  correspondance: Json,
  contrats: Map<number, Json>,
  fabriquerModele: () => ModeleMemoire,
  periodeInitiale = 1,
): Promise<FauxService> {
  const routes = routesHttp(correspondance);
  const statuts = (estObjet(correspondance.statuts_http) ? correspondance.statuts_http : {}) as Record<string, number>;
  const absente = typeof correspondance.statut_route_absente === 'number' ? correspondance.statut_route_absente : 404;
  let modele = fabriquerModele();
  let n = periodeInitiale;

  const repondre = (res: http.ServerResponse, statut: number, corps: unknown): void => {
    const b = JSON.stringify(corps);
    res.writeHead(statut, { 'content-type': 'application/json', 'content-length': Buffer.byteLength(b) });
    res.end(b);
  };
  const statutDe = (reponse: Json, succes: number): number => {
    if (reponse.ok === true) return succes;
    const e = reponse.error;
    const code = typeof e === 'string' ? e : estObjet(e) && typeof e.code === 'string' ? e.code : 'INVALID_ARGUMENT';
    return statuts[code] ?? 500;
  };

  const serveur = http.createServer((req, res) => {
    const morceaux: Buffer[] = [];
    req.on('data', (c: Buffer) => morceaux.push(c));
    req.on('end', () => {
      try {
        const url = new URL(req.url ?? '/', 'http://faux');
        if (req.method === 'GET' && url.pathname === '/health') {
          repondre(res, 200, { ok: true });
          return;
        }
        const h = (nom: string): string | undefined => {
          const v = req.headers[nom.toLowerCase()];
          return Array.isArray(v) ? v[0] : v;
        };
        let route: Route | null = null;
        let params: Record<string, string> = {};
        for (const r of routes) {
          if (r.methode !== req.method || r.entre > n) continue;
          const p = correspondre(r.gabarit, url.pathname);
          if (p !== null) {
            route = r;
            params = p;
            break;
          }
        }
        if (route === null) {
          repondre(res, absente, { ok: false, error: 'ROUTE_ABSENTE' });
          return;
        }
        const version = h('X-Api-Version');
        let args: Json = {};
        if (SANS_CORPS.includes(route.methode)) {
          for (const [k, v] of url.searchParams) {
            const t = typeParametre(contrats.get(n), route.gabarit, route.methode, k);
            args[k] = (t === 'integer' || t === 'number') && /^-?\d+(\.\d+)?$/.test(v) ? Number(v) : v;
          }
        } else {
          const brut = Buffer.concat(morceaux).toString('utf8');
          const corps = brut.length > 0 ? (JSON.parse(brut) as unknown) : {};
          args = estObjet(corps) ? corps : {};
        }
        if (route.identifiant !== null) {
          const nom = n >= 24 && version === 'v2' ? route.identifiant.v2 : route.identifiant.v1;
          args = { [nom]: params[route.identifiant.parametre] ?? '', ...args };
        }
        const step: Json = { id: h('X-Correlation-Id') ?? '', period: `P${String(n)}`, at: h('X-Request-Time') ?? new Date().toISOString(), op: route.operation, args };
        const tenant = params.tenant;
        if (tenant !== undefined && tenant !== 'default') step.tenant = tenant;
        const acteur = h('X-Actor');
        if (acteur !== undefined) step.actor = acteur;
        if (version !== undefined) step.version = version;
        const reponse = modele.apply(step);
        repondre(res, statutDe(reponse, route.succes), reponse);
      } catch (e) {
        repondre(res, 500, { ok: false, error: 'FAUX_SERVICE', message: e instanceof Error ? e.message : String(e) });
      }
    });
  });
  await new Promise<void>((ok) => serveur.listen(0, '127.0.0.1', () => ok()));
  const adresse = serveur.address();
  const port = typeof adresse === 'object' && adresse !== null ? adresse.port : 0;
  return {
    url: `http://127.0.0.1:${String(port)}`,
    redemarrer: () => {
      modele = fabriquerModele();
    },
    deployer: (k: number) => {
      n = k;
    },
    arreter: () => new Promise<void>((ok) => serveur.close(() => ok())),
  };
}
