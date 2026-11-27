// Interface de référence : une application monopage entièrement pilotée par la
// carte d'interface de (période, révision). Routage par l'API History, contexte
// de session conservé (localStorage), vue de détail rafraîchie après mutation,
// dialogues de confirmation, validation des champs obligatoires.
import { createContext, useCallback, useContext, useEffect, useId, useMemo, useRef, useState, type FormEvent, type MouseEvent, type ReactNode } from 'react'

import type { Carte, Champ, Operation, Page, Reglages, Resultat, Tableau, Vue } from './carte'
import { afficher, lire, saisie, type Rendu } from './formats'

interface Contexte {
  tenant: string
  actor: string
  version: string
}
const CLE = 'reference-ui.contexte'

interface Monde {
  carte: Carte
  vue: Vue
  contexte: Contexte
  acteurEnvoye: () => string
  rendu: Rendu
  defaut: (nom: string) => boolean
  aller: (chemin: string) => void
}
const MondeCtx = createContext<Monde | null>(null)
const useMonde = (): Monde => useContext(MondeCtx) as Monde

function lireContexte(defauts: string[]): Contexte {
  const vide = { tenant: '', actor: '', version: 'v1' }
  if (defauts.includes('contexte-oublie')) return vide
  try {
    const brut = JSON.parse(localStorage.getItem(CLE) ?? 'null') as Partial<Contexte> | null
    return { ...vide, ...(brut ?? {}) }
  } catch {
    return vide
  }
}

export function App({ carte, reglages }: { carte: Carte; reglages: Reglages }) {
  const defauts = reglages.defauts
  const [contexte, setContexte] = useState<Contexte>(() => lireContexte(defauts))
  const [chemin, setChemin] = useState(() => window.location.pathname)
  const acteurInitial = useRef(contexte.actor)
  const contexteRef = useRef(contexte)
  contexteRef.current = contexte

  useEffect(() => {
    const surRetour = () => setChemin(window.location.pathname)
    window.addEventListener('popstate', surRetour)
    return () => window.removeEventListener('popstate', surRetour)
  }, [])

  const aller = useCallback((vers: string) => {
    if (window.location.pathname !== vers) window.history.pushState(null, '', vers)
    setChemin(vers)
  }, [])

  const changer = (partiel: Partial<Contexte>) => {
    const suivant = { ...contexte, ...partiel }
    setContexte(suivant)
    if (!defauts.includes('contexte-oublie')) localStorage.setItem(CLE, JSON.stringify(suivant))
    // Changer de version change le vocabulaire et les routes : retour à l'accueil.
    if (partiel.version !== undefined && partiel.version !== contexte.version) aller('/app/')
  }

  const vue = useMemo(() => carte.views.find((v) => v.version === contexte.version) ?? carte.views[0], [carte, contexte.version])
  const monde: Monde = {
    carte,
    vue,
    contexte,
    acteurEnvoye: () => (defauts.includes('acteur-fixe') ? acteurInitial.current : contexteRef.current.actor),
    rendu: { formats: carte.formats, enums: carte.enums, defauts },
    defaut: (nom) => defauts.includes(nom),
    aller,
  }

  // Résolution de la route : page, et identifiant de la ressource s'il y en a un.
  let page: Page | undefined
  let cible: string | null = null
  for (const p of vue.pages) {
    if (chemin === p.route || chemin === p.route + '/') page = p
    else if (p.target && chemin.startsWith(p.route + '/')) {
      page = p
      try {
        cible = decodeURIComponent(chemin.slice(p.route.length + 1))
      } catch {
        cible = null
      }
    }
  }
  const accueil = chemin === '/app/' || chemin === '/app'

  const lien = (vers: string, nom: string) => (
    <a
      href={vers}
      onClick={(e: MouseEvent) => {
        if (defauts.includes('rechargement')) return
        e.preventDefault()
        aller(vers)
      }}
    >
      {nom}
    </a>
  )
  // Navigation : un lien par page (à plat) ou par section (onglets).
  const entrees: { nom: string; route: string }[] = []
  for (const p of vue.pages) {
    const nom = p.access[0].name
    if (!entrees.some((e) => e.nom === nom)) entrees.push({ nom, route: p.route })
  }
  const onglets = page && page.access.length > 1 ? vue.pages.filter((p) => p.access[0].name === page!.access[0].name) : []

  return (
    <MondeCtx.Provider value={monde}>
      <header>
        <form aria-label={carte.context.name} onSubmit={(e) => e.preventDefault()}>
          {carte.context.tenant && (
            <label>
              {carte.context.tenant.label}
              <input type="text" value={contexte.tenant} onChange={(e) => changer({ tenant: e.target.value })} />
            </label>
          )}
          {carte.context.actor && (
            <label>
              {carte.context.actor.label}
              <input type="text" value={contexte.actor} onChange={(e) => changer({ actor: e.target.value })} />
            </label>
          )}
          {carte.context.version && (
            <label>
              {carte.context.version.label}
              <select value={contexte.version} onChange={(e) => changer({ version: e.target.value })}>
                {carte.context.version.options.map((o) => (
                  <option key={o} value={o}>
                    {o}
                  </option>
                ))}
              </select>
            </label>
          )}
        </form>
        <nav aria-label={carte.navigation.name}>
          {lien('/app/', carte.home.title)}
          {entrees.map((e) => (
            <span key={e.nom}> {lien(e.route, e.nom)}</span>
          ))}
        </nav>
      </header>
      <main>
        {onglets.length > 0 && (
          <div role="tablist" aria-label={carte.navigation.tabs ?? undefined}>
            {onglets.map((p) => (
              <button key={p.id} role="tab" type="button" aria-selected={p.id === page!.id} onClick={() => aller(p.route)}>
                {p.access[1].name}
              </button>
            ))}
          </div>
        )}
        {accueil ? (
          <h1>{carte.home.title}</h1>
        ) : page ? (
          <VuePage key={`${vue.version ?? ''}/${page.id}`} page={page} cible={cible} />
        ) : (
          <h1>{carte.notFound.title}</h1>
        )}
      </main>
    </MondeCtx.Provider>
  )
}

/* ─────────────────────────────────────────────────────────── appels */

interface Reponse {
  ok: boolean
  corps: Record<string, unknown> | null
  message: string
}

function useAppel() {
  const { carte, vue, contexte, acteurEnvoye } = useMonde()
  return useCallback(
    async (op: Operation, identifiant: string | null, args: Record<string, unknown>): Promise<Reponse> => {
      let chemin = op.http.path.replace('{tenant}', encodeURIComponent(contexte.tenant === '' ? 'default' : contexte.tenant))
      if (op.identifier) chemin = chemin.replace(`{${op.identifier.param}}`, encodeURIComponent(identifiant ?? ''))
      const enTetes: Record<string, string> = {}
      const acteur = acteurEnvoye()
      if (carte.context.actor && acteur !== '') enTetes['X-Actor'] = acteur
      if (vue.version !== null) enTetes['X-Api-Version'] = vue.version
      const sansCorps = op.http.method === 'GET' || op.http.method === 'DELETE'
      let url = chemin
      let body: string | undefined
      if (sansCorps) {
        const q = new URLSearchParams()
        for (const [k, v] of Object.entries(args)) q.append(k, String(v))
        if ([...q].length > 0) url += `?${q.toString()}`
      } else {
        enTetes['Content-Type'] = 'application/json'
        body = JSON.stringify(args)
      }
      try {
        const r = await fetch(url, { method: op.http.method, headers: enTetes, body })
        const corps = (await r.json()) as Record<string, unknown>
        if (corps && corps.ok === true) return { ok: true, corps, message: '' }
        const e = corps?.error
        const code = typeof e === 'string' ? e : e && typeof e === 'object' ? String((e as { code?: unknown }).code) : ''
        return { ok: false, corps, message: carte.errors[code] ?? carte.errorUnknown }
      } catch {
        return { ok: false, corps: null, message: carte.errorUnknown }
      }
    },
    [carte, vue, contexte.tenant, acteurEnvoye],
  )
}

/* ─────────────────────────────────────────────────────────── page */

type Issue = { genre: 'succes'; op: Operation; corps: Record<string, unknown> } | { genre: 'refus'; message: string } | null
type Fiche = { etat: 'vide' } | { etat: 'attente' } | { etat: 'ok'; corps: Record<string, unknown> } | { etat: 'refus'; message: string }

function VuePage({ page, cible }: { page: Page; cible: string | null }) {
  const { carte, vue, aller, defaut } = useMonde()
  const appel = useAppel()
  const operations = vue.operations.filter((o) => o.page === page.id)
  const opDetail = operations.find((o) => o.kind === 'detail')
  const [issue, setIssue] = useState<Issue>(null)
  const [fiche, setFiche] = useState<Fiche>({ etat: 'vide' })
  const [tour, setTour] = useState(0)
  const [recherche, setRecherche] = useState(cible ?? '')
  const dernier = useRef(0)
  const lienProfondCasse = useRef(defaut('lien-profond') && cible !== null)

  useEffect(() => {
    if (lienProfondCasse.current) {
      lienProfondCasse.current = false
      window.history.replaceState(null, '', page.route)
      aller(page.route)
    }
  }, [aller, page.route])

  // Chargement de la fiche : à chaque sélection, et à chaque demande de rafraîchissement.
  useEffect(() => {
    if (!opDetail || cible === null || lienProfondCasse.current) {
      setFiche({ etat: 'vide' })
      return
    }
    const rang = ++dernier.current
    void appel(opDetail, cible, {}).then((r) => {
      if (rang !== dernier.current) return
      setFiche(r.ok && r.corps ? { etat: 'ok', corps: r.corps } : { etat: 'refus', message: r.message })
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cible, tour, opDetail?.op])

  const choisir = (e: FormEvent) => {
    e.preventDefault()
    if (!page.target || recherche === '') return
    setIssue(null)
    setFiche({ etat: 'attente' })
    aller(page.target.route.replace(`{${page.target.arg}}`, encodeURIComponent(recherche)))
    setTour((t) => t + 1)
  }

  return (
    <>
      <h1>{page.title}</h1>
      {page.target && (
        <form aria-label={page.target.form} onSubmit={choisir}>
          <label>
            {page.target.label}
            <input type="text" value={recherche} onChange={(e) => setRecherche(e.target.value)} />
          </label>
          <button type="submit" disabled={recherche === '' && !defaut('bouton-actif')}>
            {page.target.button}
          </button>
        </form>
      )}
      {page.detail && (
        <section aria-label={page.detail.region}>
          {fiche.etat === 'ok' && <VueResultat resultat={page.detail.result} corps={fiche.corps} />}
          {fiche.etat === 'refus' && (
            <p role="alert" aria-label={carte.outcome.detailAlert}>
              {fiche.message}
            </p>
          )}
        </section>
      )}
      {operations
        .filter((o) => o.kind === 'form')
        .map((o) => (
          <Formulaire
            key={o.op}
            op={o}
            cible={cible}
            surDepart={() => setIssue(null)}
            surIssue={(i) => {
              setIssue(defaut('erreur-muette') && i?.genre === 'refus' ? null : i)
              if (i?.genre === 'succes' && o.refreshesDetail && !defaut('detail-perime')) setTour((t) => t + 1)
            }}
          />
        ))}
      {issue?.genre === 'succes' && (
        <section role="status" aria-label={carte.outcome.status}>
          <h2>{issue.op.success}</h2>
          <VueResultat resultat={issue.op.result} corps={issue.corps} />
        </section>
      )}
      {issue?.genre === 'refus' && (
        <p role="alert" aria-label={carte.outcome.alert}>
          {issue.message}
        </p>
      )}
    </>
  )
}

/* ─────────────────────────────────────────────────────────── formulaire */

function Formulaire({ op, cible, surDepart, surIssue }: { op: Operation; cible: string | null; surDepart: () => void; surIssue: (i: Issue) => void }) {
  const { defaut } = useMonde()
  const appel = useAppel()
  const forme = op.form!
  const [valeurs, setValeurs] = useState<Record<string, string>>({})
  const [etape, setEtape] = useState(0)
  const [dialogue, setDialogue] = useState(false)
  const [envoi, setEnvoi] = useState(false)
  const titre = useId()
  const pas = forme.steps[etape]

  const complet = (champs: Champ[]) => champs.every((c) => {
    const texte = valeurs[c.arg] ?? ''
    if (texte === '') return !c.required
    return saisie(texte, c.type) !== null
  })
  const cibleRequise = op.identifier?.from === 'cible'
  const pret = defaut('bouton-actif') || (complet(pas.fields) && (!cibleRequise || cible !== null))

  const envoyer = async () => {
    const args: Record<string, unknown> = {}
    let identifiant = cibleRequise ? cible : null
    for (const s of forme.steps) {
      for (const c of s.fields) {
        const v = saisie(valeurs[c.arg] ?? '', c.type)
        if (v === undefined || v === null) continue
        if (c.inPath) identifiant = String(v)
        else args[c.arg] = v
      }
    }
    surDepart()
    setEnvoi(true)
    const r = await appel(op, identifiant, args)
    setEnvoi(false)
    setEtape(0)
    surIssue(r.ok && r.corps ? { genre: 'succes', op, corps: r.corps } : { genre: 'refus', message: r.message })
  }

  const soumettre = (e: FormEvent) => {
    e.preventDefault()
    if (!pret || envoi) return
    if (pas.next) {
      setEtape(etape + 1)
      return
    }
    if (op.confirm && !defaut('sans-confirmation')) setDialogue(true)
    else void envoyer()
  }

  return (
    <>
      <form aria-label={forme.name} onSubmit={soumettre}>
        <h2>{forme.name}</h2>
        {pas.fields.map((c) => (
          <ChampSaisie key={c.arg} champ={c} valeur={valeurs[c.arg] ?? ''} surChange={(v) => setValeurs((x) => ({ ...x, [c.arg]: v }))} />
        ))}
        <button type="submit" disabled={!pret || envoi}>
          {pas.next ?? forme.submit}
        </button>
      </form>
      {dialogue && op.confirm && (
        <div role="dialog" aria-modal="true" aria-labelledby={titre}>
          <h2 id={titre}>{op.confirm.title}</h2>
          <button
            type="button"
            onClick={() => {
              setDialogue(false)
              void envoyer()
            }}
          >
            {op.confirm.confirm}
          </button>
          <button type="button" onClick={() => setDialogue(false)}>
            {op.confirm.cancel}
          </button>
        </div>
      )}
    </>
  )
}

function ChampSaisie({ champ, valeur, surChange }: { champ: Champ; valeur: string; surChange: (v: string) => void }) {
  const id = useId()
  const aide = useId()
  return (
    <p>
      <label htmlFor={id}>{champ.label}</label>
      {champ.type === 'choix' ? (
        <select id={id} value={valeur} onChange={(e) => surChange(e.target.value)}>
          <option value=""></option>
          {(champ.options ?? []).map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
      ) : (
        <input
          id={id}
          type={champ.type === 'entier' ? 'number' : 'text'}
          step={champ.type === 'entier' ? 1 : undefined}
          value={valeur}
          aria-describedby={champ.hint ? aide : undefined}
          onChange={(e) => surChange(e.target.value)}
        />
      )}
      {champ.hint && <small id={aide}> {champ.hint}</small>}
    </p>
  )
}

/* ─────────────────────────────────────────────────────────── résultat */

function VueResultat({ resultat, corps }: { resultat: Resultat; corps: Record<string, unknown> }) {
  const { rendu } = useMonde()
  const champs = resultat.fields.filter((c) => lire(corps, c.path) !== undefined)
  const tableaux: ReactNode[] = []
  for (const t of resultat.tables) {
    if (t.parent) {
      const parents = lire(corps, t.parent.path)
      if (!Array.isArray(parents)) continue
      for (const p of parents as Record<string, unknown>[]) {
        const lignes = lire(p, t.path)
        if (Array.isArray(lignes)) tableaux.push(<VueTableau key={`${t.name}/${String(p[t.parent.key])}`} t={t} nom={t.name.replace('{clé}', String(p[t.parent.key]))} lignes={lignes} />)
      }
    } else {
      const lignes = lire(corps, t.path)
      if (Array.isArray(lignes)) tableaux.push(<VueTableau key={`${t.name}/${t.path}`} t={t} nom={t.name} lignes={lignes} />)
    }
  }
  return (
    <>
      <dl>
        {champs.map((c) => {
          const parent = c.path.includes('.') ? lire(corps, c.path.slice(0, c.path.lastIndexOf('.'))) : corps
          const voisin = c.currencyFrom ? { ...c, currencyFrom: c.currencyFrom } : c
          return (
            <div key={c.path}>
              <dt>{c.label}</dt>
              <dd>{afficher(lire(corps, c.path), voisin, parent, rendu)}</dd>
            </div>
          )
        })}
      </dl>
      {tableaux}
    </>
  )
}

function VueTableau({ t, nom, lignes }: { t: Tableau; nom: string; lignes: unknown[] }) {
  const { rendu } = useMonde()
  return (
    <table aria-label={nom}>
      <thead>
        <tr>
          {t.columns.map((c) => (
            <th key={c.label} scope="col">
              {c.label}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {lignes.map((l, i) => (
          <tr key={i}>
            {t.columns.map((c) => (
              <td key={c.label}>{afficher(t.scalar ? l : lire(l, c.path), c, l, rendu)}</td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  )
}
