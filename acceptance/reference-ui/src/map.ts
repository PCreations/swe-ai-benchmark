// Shape of the UI map served at /app/ui-map.json (packages/ui-oracle/src/ui-map.ts).
export interface Field {
  label: string
  arg: string
  type: 'text' | 'integer' | 'choice' | 'money' | 'rate'
  required: boolean
  options?: { value: string; label: string }[]
  inPath?: boolean
  hint?: string
}
export interface ResultField {
  label: string
  path: string
  format: string
  currency?: string
  currencyFrom?: string
}
export interface ResultTable {
  name: string
  path: string
  scalar: boolean
  columns: ResultField[]
  parent?: { path: string; key: string }
}
export interface Result {
  fields: ResultField[]
  tables: ResultTable[]
}
export interface Page {
  id: string
  title: string
  route: string
  access: { role: 'link' | 'tab'; name: string }[]
  target?: { arg: string; label: string; button: string; form: string; route: string }
  detail?: { op: string; region: string; result: Result }
}
export interface Operation {
  op: string
  page: string
  kind: 'detail' | 'form'
  http: { method: string; path: string; success: number }
  identifier?: { arg: string; param: string; from: 'target' | 'field' }
  form?: { name: string; steps: { fields: Field[]; next?: string }[]; submit: string }
  confirm?: { title: string; confirm: string; cancel: string }
  success?: string
  result: Result
  refreshesDetail: boolean
}
export interface View {
  version: 'v1' | 'v2' | null
  pages: Page[]
  operations: Operation[]
}
export interface Formats {
  instant: 'long' | 'short' | 'iso'
  money: 'symbol' | 'code'
  percent: 'fixed' | 'short'
  boolean: [string, string]
  nullText: string
  emptyList: string
}
export interface UiMap {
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
  views: View[]
}
/** Defects that can be injected to calibrate the oracle (none in normal service). */
export interface Settings {
  defects: string[]
}
