## Bug 1: Expiry check fails and never withdraws an unpaid promoted registration
**Steps to reproduce** (from the seeded state)
1. As `manager`, enable the "Payment" feature for event 1 (Manage > Advanced options > Features). The Manual payment method is enabled.
2. Edit form "Participants" (General Settings > Edit): check "Limit registrations" with limit 1, check the waiting list, set Payment delay to 24, set Registration fee to 10. Save.
3. Register as `alice` (consent choice: "Do not display my participation to anyone"), then as `bob`, then as `carol`. Alice holds the seat, Bob is #1 on the waiting list and Carol is #2.
4. As `alice`, withdraw her registration. Bob is promoted. His summary page, his email and the manager's details page for #2 all show "Payment deadline: 3 Dec 2026, 16:46".
5. Run `curl -s -X POST "http://indico-qa.test:20080/advance-clock?hours=23"`. It answers "done… background check ran", and the deadline now shows 2 Dec 2026, 17:46. This part is as expected.
6. Run `curl -s -X POST "http://indico-qa.test:20080/advance-clock?hours=2"`. The deadline is now past.

**Expected**
The background check withdraws Bob's unpaid registration (acceptance criterion 2, ticket need 3). Bob gets the "withdrawn because the payment was not received in time" email. The expiry is written to the event log. Carol is promoted, gets her own 24 h deadline and the "place is yours" email.

**Observed**
The control answers "the background check failed". Bob stays "awaiting payment" with the deadline passed, and Carol stays on the waiting list at position 1. No email is sent. Repeating with `hours=0` fails the same way.
The same happens when the expired registration is the only one left and nobody is waiting. I promoted Carol manually with "Promote anyway", then ran `advance-clock?hours=25`: it again answered "the background check failed", and Carol's registration was still unpaid and not withdrawn. The expiry mechanism never works for an unpaid expired registration.

Checked and working:
- Before the deadline, the check does nothing.
- A registration marked as paid by the manager is left alone.
- Approving a transfer of a paid registration keeps it completed and paid, with the payment record attached.
- The deadline shows on the promotion email, the registrant's summary page and the manager's details page.
- A registration that is not an offer from the waiting list has no deadline.
- The Payment delay setting rejects 0 and negative values.
