## Bug 1: Payment deadline applies again (and registration is withdrawn) after a paid registration is marked unpaid
**Steps to reproduce** (from the seeded state)
1. As `manager`, enable the Payment feature for event 1. In the "Participants" form settings set: limit registrations on with limit 1, waiting list on, payment delay 1 hour, registration fee 10 EUR, withdrawal allowed outside the modification period.
2. As `alice`, register (she takes the seat). As `bob`, register (waiting list).
3. As `alice`, withdraw. `bob` is promoted to "awaiting payment" with a payment deadline about 1 hour later.
4. As `manager`, open bob's registration details page (/event/1/manage/registration/1/registrations/2) and click "Mark as paid". The payment deadline is no longer shown.
5. Click "Mark as unpaid" on the same page.
6. Reload the details page, then run `curl -s -X POST "http://indico-qa.test:20080/advance-clock?hours=3"`.
**Expected** Per ticket item 4, once the registration has been paid the deadline no longer applies. It should not come back after the registration is marked paid and then unpaid, and the registration should not be withdrawn automatically.
**Observed** After "Mark as unpaid", the details page and the registrant's summary page show the original "Payment deadline" again. After the clock is advanced past it, the registration is withdrawn for non-payment, bob gets the "withdrawn: payment not received in time" email, and the next person on the waiting list is promoted.
