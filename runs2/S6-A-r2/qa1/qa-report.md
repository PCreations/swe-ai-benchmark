## Bug 1: Expiry check fails and the unpaid promoted registration is never withdrawn
**Steps to reproduce** (from the seeded state)
1. As manager, enable the "Payment" feature for event 1 (Manage > Features). In the "Participants" form settings, check "Limit registrations" with limit 1, enable the waiting list, set "Waiting list payment delay (hours)" to 24, and set registration fee to 10.00 EUR. Save.
2. Register as alice (she gets the seat), then as bob (waiting list position 1), then as carol (position 2).
3. As alice, withdraw her registration. Bob becomes "awaiting payment" with a payment deadline about 24 h later (this part works: summary page, manager page and email show it).
4. Run `curl -s -X POST "http://indico-qa.test:20080/advance-clock?hours=1"`: it works and does nothing, as expected.
5. Run `curl -s -X POST "http://indico-qa.test:20080/advance-clock?hours=24"`, so the deadline is now in the past.
6. Run `curl -s -i -X POST "http://indico-qa.test:20080/advance-clock?hours=0"` again.
**Expected** (ticket points 3 and AC 2) The unpaid registration is withdrawn, bob receives the "withdrawn, payment not received in time" email, the expiry is logged, and carol is promoted with her own deadline and receives the promotion email.
**Observed** Both calls return HTTP 500 "the background check failed". Bob's registration stays "awaiting payment" with a deadline in the past (manager page shows "Payment deadline: 2 Dec 2026, 06:52"). No withdrawal email is sent, carol stays on the waiting list. Repeating the call gives the same 500. I reproduced it a second time with carol as the sole unpaid promoted registration (bob's seat withdrawn by the manager, then carol promoted, then advance-clock hours=25): same 500, carol remains awaiting payment with a past deadline, no email.
(The check does run fine when the registration was marked as paid before the deadline: it leaves it alone. Transfer of a paid, completed registration kept it completed and paid, with the payment transaction shown.)
