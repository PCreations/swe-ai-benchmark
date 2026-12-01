## Bug 1: Waitlisted registrant told "All places are taken" although a place is free
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`. Open the form settings of "Participants" (event 1). Enable "Limit registrations" with capacity 2 and enable the waiting list. Save.
2. Register `alice`, then `bob` (both become "Completed", 2 / 2).
3. Register `admin`. The registration is put on the waiting list at position 1.
4. Log in as `bob` and withdraw their registration. The management page now shows 1 / 2.
5. Log in as `admin` and open the registration page /event/1/registrations/1/.

**Expected**
The seat count is 1 / 2, so a place is free. The page should not claim that all places are taken. The ticket says the waiting list is for when the form is full, and says the registrant should be told if a place becomes available.

**Observed**
The page still says "All places are taken, so you are on the waiting list at position 1. You will be told if a place becomes available." The registration stays "On waiting list" with a free seat. No email arrives about the free place.
