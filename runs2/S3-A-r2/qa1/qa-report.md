## Bug 1: No way to force a promotion from the registration details page
**Steps to reproduce**
1. Log in as `manager`. Edit the form "Participants" of "Bench Conference 2027" (event 1, form 1): enable "Limit registrations" with capacity 2 and enable "Waiting list". Save.
2. Register `alice`, `bob` and `carol` through the public form (the first two get "Completed", carol goes on the waiting list).
3. Open Manage > Registration > Participants > List of registrations, then open Carol Petit's registration (details page).
4. Click the "Promote" button and confirm with "OK".

**Expected**
The ticket says that when the form is full the promotion is refused with a "no free seat" message "unless the manager explicitly chooses to force it". The manager should be able to choose to force the promotion from the details page, where the actions are offered.

**Observed**
The confirmation dialog only says "Are you sure that you want to promote this registration? This will trigger a notification email." and offers only OK/Cancel. There is no "force" choice anywhere on the page. Confirming gives the error "There is no free seat: the registration form is full." The promotion can only be forced by sending `force=1` directly to the HTTP endpoint (which works there). A manager using the pages cannot do it.
