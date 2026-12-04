## Bug 1: Room search filter shows no error when the date range contains none of the selected weekdays
**Steps to reproduce**
1. Log in as `alice` (qa-password-123) and open `http://indico-qa.test:18110/rooms/book?recurrence=every&number=1&interval=week&sd=2026-12-07&ed=2026-12-09&st=09%3A00&et=10%3A00` (weekly search, Mon 7 Dec – Wed 9 Dec, with at least one room defined).
2. Click the "Weekly" button in the filter bar to open the repetition dropdown.
3. Click "Sa" to select it and click "Mo" to deselect it, so that only Saturday is selected.
4. Click "Apply".

**Expected**
The search is refused with an error message saying that the date range does not include any of the selected weekdays (ticket: "the search, the booking and the edit are refused with an error message saying that the date range does not include any of the selected weekdays").

**Observed**
The page shows no error message. The result list and the Available/Unavailable counters stay as they were for the previous (Monday-only) search. The search request itself returns HTTP 418 with the message "The selected date range does not include any of the selected weekdays." but the user never sees it.

## Bug 2: Selected weekdays are not kept in the room search page URL and are lost on reload; they are not shown in the filter bar
**Steps to reproduce**
1. Log in as `alice` and open `http://indico-qa.test:18110/rooms/`.
2. Choose "Recurring booking" (Every 1 Week), select the weekdays "We" and "Fr" in the weekday picker, then click "Search".
3. Look at the filter bar and the page address.
4. Reload the page.
5. Click the "Weekly" button in the filter bar.

**Expected**
The weekdays chosen in the form stay part of the search (the ticket says the weekday choice applies to the booking form and to the room search filters, and availability must be computed for those weekdays).

**Observed**
- The filter bar only says "Weekly" and the date range, with no weekdays. The address is `.../rooms/book?recurrence=every&number=1&interval=week&sd=...&ed=...&st=...&et=...`, without any weekday information.
- After the reload, the search requests are sent without any `recurrence_weekdays`, so the results are computed for the start-date weekday only, and the picker in the filter dropdown shows only the start-date weekday selected. The user's choice is silently lost.
