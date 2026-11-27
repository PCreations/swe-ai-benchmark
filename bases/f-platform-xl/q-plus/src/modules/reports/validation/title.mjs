/** Title normalization of a definition (doc §4.4). */

const TITLE_MAX_LENGTH = 80;
const WHITESPACE_RUN = /[\t\n\r ]+/g;
const FORBIDDEN_CONTROL = /[\u0000-\u001f\u007f]/;

/**
 * Normalizes a raw title: NFC, whitespace runs collapsed to one space,
 * trimmed. Returns null when the result is not acceptable (control
 * character left, or length outside 1–80 code points).
 */
export function normalizeTitle(raw) {
  const collapsed = raw.normalize('NFC').replace(WHITESPACE_RUN, ' ');
  const trimmed = collapsed.replace(/^ /, '').replace(/ $/, '');
  if (FORBIDDEN_CONTROL.test(trimmed)) return null;
  const length = Array.from(trimmed).length;
  if (length < 1 || length > TITLE_MAX_LENGTH) return null;
  return trimmed;
}
