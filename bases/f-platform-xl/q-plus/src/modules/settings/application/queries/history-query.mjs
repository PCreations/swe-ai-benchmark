import { assertShape } from '../../validation/shape-validator.mjs';
import { HISTORY_SCHEMA } from '../../validation/schemas/history-schema.mjs';
import {
  historyFilterFrom, entryMatchesFilter, entryBeforeCursor,
} from '../../domain/history/history-filter.mjs';
import { okResponse } from '../../format/responses.mjs';
import { toHistoryEntryView } from '../../format/history-view.mjs';
import { paginateByKey } from '../keyset-pagination.mjs';

/**
 * `settings.history` (§7.10): filtered history, most recent first, with a
 * decimal `seq` cursor (entries strictly older than the cursor).
 *
 * @param {SettingsContext} context
 * @param {unknown} rawArgs
 * @returns {Record<string, unknown>}
 */
export function queryHistory(context, rawArgs) {
  const args = assertShape(rawArgs, HISTORY_SCHEMA);
  const state = context.repository.load(args.org);
  const filter = historyFilterFrom(args);
  const cursorSeq = args.cursor === undefined ? undefined : Number(args.cursor);
  const matching = state.history
    .filter((entry) => entryBeforeCursor(entry, cursorSeq) && entryMatchesFilter(entry, filter))
    .reverse();
  const { page, nextCursor } = paginateByKey(matching, args.limit, (entry) => String(entry.seq));
  return okResponse({ entries: page.map(toHistoryEntryView), next_cursor: nextCursor });
}
