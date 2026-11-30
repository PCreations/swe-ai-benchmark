# PR #5654: Allow sending reminders to pending invitees (#5654)
Merged 2023-02-08; Python app lines changed: 251; app lines: 519

## PR description
Closes #5579 

Adds a new section on the invitations page to email invitees who have not yet registered.
Uses the new React `<EmailDialog />` component.

The button is disabled if there are no pending invitations.

![image](https://user-images.githubusercontent.com/8739637/216974721-31bed722-a211-4574-ac98-edd7fb854120.png)


## Linked issue #5579: Allow sending reminders to pending invites
It would be useful to be able to send reminders to people that have been invited to an event but have not yet registered.

A button could be added on the invitation page as such:

![Screen Shot 2022-11-23 at 10 00 16](https://user-images.githubusercontent.com/27357203/203506645-827473af-7ab9-4689-9369-10a028eccce3.png)


## Screening notes
Need: Registration managers want to email reminders to invitees who have not yet registered, with placeholders like the registration link.
Interface a test would need: ['/event/<id>/manage/registration/<reg_form_id>/api/invitations/reminders/metadata|preview|send', 'placeholder names']
