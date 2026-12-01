## Bug 1: Promoted waiting-list registration becomes "Completed" instead of "Awaiting payment" on a form with a fee
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`. In the event "Bench Conference 2027", go to Advanced options > Features and enable "Payment".
2. Open the form "Participants" settings (/event/1/manage/registration/1/edit). Enable "Limit registrations" with a limit of 2, enable the waiting list, set "Registration fee" to 10 (EUR), disable "Require CAPTCHA", and save. The form is not moderated.
3. Register two people (for example `alice` and `bob`). Both are "Awaiting payment". Then register a third person (for example `carol`). They are put on the waiting list at position 1.
4. As `manager`, open the registration of `alice` or `bob` in the management area and click "Withdraw", then confirm.
5. Look at the list of registrants, and at the email sent to the promoted person.

**Expected**
The person at position 1 is promoted and gets the state "Awaiting payment". The form has a fee and payment is enabled for the event. The email tells them to proceed to payment (ticket, "A promoted registration gets the state…" and acceptance criteria 4 and 5).

**Observed**
The promoted registration is shown as "Completed". The email says "Your registration is complete and there is nothing more to do". A person who registers on the same form while it is not full (limit removed) correctly gets "Awaiting payment". The same wrong state appears when the promotion is caused by a withdrawal and when it is caused by removing the limit.
