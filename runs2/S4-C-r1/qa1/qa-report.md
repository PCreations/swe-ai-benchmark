## Bug 1: Recipient is shown as "SURNAME, F." instead of the name that was entered
**Steps to reproduce**
1. Log in as `alice` (password `qa-password-123`) and register for "Bench Conference 2027" (Participants form), choosing any "Participant list" option.
2. On the registration summary page click "Transfer my seat", enter first name `Dave`, last name `Nouveau`, email `dave@example.org`, and submit.
3. Read the message on the summary page.
4. Log in as `manager`, open Management > Registration > Participants > Alice Martin, and read the "Pending transfer request" box. Then open the event Logs.
5. Reject the request and read the rejection email sent to alice@example.org.

**Expected**
The ticket says the registrant sees that "a transfer to that person" is awaiting the decision, and managers see "to whom". The recipient should be identified by the name given ("Dave Nouveau").

**Observed**
The summary page says "A transfer of your seat to NOUVEAU, D. (dave@example.org) is awaiting the organizers' decision." The manager box, the event log entry ("…to "NOUVEAU, D." requested") and the rejection email ("…to NOUVEAU, D. was not accepted") use the same abbreviated, upper-cased form. The log entry for the approval shows "Zed Zorro" while the request entry shows "ZORRO, Z.", so the log is inconsistent.

## Bug 2: A pending transfer stays decidable on a withdrawn registration
**Steps to reproduce**
1. As `alice`, register, then submit a transfer request to `q@example.org` (Q / R).
2. As `manager`, open that registration's details page and click Withdraw, then OK.
3. Look at the details page. Then log in as `alice` and look at the summary page.

**Expected**
Only a registration that is completed can be transferred (ticket: "A registrant whose registration is completed"). Once the registration is withdrawn, the open request should not stay available for approval.

**Observed**
The details page says "This registration is withdrawn" but still shows the "Pending transfer request" with Approve and Reject buttons. Alice's summary page says "You have withdrawn your registration" and also "A transfer of your seat to … is awaiting the organizers' decision."

## Bug 3: Transfer form on the summary page is laid out badly
**Steps to reproduce**
1. Log in as a registrant with a completed registration and open the registration page.
2. Click "Transfer my seat".

**Expected**
A usable form inside the green status box.

**Observed**
The three input fields and the "Transfer my seat" button are squeezed into the green box next to "Withdraw". The Email field is smaller than the other two and misaligned, and the button sticks out past the right edge of the box and the page content.
