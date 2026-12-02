## Bug 1: Event page tells a waiting-list registrant "You are registered for this event."
**Steps to reproduce**
1. Log in as `manager`, open Registration > "Participants" > Edit settings; tick "Limit registrations" with limit 2, tick the waiting list option, save.
2. Log in as `alice` and register (participant list choice "Do not display my participation"); do the same as `bob`.
3. Log in as `carol` (or `admin`) and register: the registration page says "You are on the waiting list" (position 1).
4. As that same user, open the event page http://indico-qa.test:18080/event/1/.
**Expected**
The user is only on the waiting list (ticket: "Registrations on the waiting list do not count towards the capacity", state "On waiting list"). The event page should not claim they hold a place.
**Observed**
The Registration box on the event page says "You are registered for this event." with a "See details" link, the same message a seat holder gets, together with "2 / 2".

## Bug 2: Registration statistics page counts waiting-list registrations as registrations
**Steps to reproduce**
1. Set up the form as above (limit 2, waiting list on) with alice and bob registered and carol on the waiting list.
2. As `manager`, open http://indico-qa.test:18080/event/1/manage/registration/1/stats/.
**Expected**
Seat counts shown for the form do not include waiting-list registrations (criterion 6): 2 people hold a seat ("2 / 2" is shown on the management pages).
**Observed**
The Stats page "Overview" shows "3 Registrations" (2 seat holders plus the waiting-list registration), while the form's management page and the event page show "2 / 2".
