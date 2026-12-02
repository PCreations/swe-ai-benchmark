## Bug 1: Disabling the waiting list on a form that has people waiting gives a database error
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`. Open http://indico-qa.test:18080/event/1/manage/registration/1/edit ("Participants" form settings).
2. Tick "limit registrations" with a limit of 2, tick "waiting list enabled", tick "Publish number of registrations", and save.
3. Register `alice`, `bob`, `carol` and `admin` in this order (each logs in, opens /event/1/registrations/1/, picks a "Participant list" choice, clicks Register). Carol and Admin end up on the waiting list.
4. As `manager`, open /event/1/manage/registration/1/edit again, untick "waiting list enabled" (change nothing else) and click Save.

**Expected**
The setting is saved, since the ticket treats the waiting list as an optional setting of the form. The overview pages should then show the waiting-list count only for forms where it is enabled.

**Observed**
The page stays on the edit form and shows "There was a database error while processing your request." The setting is not saved: the waiting list stays enabled. Other changes to the same form (for example toggling "Publish number of registrations", or editing the contact info) save fine. Because of this, I could not check what the pages and the export show for a form with the waiting list disabled.

Everything else I checked worked as the ticket describes: the "Waiting list position" column in the CSV and Excel exports, "48 / 50"-style counts and "N on the waiting list" on the management pages and on both public pages, the count disappearing when "Publish number of registrations" is off, and positions updating after a withdrawal.
