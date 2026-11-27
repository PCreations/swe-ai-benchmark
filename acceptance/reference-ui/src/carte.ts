// Forme de la carte d'interface servie par /app/ui-map.json (packages/ui-oracle/src/ui-map.ts).
export interface Champ {
  label: string
  arg: string
  type: 'texte' | 'entier' | 'choix' | 'montant' | 'taux'
  required: boolean
  options?: { value: string; label: string }[]
  inPath?: boolean
  hint?: string
}
export interface ChampResultat {
  label: string
  path: string
  format: string
  currency?: string
  currencyFrom?: string
}
export interface Tableau {
  name: string
  path: string
  scalar: boolean
  columns: ChampResultat[]
  parent?: { path: string; key: string }
}
export interface Resultat {
  fields: ChampResultat[]
  tables: Tableau[]
}
export interface Page {
  id: string
  title: string
  route: string
  access: { role: 'link' | 'tab'; name: string }[]
  target?: { arg: string; label: string; button: string; form: string; route: string }
  detail?: { op: string; region: string; result: Resultat }
}
export interface Operation {
  op: string
  page: string
  kind: 'detail' | 'form'
  http: { method: string; path: string; success: number }
  identifier?: { arg: string; param: string; from: 'cible' | 'champ' }
  form?: { name: string; steps: { fields: Champ[]; next?: string }[]; submit: string }
  confirm?: { title: string; confirm: string; cancel: string }
  success?: string
  result: Resultat
  refreshesDetail: boolean
}
export interface Vue {
  version: 'v1' | 'v2' | null
  pages: Page[]
  operations: Operation[]
}
export interface Formats {
  instant: 'long' | 'court' | 'iso'
  montant: 'symbole' | 'code'
  pourcent: 'fixe' | 'court'
  booleen: [string, string]
  nul: string
  vide: string
}
export interface Carte {
  period: number
  revision: number
  home: { title: string }
  notFound: { title: string }
  navigation: { name: string; tabs: string | null }
  context: { name: string; tenant?: { label: string }; actor?: { label: string }; version?: { label: string; options: string[] } }
  outcome: { status: string; alert: string; detailAlert: string }
  formats: Formats
  enums: Record<string, Record<string, string>>
  errors: Record<string, string>
  errorUnknown: string
  views: Vue[]
}
/** Défauts injectables pour la calibration de l'oracle (aucun en service normal). */
export interface Reglages {
  defauts: string[]
}
