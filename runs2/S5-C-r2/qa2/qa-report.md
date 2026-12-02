## Bug 1: No reason shown on the summary page for withdrawn or rejected registrations
**Steps to reproduce**
1. Log in as `carol`, open http://indico-qa.test:18080/event/1/registrations/1/ and register (choose a value in "Participant list"). Withdraw the registration with the "Withdraw" button.
2. Reload the registration page as `carol`.
3. Alternatively: as `manager`, enable "Moderated" in the form settings, reset a completed registration to pending, then reject it (list of registrations → Moderation). Log in as that registrant and open the registration page.
4. Compare with a registration that is pending approval or on the waiting list.

**Expected**
"On the summary page the transfer option is only offered when a request is currently possible; otherwise the reason is shown." A withdrawn or rejected registration should therefore show why a transfer is not possible, as pending and waiting-list registrations do.

**Observed**
For a withdrawn registration ("You have withdrawn your registration") and a rejected registration ("Your registration has been rejected"), there is no transfer button and no transfer message at all. A pending registration shows "Only completed registrations can be transferred." and a waiting-list one shows the same message. A direct transfer request for the withdrawn or rejected registration is refused with HTTP 400 "Only completed registrations can be transferred.", so only the summary page is missing the explanation.
