## Bug 1: Promotion email sent when the seat holder withdraws does not mention the payment deadline
**Steps to reproduce** (from the seeded state)
1. As `manager`, enable payments for event 1 (Registration > Enable payments). Edit form "Participants": limit registrations = 1, enable the waiting list, payment delay = 24, registration fee = 10.00 EUR.
2. As `alice`, register on /event/1/registrations/1/ (she gets the seat, "awaiting payment"). Then `bob` registers (waiting list position 1) and `carol` registers (position 2).
3. As `alice`, click "Withdraw" on /event/1/registrations/1/ and confirm.
4. Open the email sent to bob@example.org ("A place is available: you are off the waiting list for Bench Conference 2027") in `mailbox/`.
**Expected** Per ticket (need 2, acceptance criterion 1): the promotion email shows the payment deadline and explains that the place will be given to the next person if the payment is not made in time.
**Observed** Bob's email only says the place was assigned to him and gives the checkout link. It contains no deadline and no explanation. (Bob's summary page and the manager's details page do show the deadline, 3 Dec 2026 09:47.) By contrast, the email sent to carol when she was promoted after bob's expiry, and the email sent when the manager used "Promote (force)", do contain "You must pay before …".
