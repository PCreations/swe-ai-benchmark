## Bug 1: Expiry check fails when a payment deadline has passed (no withdrawal, no email, next person not promoted)
**Steps to reproduce**
1. As `manager`, enable the "Payment" feature for event 1 (Manual method is enabled). Edit form "Participants": limit registrations = 1, waiting list enabled, payment delay = 24 hours, registration fee = 10 EUR. Save.
2. Register as `alice` (holds the seat, awaiting payment), then `bob` and then `carol` (waiting list positions 1 and 2).
3. As `alice`, withdraw the registration. Bob becomes "awaiting payment", with a deadline about 24 h later (this part works, email mentions the deadline).
4. Run `curl -s -X POST "http://indico-qa.test:20080/advance-clock?hours=23"`: works ("background check ran"), nothing changes.
5. Run `curl -s -X POST "http://indico-qa.test:20080/advance-clock?hours=2"` (deadline now passed, Bob unpaid).
**Expected** (ticket points 3 and criterion 2) The background check withdraws Bob's unpaid registration, emails Bob that it was withdrawn because payment was not received in time, writes the expiry to the event log, and promotes Carol (who gets her own deadline and email).
**Observed** The control returns HTTP 500 with "the background check failed". Bob stays "awaiting payment" (deadline displayed as already past, e.g. "2 Dec 2026, 08:12"), no email is sent, Carol stays at position 1 on the waiting list. Every later call (even hours=0) fails the same way. Same failure when nobody else is on the waiting list (reproduced with Carol alone, after promoting her by having the seat holder withdrawn).

## Bug 2: Transfer request to an email that already has a registration is silently ignored
**Steps to reproduce**
1. With a completed registration for `bob` and a registration existing for `carol@example.org` on the same form, log in as `bob`, open the registration page, click "Transfer my seat", enter Carol / Petit / carol@example.org and submit.
**Expected** Either a transfer request is created, or a clear error message explains why it is refused.
**Observed** The page just reloads with no message and no pending-transfer notice; nothing indicates the request was refused.
