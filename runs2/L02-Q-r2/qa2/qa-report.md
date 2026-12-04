## Bug 1: In the "Edit a booking" dialog, the weekday picker does not show or save weekday changes
**Steps to reproduce** (from the seeded state)
1. As admin, create a location "Main" and a room (Administration > Room Booking > Locations > Add room; set owner, capacity, building/floor/number).
2. Log in as `alice`. Create a weekly booking in that room on Thursday and Saturday, e.g. `POST /rooms/api/booking/create` with `start_dt` 2027-04-01T09:00, `end_dt` 2027-04-30T10:00, `repeat_frequency` WEEK, `repeat_interval` 1, `recurrence_weekdays` ["thu","sat"], with a reason.
3. Open http://indico-qa.test:18110/rooms/booking/<id>, click the pencil (edit) icon.
4. In the weekday picker (Thu and Sat shown highlighted), click "Tue".
5. Observe the picker and the occurrences preview, then change the reason text and click "Save changes". Then reload the booking.

**Expected** Per "Editing a weekly booking can change its weekdays; its occurrences are updated accordingly": Tue becomes highlighted (selected), the preview matches the picker, and saving stores Tue, Thu, Sat.
**Observed**
- Tue is not highlighted after the click, and Thu and Sat stay highlighted. The preview counter changes from 9 to 13, as if Tue were selected.
- Clicking Tue again leaves the preview at 13. Clicking Thu then changes the preview to 4 (Saturdays only), while Thu is still highlighted. The picker does not show the real selection and the toggling gives inconsistent results.
- Changing only the weekday leaves "Save changes" disabled, so it cannot be saved.
- Changing the reason too enables Save. After saving, the booking's weekdays are still Thu and Sat (`recurrence_weekdays` = ["thu","sat"]). The weekday change is lost.
- Editing the weekdays through `PATCH /rooms/api/bookings/<id>` works.
