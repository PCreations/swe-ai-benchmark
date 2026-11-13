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
 *      la traduction (routes, en-tetes, parametres, codes HTTP) et la
 *      comparaison de la suite sont saines ;
 *   2. un redemarrage lui fait perdre son etat, et le rejeu diverge : le
 *      controle de persistance de A2 mord sur un service qui ne persiste pas.
 *
 * Il decode une requete selon `correspondance.json` (conventions) : route
 * ACTIVE a la periode de X-Bench-Period, sinon 400 INVALID_ARGUMENT ; arguments
 * GET par parametres de requete (types des contrats de periode), POST/PUT par
 * corps JSON ; reponse = la reponse F-PLATFORM, code HTTP par la table.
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
  arreter(): Promise<void>;
}

interface Route {
  operation: string;
  methode: string;
  chemin: string;
  succes: number;
  entre: number;
}

const estObjet = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v);
const numero = (p: string): number => Number(p.replace(/^P/, ''));

function routesHttp(correspondance: Json): Route[] {
  const ops = Array.isArray(correspondance.operations) ? (correspondance.operations as Json[]) : [];
  return ops
    .filter((o) => o.transport === 'http')
    .map((o) => ({
      operation: String(o.operation),
      methode: String(o.methode),
      chemin: String(o.chemin),
      succes: Number(o.succes),
      entre: numero(String(o.entre)),
    }));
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
): Promise<FauxService> {
  const routes = routesHttp(correspondance);
  const statuts = (estObjet(correspondance.statuts_http) ? correspondance.statuts_http : {}) as Record<string, number>;
  let modele = fabriquerModele();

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
        const h = (n: string): string | undefined => {
          const v = req.headers[n.toLowerCase()];
          return Array.isArray(v) ? v[0] : v;
        };
        const periode = h('X-Bench-Period') ?? '';
        const n = numero(periode);
        let route: Route | null = null;
        let params: Record<string, string> = {};
        for (const r of routes) {
          if (r.methode !== req.method || r.entre > n) continue;
          const p = correspondre(r.chemin, url.pathname);
          if (p !== null) {
            route = r;
            params = p;
            break;
          }
        }
        if (route === null) {
          repondre(res, statuts.INVALID_ARGUMENT ?? 400, { ok: false, error: 'INVALID_ARGUMENT' });
          return;
        }
        let args: Json = {};
        if (route.methode === 'GET') {
          for (const [k, v] of url.searchParams) {
            const t = typeParametre(contrats.get(n), route.chemin, route.methode, k);
            args[k] = (t === 'integer' || t === 'number') && /^-?\d+(\.\d+)?$/.test(v) ? Number(v) : v;
          }
        } else {
          const brut = Buffer.concat(morceaux).toString('utf8');
          const corps = brut.length > 0 ? (JSON.parse(brut) as unknown) : {};
          args = estObjet(corps) ? corps : {};
        }
        const step: Json = { id: h('X-Correlation-Id') ?? '', period: periode, at: h('X-Bench-At') ?? '', op: route.operation, args };
        const tenant = params.tenant;
        if (tenant !== undefined && tenant !== 'default') step.tenant = tenant;
        const acteur = h('X-Actor');
        if (acteur !== undefined) step.actor = acteur;
        const version = h('X-Api-Version');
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
    arreter: () => new Promise<void>((ok) => serveur.close(() => ok())),
  };
}
