## Bug 1: Invalid `priority` value is accepted and silently removes the mark
**Steps to reproduce**
1. As `manager`, set the form "Participants" (event 1) to a capacity of 1 with the waiting list enabled. Register alice, bob and carol in that order, so that bob and carol are on the waiting list.
2. As `manager`, open bob's registration details page and click "Give priority". The page shows "Priority: yes".
3. While logged in as `manager`, send `POST /event/1/manage/registration/1/registrations/<bob's id>/waitlist/priority` with the form field `priority=x`. Use a CSRF token taken from any event page.
4. Reload bob's registration details page.

**Expected**
The ticket defines `priority` as `1` (mark) or `0` (remove). A value other than these two should be refused, and nothing should change.

**Observed**
The endpoint answers HTTP 200 with `"success": true`. Bob's priority is removed ("Priority: no"), and the log records the removal.
