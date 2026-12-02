## Bug 1: Expiry check fails; unpaid offer is never withdrawn and the next person is not promoted
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`. Enable the "Payment" feature for event 1 (Event management > Advanced options > Features). The Manual payment method is already enabled.
2. Edit the form "Participants" (/event/1/manage/registration/1/edit): tick "Limit registrations" with limit 1, tick the waiting list, set the payment delay to 24, set the base price to 10, and save.
3. Register `alice`, then `bob`, then `carol` on /event/1/registrations/1/. Alice is awaiting payment. Bob and Carol are on the waiting list.
4. As `alice`, withdraw the registration. Bob becomes "awaiting payment" with a deadline about 24 h later, and his email mentions it. This part works.
5. Run `curl -s -X POST "http://indico-qa.test:20080/advance-clock?hours=23"`. It answers "done: 1 deadline(s) moved 23 hour(s) earlier; background check ran". Bob stays awaiting payment, which is correct.
6. Run `curl -s -X POST "http://indico-qa.test:20080/advance-clock?hours=2"`. The deadline has now passed and Bob has not paid.

**Expected**
The background check withdraws Bob's registration, emails him that it was withdrawn because payment was not received in time, and writes the expiry to the event log. Carol is then promoted to "awaiting payment" with her own deadline and is emailed (ticket points 3 and 4 of the need; acceptance criterion 2).

**Observed**
The control answers "the background check failed". Bob is still "awaiting payment" with a deadline in the past (2 Dec 2026, 11:14). Carol is still on the waiting list. No email is sent. Running the control again (hours=0, hours=1) gives the same failure.

I reproduced it a second time. Carol was promoted after a manager withdrew the paid registration that held the seat. I then ran advance-clock with hours=25. The response was "the background check failed", Carol stayed awaiting payment with a past deadline, and no email was sent.

Checked and working: the default delay of 48 h; the deadline shown in the promotion email, on the registrant's page and on the manager's details page; no deadline change before it passes (23 h); a registration marked as paid by a manager is left alone by the check; approving the transfer of a paid, completed registration leaves it completed and paid, with its payment record attached.

Not tested: a registration whose payment is pending confirmation, and online payment.
