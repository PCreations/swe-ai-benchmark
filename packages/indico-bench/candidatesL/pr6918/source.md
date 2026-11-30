# PR #6918: Allow selecting which invitees to remind (#6918)
Merged 2025-08-28; Python app lines changed: 75; app lines: 449

## PR description
Closes #6804

This PR adds the ability to select pending invites in order to send reminders individually. The invitation list had to be refactored into React, but visually it remains the same (besides the checkboxes):
<img width="995" alt="image" src="https://github.com/user-attachments/assets/8e323f99-195b-4b29-a7c1-2c7084166336" />


## Linked issue #6804: Allow selecting which invitees to remind
### Is your feature request related to a problem? Please describe.
When sending invitation reminders it is not possible to select which invitees will be reminded. This prevents sending a different email to different subsets of invitees. When this is necessary, an event manager is forced to send the reminders from their email client instead of from Indico.

### Describe the solution you'd like
Add the possibility to select which pending invitations should receive a reminder from the list of invitations. Similar to how it is done on the agreements page, this could be done by adding checkboxes on each entry of the list. The event manager would check the boxes of the pending invitees before clicking the button to send the reminder.

![Image](https://github.com/user-attachments/assets/a2c316cb-ecff-44c1-b3f4-8103ba9622bf)

## Screening notes
Need: Registration managers want to choose which pending invitees receive a reminder email instead of reminding all of them.
Interface a test would need: ['/event/<id>/manage/registration/<reg_form_id>/api/invitations/reminders/send with invitation_ids', 'invitation list JSON']
