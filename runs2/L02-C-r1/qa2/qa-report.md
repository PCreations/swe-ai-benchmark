## Bug 1: Timeline view of the room search shows nothing for weekly bookings on Wed/Sat (and starts on a day that is not selected)
**Steps to reproduce**
1. Log in as `alice` (password `qa-password-123`).
2. Open http://indico-qa.test:18100/rooms/book?recurrence=every&number=1&interval=week&wd=wed&wd=sat&sd=2027-02-01&ed=2027-02-14&st=10%3A00&et=11%3A00 (weekly, Wednesday and Saturday, 1 Feb – 14 Feb 2027, 10:00–11:00). The room list shows both rooms as available.
3. Click the calendar/timeline view button at the top right of the results (URL gets `&timeline=true`).
4. Compare with the same URL using only `wd=mon`.

**Expected**
The timeline shows, for both rooms, the availability for the requested occurrences (Wed 3 Feb, Sat 6 Feb, Wed 10 Feb, Sat 13 Feb), with the date selector starting on one of those days and the next/previous arrows moving between them. This is what the ticket says about room search showing "availability, conflicts and the list of days for exactly those weekdays".

**Observed**
With `wd=wed&wd=sat` the timeline opens on Monday 01/02/2027 (not one of the selected weekdays), no availability bars are shown for either room, and the next/previous arrows are both greyed out. With `wd=mon` the same page shows a green bar at 10:00–11:00 for both rooms and the arrows work.
