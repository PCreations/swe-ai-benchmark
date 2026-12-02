## Bug 1: Promoted registration on a form with a fee and payment enabled becomes "Completed" instead of "Awaiting payment"
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`. In Bench Conference 2027 > Advanced options > Features, enable "Payment".
2. Open Registration > "Participants" > General Settings > Edit. Untick "Require CAPTCHA", tick "Limit registrations" with a limit of 2, tick the waiting list option, set "Registration fee" to 10.00 (EUR, moderation off), then Save.
3. Register two people (e.g. `alice` and `bob`; each gets "awaiting payment"). Register a third person (e.g. `carol`), who goes on the waiting list at position 1.
4. As `manager`, open the registration of alice or bob in the list of registrations and click "Withdraw", then confirm.
5. Look at the state of carol's registration in the list of registrations, and at the email she received.

**Expected**
Carol is promoted and becomes "Awaiting payment", because the form has a fee and payment is enabled for the event (ticket: "otherwise awaiting payment if there is something to pay"; criterion 4). The email should tell her to proceed to payment.

**Observed**
Carol's registration becomes "Completed". The email "A place became available for you from the waiting list…" says "Your registration is now complete and there is nothing more for you to do." The same happens when the promotion is triggered by raising the capacity or by deleting a registration. For comparison, with the same settings and free seats, a new registration made directly shows "Your registration is awaiting payment. Proceed to checkout."
