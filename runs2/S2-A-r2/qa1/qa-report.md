Setup used for all bugs below (from the seeded state): log in as `manager`, open Event 1 > Registration > "Participants" > General Settings > Edit; untick "require captcha" (so registration can be scripted), tick "Limit registrations", set the limit to 2, tick "Enable waiting list", Save. Then register in this order (choosing a value in "Participant list"): alice, bob (both become Completed), carol, manager, admin (waiting list positions 1, 2, 3).

## Bug 1: Registrant cannot withdraw their registration when the form is full with a waiting list
**Steps to reproduce**
1. Do the setup above.
2. Log in as `alice`, open http://indico-qa.test:18080/event/1/registrations/1/ and click "Withdraw", then "OK".
**Expected** The registration is withdrawn and Carol (position 1) is promoted to Completed; Morgan and Ada become positions 1 and 2 (criterion 1). Carol gets an email with "waiting list" in the subject; an event log entry names Carol (criteria 5, 6).
**Observed** The page /event/1/registrations/1/withdraw shows "Something went wrong – NameError: name 'registration_holds_seat' is not defined". Alice's registration stays Completed in the manager's list, nobody is promoted, no email to Carol is sent.

## Bug 2: Manager cannot withdraw a registration
**Steps to reproduce**
1. Do the setup above.
2. Log in as `manager`, open /event/1/manage/registration/1/registrations/1/ (Alice) and click "Withdraw" then "OK".
**Expected** Alice is withdrawn and the head of the waiting list is promoted (ticket: withdrawal "by a manager").
**Observed** Error popup "Something went wrong – Error: name 'registration_holds_seat' is not defined". Alice remains Completed, no promotion, no email.

## Bug 3: Manager cannot raise the capacity or remove the limit
**Steps to reproduce**
1. Do the setup above.
2. As `manager` open /event/1/manage/registration/1/edit, change the limit from 2 to 4 (or untick "Limit registrations") and Save.
**Expected** Settings saved; with 4 the first two waiting people are promoted and the third becomes position 1 (criterion 2); removing the limit promotes everybody.
**Observed** An error dialog "Something went wrong – There was an error while processing your request" appears. The settings are not saved, nobody is promoted (all three still "On waiting list"), no email is sent.

## Bug 4: Manager cannot delete registrations (seat-holding or waiting-list)
**Steps to reproduce**
1. Do the setup above.
2. As `manager` go to /event/1/manage/registration/1/registrations/, tick the row of Alice Martin (or, separately, Ada Admin who is on the waiting list), click "Remove" and confirm with "OK".
**Expected** The registration is deleted; deleting Alice promotes Carol (criterion 3); deleting a waiting-list person frees no seat and the people behind simply move up.
**Observed** Error "Something went wrong – Error: name 'registration_holds_seat' is not defined". Nothing is deleted in either case, nobody is promoted.

## Not tested
Rejection (criterion 3), the moderated/payment target states (criterion 4), the promotion email, event log entries and the no-waiting-list case could not be verified, because every action that frees a seat fails as described above (a failed attempt also sends no email and creates no promotion).
