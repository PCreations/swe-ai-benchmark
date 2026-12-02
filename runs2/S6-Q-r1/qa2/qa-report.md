## Bug 1: Registrant whose registration expired for non-payment is told "You have withdrawn your registration"
**Steps to reproduce**
1. As manager, in event 1 / form "Participants": enable the Payment feature, set a fee of 10 EUR, capacity 1, waiting list on, payment delay 24 h.
2. Register alice (takes the seat), then bob (waiting list).
3. As alice, withdraw the registration; bob is promoted to "awaiting payment" with a deadline.
4. Run `curl -s -X POST "http://indico-qa.test:20080/advance-clock?hours=25"`.
5. As bob, open http://indico-qa.test:18080/event/1/registrations/1/.
**Expected** The ticket says the registration is withdrawn automatically because payment was not received in time. The summary page should not claim the person withdrew it themselves.
**Observed** Bob's page says "You have withdrawn your registration. Contact an event manager if you changed your mind." although Bob did not withdraw. The page does not mention the payment-timeout expiry. (Minor wording issue; the email and the event log do state the expiry correctly.)
