## Bug 1: Filter dialog of the public contribution list fails with a server error
**Steps to reproduce**
1. Log in as `alice` (password `qa-password-123`).
2. Open http://indico-qa.test:18100/event/1/contributions/ (the public "Contribution List").
3. Click the filter button (the one that opens "Contribution list configuration"), or open http://indico-qa.test:18100/event/1/contributions/customize with an `X-Requested-With: XMLHttpRequest` header.

**Expected**
The public list's configuration dialog opens as before. It must not offer custom field filters, and the public list is otherwise unaffected (ticket: "The public (non-management) contribution list is not affected").

**Observed**
The request returns HTTP 500 with the message "TypeError: Object of type StrictUndefined is not JSON serializable", so the dialog cannot be opened. This also happens when logged in as `admin`. (A POST to the same URL still returns the list, ignoring custom field filters.)
