// Mechanical fidelity check of a translation: everything in a clause that is NOT prose must survive translation
// unchanged. For a French text and its English translation, this module extracts the language-independent content
// (numbers, comparison and arithmetic operators, function names, error codes, snake_case identifiers, clause /
// period / question references, quoted literals) and reports every difference. It cannot judge the prose itself:
// it catches a dropped or altered quantity, threshold, code or field name, not a mistranslated sentence.
//
// The only normalisations applied before comparing are the deliberate, documented conventions of the translation:
//   - French date placeholders AAAA / JJ become YYYY / DD;
//   - the placeholders <identifiant> and <pseudonyme> become <identifier> and <pseudonym>;
//   - thousands separators (French space, English comma) are removed, and a decimal comma equals a decimal point;
//   - French dates DD/MM/YYYY are written YYYY-MM-DD;
//   - number words (deux / two ... douze / twelve, sixième / sixth) count as numbers.

export interface FidelityDifference {
  readonly category: string
  readonly token: string
  readonly french: number
  readonly english: number
}

const stripAccents = (s: string): string => s.normalize('NFD').replace(/[̀-ͯ]/gu, '')

function normaliseFrench(text: string): string {
  return stripAccents(text)
    .replace(/AAAA/gu, 'YYYY')
    .replace(/JJ/gu, 'DD')
    .replace(/<identifiant>/gu, '<identifier>')
    .replace(/<pseudonyme>/gu, '<pseudonym>')
    .replace(/\b(\d{2})\/(\d{2})\/(\d{4})\b/gu, '$3-$2-$1')
    .replace(/(?<![\d.,])(\d{1,3})((?: \d{3})+)(?!\d)/gu, (_m, a: string, b: string) => a + b.replace(/ /gu, ''))
    .replace(/×/gu, 'x')
}

function normaliseEnglish(text: string): string {
  return stripAccents(text)
    .replace(/(?<![\d.,])(\d{1,3})((?:,\d{3})+)(?!\d)/gu, (_m, a: string, b: string) => a + b.replace(/,/gu, ''))
    .replace(/×/gu, 'x')
}

const FRENCH_NUMBER_WORDS: Readonly<Record<string, string>> = { deux: '2', trois: '3', quatre: '4', cinq: '5', six: '6', sept: '7', huit: '8', neuf: '9', dix: '10', douze: '12', sixieme: '6th' }
const ENGLISH_NUMBER_WORDS: Readonly<Record<string, string>> = { two: '2', three: '3', four: '4', five: '5', six: '6', seven: '7', eight: '8', nine: '9', ten: '10', twelve: '12', sixth: '6th' }

type Bag = Map<string, number>
const bag = (tokens: Iterable<string>): Bag => {
  const b: Bag = new Map()
  for (const t of tokens) b.set(t, (b.get(t) ?? 0) + 1)
  return b
}
const matches = (text: string, re: RegExp, group = 0): string[] => [...text.matchAll(re)].map((m) => m[group] as string)

/** Single-word error codes (the multi-word ones are caught by their underscore). */
const SINGLE_WORD_CODES = ['FULL', 'SUSPENDED', 'FORBIDDEN']

/**
 * Identifiers of the contract that are single lowercase words. Many are also ordinary English words, so the
 * translation may legitimately use them more often than the French text does; it must never use them less.
 */
export const SOFT_IDENTIFIERS: readonly string[] = [
  'accepted', 'actor', 'adjusted', 'admin', 'adjustment', 'args', 'assignments', 'at', 'available', 'booked', 'bumped', 'cancel', 'cancelled', 'capacity',
  'charge', 'closed', 'closing', 'code', 'compensation', 'confirmed', 'currency', 'date', 'duplicates', 'error', 'exchanged', 'expired', 'expiry', 'fee',
  'from', 'gold', 'index', 'invoices', 'kind', 'lines', 'lots', 'member', 'month', 'none', 'numbered', 'ok', 'opening', 'origin', 'page', 'pages', 'position',
  'promoted', 'quantity', 'reason', 'refund', 'rejected', 'renamed', 'reserve', 'role', 'rows', 'seats', 'silver', 'sort', 'staff', 'status', 'tenant',
  'tier', 'timezone', 'to', 'total', 'transfers', 'type', 'version', 'waiting', 'weekday',
]

function strictTokens(text: string, numberWords: Readonly<Record<string, string>>): Map<string, Bag> {
  const out = new Map<string, Bag>()
  out.set('number', bag([...matches(text, /\d+/gu), ...matches(text.toLowerCase(), /[a-z]+/gu).flatMap((w) => (numberWords[w] !== undefined ? [`word:${numberWords[w]}`] : []))]))
  out.set('operator', bag(matches(text, /<->|->|\+=|>=|<=|[<>=+/]| - | x /gu).map((t) => t.trim())))
  out.set('function', bag(matches(text, /\b(floor|ceil|max|min)\(/gu, 1)))
  out.set('error code', bag([...matches(text, /\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b/gu), ...matches(text, new RegExp(`\\b(?:${SINGLE_WORD_CODES.join('|')})\\b`, 'gu'))]))
  out.set('identifier', bag(matches(text, /\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b/gu)))
  out.set('clause reference', bag(matches(text, /\bP\d+\.[RF]\d+\b/gu)))
  out.set('period reference', bag(matches(text, /\bP\d+\b(?!\.[RF]\d)/gu)))
  out.set('question reference', bag(matches(text, /\b(?:Q\d+|N-\d+|T70-\d+|T\d+|BUG-P\d+)\b/gu)))
  out.set('quoted literal', bag(matches(text, /(?<![A-Za-z0-9])'([^'\s]+)'(?![A-Za-z0-9])/gu, 1)))
  out.set('bracket', bag(matches(text, /[{}[\]()]/gu)))
  return out
}

/** Differences between the language-independent content of a French text and of its English translation. */
export function compareInvariants(french: string, english: string): FidelityDifference[] {
  const fr = normaliseFrench(french)
  const en = normaliseEnglish(english)
  const a = strictTokens(fr, FRENCH_NUMBER_WORDS)
  const b = strictTokens(en, ENGLISH_NUMBER_WORDS)
  const out: FidelityDifference[] = []
  for (const [category, fb] of a) {
    const eb = b.get(category) ?? new Map<string, number>()
    for (const token of new Set([...fb.keys(), ...eb.keys()])) {
      const x = fb.get(token) ?? 0
      const y = eb.get(token) ?? 0
      if (x !== y) out.push({ category, token, french: x, english: y })
    }
  }
  const words = (t: string): Bag => bag(matches(t, /(?<![A-Za-z0-9_-])[a-z]+(?![A-Za-z0-9_-])/gu))
  const fw = words(fr)
  const ew = words(en)
  for (const token of SOFT_IDENTIFIERS) {
    const x = fw.get(token) ?? 0
    const y = ew.get(token) ?? 0
    if (y < x) out.push({ category: 'single-word identifier (lost)', token, french: x, english: y })
  }
  return out
}
