## Bug 1: "Moved to the waiting list" email gives a wrong waiting-list position
**Steps to reproduce** (from the seeded state)
1. As manager, edit form "Participants" (id 1): enable "Limit registrations" with capacity 2, enable "Waiting list", disable CAPTCHA, save.
2. Register 4 people (g1..g4@example.org) from the public form, so that 1 and 2 are completed and 3 and 4 are on the waiting list. Then edit the form and raise the capacity to 3 (the person in position 1 is promoted automatically). Register one more person so that there are two people on the waiting list (positions 1 and 2), and the form is full.
2b. (Simplified: any state where the form is full, with at least one person on the waiting list, and a completed registration X exists.)
3. As manager, move the completed registration X to the waiting list (POST `.../registrations/<X>/waitlist/demote`, or "Move to waiting list" button on its details page).
4. Open the email sent to X and the details page of X.
**Expected** The email tells the person their real position on the waiting list; the ticket says a moved registration is placed at the end and positions are consecutive. After the freed seat goes to the head, X is at the end of the remaining list.
**Observed** With two people waiting (positions 1, 2) the email to X says "Your position on the waiting list is 3", but after the head was promoted into the freed seat, X's details page says position 2 (one person waiting ahead of X). Email and page disagree.

## Notes (not bugs)
Checked and working: list filter "On waiting list"; promote refusal "There is no free seat" (HTTP 400, nothing changes); force promote succeeds and exceeds capacity; out-of-order promotion renumbers positions; demote puts the registration last and promotes the head with email; pending state on moderated form; refusals for promoting a non-waiting registration and demoting waiting/withdrawn/rejected ones; 403 for regular users; emails and event log entries. Not tested: paid / awaiting-payment cases (payment feature is not enabled, so no fee can be set), and promotion with a free seat while several people wait (such a state could not be created).
