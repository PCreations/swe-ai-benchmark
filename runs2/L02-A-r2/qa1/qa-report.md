## Bug 1: Creating any booking fails with "Something went wrong" (TypeError: 'property' object is not callable)
**Steps to reproduce** (from the seeded state; as `admin`, create a location "Main" and a room "Room1" under Administration > Room Booking, owner Ada Admin, capacity 10)
1. Log in as `alice` (password qa-password-123).
2. Go to /rooms/book, choose "Recurring booking", Every 1 Week, click Mon and Fri (Wed is preselected), keep the default dates, click Search.
3. Hover Room1 and click the green "book" check icon. The "Create Booking" modal shows "Weekly (Mon, Wed, Fri), 13 occurrences".
4. Choose "I'll be using it myself", type a reason, click "Create Booking".
(The same happens for a single, daily or weekly booking without weekdays. It also happens when `POST /rooms/api/booking/create` is called directly, for example with `repeat_frequency` NEVER, as `admin` or as `alice`.)
**Expected** A booking is created, with an occurrence on each selected weekday (ticket: "The booking then has an occurrence on each selected weekday…"). Existing booking behaviour should not break.
**Observed** The request returns HTTP 500 and the UI shows an error dialog "Something went wrong – TypeError: 'property' object is not callable". No booking is created (`/rooms/api/bookings/1` returns 404). The mailbox receives an "Unexpected Exception occurred" email for each attempt. Because of this I could not verify booking details, the weekday list in details, editing, splitting, occurrences, e-mails or log entries. Those parts are untested.

## Bug 2: Weekly search, suggestions, timeline and events with no matching weekday return HTTP 500 "Something went wrong"
**Steps to reproduce**
1. Log in as `alice`.
2. Request `/rooms/api/rooms/search?start_dt=2027-07-05T08:00&end_dt=2027-07-07T10:00&repeat_frequency=WEEK&repeat_interval=1&recurrence_weekdays=fri` (Monday to Wednesday, only Friday selected). Repeat with `/rooms/api/suggestions`, `/rooms/api/timeline` and `/rooms/api/events` using the same parameters.
**Expected** A clean refusal as a user error, with the message that the date range does not include any of the selected weekdays (ticket: "the search, the booking and the edit are refused with an error message…").
**Observed** HTTP 500 with the title "Something went wrong" and the message "The date range does not include any of the selected weekdays.". Booking creation with the same situation returns HTTP 418 with the message, so the status codes are inconsistent.
