## Bug 1: No reason shown on the summary page when the transfer deadline has passed (seen once, not reproduced later)
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`. In the "Participants" form settings (/event/1/manage/registration/1/edit), set the transfer deadline to 01/01/2026 (it was saved as 2026-01-01 23:59). Save.
2. Log in as `alice` and register for the form (/event/1/registrations/1/), choosing a value for "Participant list".
3. Look at the summary page shown after registering, and reload /event/1/registrations/1/.
**Expected**: The transfer option is not offered and the reason (the deadline has passed) is shown (ticket: "otherwise the reason is shown").
**Observed**: On this first attempt, the summary page showed only "Your registration has been completed" and "Withdraw". There was no transfer option and no reason, and the word "transfer" appeared nowhere on the page. Later in the same session, with the same deadline passed and other registrants (carol, and alice again), the message "The deadline for transferring registrations has passed." was displayed correctly. I could not work out what differed, so this one is intermittent or depends on the state. I report it with low confidence.
