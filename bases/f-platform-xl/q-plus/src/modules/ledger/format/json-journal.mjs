/**
 * JSON rendering of the journal (§4.15 `json`): compact text, keys in a fixed order, strings
 * escaping only `"` and `\`.
 */

/**
 * JSON string literal escaping `\` and `"` only (texts hold no control character, §2.3).
 * @param {string} text
 * @returns {string}
 */
export function journalJsonString(text) {
  return `"${text.replaceAll('\\', '\\\\').replaceAll('"', '\\"')}"`;
}

/**
 * Nullable string literal.
 * @param {string|null} text
 * @returns {string}
 */
export function journalJsonNullable(text) {
  return text === null ? 'null' : journalJsonString(text);
}

/**
 * Compact object from ordered `[key, renderedValue]` pairs.
 * @param {Array<[string, string]>} pairs
 * @returns {string}
 */
export function journalJsonObject(pairs) {
  return `{${pairs.map(([key, value]) => `${journalJsonString(key)}:${value}`).join(',')}}`;
}

/**
 * @param {string[]} items rendered values
 * @returns {string}
 */
export function journalJsonList(items) {
  return `[${items.join(',')}]`;
}

/**
 * @param {LineRecord} line
 * @param {number} index
 * @returns {string}
 */
export function journalJsonLine(line, index) {
  return journalJsonObject([
    ['line', String(index + 1)],
    ['account', journalJsonString(line.account)],
    ['side', journalJsonString(line.side)],
    ['amount', String(line.amount)],
    ['label', journalJsonString(line.label)],
  ]);
}

/**
 * @param {EntryRecord} entry
 * @returns {string}
 */
export function journalJsonEntry(entry) {
  return journalJsonObject([
    ['number', String(entry.number)],
    ['date', journalJsonString(entry.date)],
    ['entry_id', journalJsonString(entry.entry_id)],
    ['memo', journalJsonString(entry.memo)],
    ['reverses', journalJsonNullable(entry.reverses)],
    ['lines', journalJsonList(entry.lines.map((line, index) => journalJsonLine(line, index)))],
  ]);
}

/**
 * Whole JSON content.
 * @param {JournalSelection} selection
 * @returns {string}
 */
export function renderJsonJournal(selection) {
  const totals = journalJsonObject([
    ['entries', String(selection.entryCount)],
    ['lines', String(selection.lineCount)],
    ['debit', String(selection.debitTotal)],
    ['credit', String(selection.creditTotal)],
  ]);
  return journalJsonObject([
    ['org', journalJsonString(selection.org)],
    ['from', journalJsonString(selection.from)],
    ['to', journalJsonString(selection.to)],
    ['entries', journalJsonList(selection.entries.map((entry) => journalJsonEntry(entry)))],
    ['totals', totals],
  ]);
}
