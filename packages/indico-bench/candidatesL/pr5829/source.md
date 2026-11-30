# PR #5829: Support room bookings with weekday repetition (#5829)
Merged 2023-10-21; Python app lines changed: 295; app lines: 829

## PR description
Closes: #5806 

- [x] Implement weekday picker component (i18n, validation etc.)
- [x] Add component to booking landing, search filter options and edit booking modal (test)
- [x] Pass selected days & data to backend
- [x] Create migration for storing selected days (postgres string array, keep nullable, check constraints)
- [x] Modify existing backend rules for booking creation
- [x] Write test cases for `recurrence_weekdays`
- [x] Fix existing unit tests
- [x] Fix issues from testing
- [x] Cleanup/Refactor
- [x] Update changelog

## Linked issue #5806: Recurring bookings with "byweekday" repetition
- Support "byweekday" rules for recurring bookings
- Add new UI widget to select weekdays

An example for such a recurring booking would be "weekly, monday+tuesday". Right now the only way to do this would be making two separate bookings, which is not user-friendly.

Related tasks for the Burotel CERN plugin (these do NOT need to be done at the same time, but depend on this being done in the core):

- Allow weekly repetition (currently: only daily repetition)
- Verify correct ADaMS sync (should still cover the whole period)

## Screening notes
Need: Users want weekly recurring room bookings on specific weekdays (e.g. Mon and Wed) rather than a single day of the week.
Interface a test would need: ['Reservation.recurrence_weekdays', 'booking API param recurrence_weekdays']
