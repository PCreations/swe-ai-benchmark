import { failOutOfRange } from '../shared/reports-error.mjs';

/** Row-rank cursors `r:<n>` of the reports (doc §2.7). */

/** Offset designated by a cursor (0 without cursor). */
export function reportCursorOffset(cursor) {
  return cursor === null ? 0 : Number(cursor.slice(2));
}

/** Formats the cursor of a row rank. */
export function formatReportCursor(offset) {
  return `r:${offset}`;
}

/** Step 5 of §2.9: a cursor beyond row_count is OUT_OF_RANGE. */
export function requireCursorWithinRows(cursor, rowCount) {
  if (reportCursorOffset(cursor) > rowCount) failOutOfRange();
}

/**
 * The page of rows and the next cursor.
 * @template T
 * @param {T[]} rows every row of the report
 * @returns {{ page: T[], nextCursor: string | null }}
 */
export function sliceReportPage(rows, cursor, limit) {
  const offset = reportCursorOffset(cursor);
  const end = offset + limit;
  return {
    page: rows.slice(offset, end),
    nextCursor: end < rows.length ? formatReportCursor(end) : null,
  };
}
