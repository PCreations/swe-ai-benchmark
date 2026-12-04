## Bug 1: Public contribution list filter dialog fails with an error
**Steps to reproduce**
1. Log in as `alice` (any user, or even anonymous).
2. Open http://indico-qa.test:18110/event/1/contributions/ (public contribution list; the event needs at least one contribution and a custom field, e.g. created by `manager`).
3. Click the filter (funnel) button at the top right of the list.

**Expected** The public list's filter dialog opens as before and offers no custom field filters ("The public (non-management) contribution list is not affected").
**Observed** An error dialog "Something went wrong – UndefinedError: 'contrib_fields' is undefined". GET /event/1/contributions/customize returns HTTP 500. The filter dialog is unusable.

## Bug 2: Chosen visible columns are ignored when the list is reloaded
**Steps to reproduce**
1. Log in as `manager`. In "Bench Conference 2027" create a single-choice contribution custom field (e.g. "QA done" with options Yes/No) and a few contributions with values.
2. Open Contributions (/event/1/manage/contributions/), click "Filters", hover the Track item and click its eye icon (hide Track), click the eye of the "QA done" field (show it), then click Apply.
3. The list shows the QA done column and no Track column. Reload the page (F5).

**Expected** The configuration (including visible columns) is remembered for the session (ticket: "The configuration is remembered for the manager's session").
**Observed** After reload the list shows the default columns again (Type, Session, Track; no QA done column), although the filter is still applied and the dialog's hidden "visible_items" still holds the chosen columns.

## Bug 3: Static URL does not include the chosen columns
**Steps to reproduce**
1. As `manager`, in the contribution management list, open "Filters", select an option of a single-choice custom field, hide Track and show a custom field column, click Apply.
2. Click the link button (generate static URL) and copy the URL (…/manage/contributions/?config=…).
3. Reset the configuration (default columns), then open the static URL.

**Expected** The static URL restores the filters and the visible columns ("included in the static URL of the list, like the existing filters").
**Observed** The filter is restored, but the columns are the defaults (Track shown, custom field column absent).

## Bug 4: Total count wrong when the list is loaded with a filter
**Steps to reproduce**
1. As `manager`, with 6 contributions, apply a filter on a custom field option matching 2 of them (e.g. "QA done" = Yes).
2. Reload the page, or open the static URL of that filter.

**Expected** The counter shows "2 / 6" (it does right after clicking Apply: "2 out of 6 displayed").
**Observed** After reload / via static URL the counter reads "2 / 2" (title "2 out of 2 displayed").
