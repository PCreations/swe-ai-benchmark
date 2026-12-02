## Bug 1: Promotion from the waiting list fails with an error when the payment delay is very large
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`. Enable the "Payment" feature for event 1 (Manage > Features). The "Manual" payment method is enabled.
2. Go to /event/1/manage/registration/1/edit. Tick "limit registrations" with a limit of 1, tick the waiting list, and set a base price of 10. Set "waitlist_payment_hours" to 24. Save.
3. Register `alice` on the "Participants" form (she gets the seat, awaiting payment). Register `bob` (he goes on the waiting list).
4. As `manager`, go back to the form settings and set the payment delay to 100000000. The form accepts and saves it.
5. As `manager`, open the registration details page of Bob (/event/1/manage/registration/1/registrations/2/). Click "Force promotion" and confirm with OK. (Withdrawing Alice's registration instead should give the same result.)

**Expected**
The settings form should refuse a payment delay that the application cannot handle (ticket, need 1). Promoting the registration should also never fail. Bob should become "awaiting payment" with a payment deadline (ticket, need 2).

**Observed**
The settings form saves 100000000 without any complaint. The promotion then fails with a "Something went wrong – OverflowError: date value out of range" dialog. The registration stays on the waiting list.
