# Waiting list on paid registration forms

## Context

Registration forms with a capacity can have a waiting list; when a seat frees up, the head of the waiting list is
promoted automatically (or a manager promotes someone by hand), and the person receives a "a place is now yours"
email. On a form with a fee (and payment enabled for the event), a promoted registration becomes "awaiting payment".
Registrants can also transfer their completed registration to someone else, with the managers' approval.

The problem on paid forms: a promoted person may never pay. The seat is then blocked forever while others keep
waiting.

## The need

1. **Payment delay.** In the registration form settings, managers can set how many hours a promoted registrant has to
   pay (default: 48 hours).
2. **Payment deadline.** When a registration is promoted from the waiting list into "awaiting payment", it gets a
   payment deadline: the moment of the promotion plus the configured number of hours. The promotion email and the
   registrant's summary page show this deadline and explain that the place will be given to the next person if the
   payment is not made in time. Managers see the deadline on the registration details page. Registrations that are
   not offers from the waiting list have no payment deadline (and nothing changes for them).
3. **Expiry.** If the registration is still unpaid when its deadline has passed, it is withdrawn automatically (the
   person is emailed that their registration was withdrawn because the payment was not received in time, and the
   expiry is written to the event log) — and, as for any freed seat, the next person on the waiting list is
   promoted. A registration that has been paid in the meantime, or whose payment is pending confirmation, is never
   withdrawn. The check runs regularly in the background (at least every 15 minutes).
4. **Paying in time.** Once the registration is paid (online or marked as paid by a manager), the deadline no longer
   applies.
5. **Transfers keep the payment state.** When a transfer is approved, the registration keeps its payment state: a
   paid registration stays paid (the recipient does not have to pay again) and its payment record stays attached.

## Acceptance criteria

1. A paid form with capacity 1, one registration holding the seat, one person waiting, payment delay 24 h: when the
   seat holder withdraws, the waiting person becomes "awaiting payment" with a payment deadline about 24 hours later;
   their email mentions the deadline.
2. When the background check runs after that deadline and the registration is still unpaid, it is withdrawn and the
   next waiting person is promoted (and gets their own deadline).
3. If it was paid (or marked as paid) before the deadline, the background check leaves it alone.
4. Before the deadline, the background check does nothing.
5. Approving the transfer of a paid, completed registration leaves it completed and paid.

## Expected interface

- `RegistrationForm.waitlist_payment_hours` — integer number of hours, default `48`.
- `Registration.payment_deadline_dt` — nullable UTC datetime, set when a promotion puts the registration in "awaiting
  payment".
- `indico.modules.events.registration.tasks.expire_waitlist_offers()` — runs the expiry check described above; it can
  be called directly (it is also scheduled to run periodically).
