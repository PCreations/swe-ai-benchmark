## Bug 1: A refused transfer request shows no message on the summary page
**Steps to reproduce**
1. Log in as `alice` and register for "Bench Conference 2027" (form "Participants"). Log in as `bob` and register too.
2. As `bob`, open /event/1/registrations/1/ and click "Request transfer".
3. Enter first name "A", last name "M" and email `alice@example.org` (an already registered person), then submit (Enter key).
4. Wait a few seconds.

**Expected**
The refusal is explained to the user ("recipient already registered"). The ticket says: "Each refusal tells the user why".

**Observed**
The page stays unchanged, with the form still filled in. No error message, dialog or notice is visible. The server does answer HTTP 400 with "The recipient is already registered in this registration form.", but the user doesn't see it. The same happens when a registrant requests a transfer to their own email.

## Bug 2: No reason is shown on the summary page for registrations that can't request a transfer
**Steps to reproduce**
1. As `manager`, open registration #3 (Carol Petit) at /event/1/manage/registration/1/registrations/3 and click "Move to waiting list". (Alternatively, enable "Moderated" in the form settings and register `admin`, whose registration then awaits approval. Or withdraw the registration.)
2. As `carol`, open /event/1/registrations/1/.

**Expected**
"On the summary page the transfer option is only offered when a request is currently possible; otherwise the reason is shown." The page should say that the registration is not completed.

**Observed**
The "Transfer your seat" section is absent and no transfer-related reason is given. Only the general status banner is shown (e.g. "You are on the waiting list", "Your registration is awaiting approval", "You have withdrawn your registration"). By comparison, the deadline-passed and pending-request cases do show a reason in that section.

## Not tested
- Unpaid registrations: I could not save a non-zero registration fee in the form settings, so I could not create an unpaid registration.
- The time part of the transfer deadline: the time input always ended up as 23:59. I only tested dates in the past (refused) and an end-of-today deadline (accepted).
