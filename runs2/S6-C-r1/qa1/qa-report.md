## Bug 1: Expired payment deadline is not processed – the background check fails and the registration is never withdrawn
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`. In event 1 > Features, enable "Payment". In Registration > form "Participants" > Edit settings: tick "Limit registrations" with limit 1, tick the waiting list, set the payment delay to 24 hours, set the registration fee to 10.00 EUR, save.
2. Register `alice` on the form (she gets the seat, "awaiting payment"), then `bob`, then `carol` (both go on the waiting list; Bob first, Carol second).
3. As `alice`, withdraw her registration. Bob becomes "awaiting payment" with a payment deadline about 24 hours later (3 Dec 2026, 10:46) – this part works, and the email and summary page show the deadline.
4. Run `curl -s -X POST "http://indico-qa.test:20080/advance-clock?hours=10"`: answers "done: 1 deadline(s) moved 10 hour(s) earlier; background check ran" and nothing changes (correct).
5. Run `curl -s -X POST "http://indico-qa.test:20080/advance-clock?hours=15"` (the deadline is now in the past).
6. Look at Bob's registration page, Carol's registration page, and the manager's list of registrations. Run `advance-clock?hours=0` again as well.

**Expected** (ticket, need 3 / acceptance criterion 2)
The background check runs and withdraws Bob's unpaid registration, emails him that it was withdrawn because payment was not received in time, writes the expiry in the event log, and promotes Carol (with her own deadline and email).

**Observed**
The control answers "the background check failed" (both on the 15-hour call and on later calls). Bob's registration stays "awaiting payment" with a deadline in the past ("Please pay before 2 Dec 2026, 09:46"), still holds the seat (1 / 1), Carol remains at position 1 on the waiting list, and no withdrawal email or promotion email arrives in the mailbox. The same failure happens when there is nobody behind on the waiting list (reproduced with Carol alone as the overdue registration: "the background check failed", she stays awaiting payment with an overdue deadline).

Verified as working: promotion deadline/email/summary/manager page; check does nothing before the deadline; a registration marked as paid by a manager before the deadline is left alone; approving a transfer of a paid, completed registration keeps it completed and paid with its payment transaction.
