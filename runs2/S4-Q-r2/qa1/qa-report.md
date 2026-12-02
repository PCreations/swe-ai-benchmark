## Bug 1: Registration details heading still shows the former registrant after approving a transfer
**Steps to reproduce**
1. Log in as `alice`, register for "Bench Conference 2027" (form "Participants", id 1; pick any option in "Participant list").
2. On the registration summary page click "Transfer my seat" and request a transfer to Carol / Petit / carol@example.org.
3. Log in as `manager`, open /event/1/manage/registration/1/registrations/1/ and click "Approve", then confirm.
4. Look at the page without reloading it.

**Expected**
After approval the registration belongs to the recipient (ticket: "the registration now belongs to the recipient: its first name, last name and email become the recipient's"), so the page should show only the recipient's name.

**Observed**
The summary below shows Carol Petit / carol@example.org, but the heading still reads "Details for #1: Alice Martin in "Participants"". It only shows "Carol Petit" after reloading the page.
