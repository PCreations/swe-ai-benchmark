## Bug 1: Person invited with "skip moderation" is promoted to "pending" instead of being completed
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`. In the "Participants" form settings (/event/1/manage/registration/1/edit): turn off the captcha, tick "Limit registrations" with a limit of 1, tick the waiting list, and save.
2. Register one person (e.g. a guest with the public form) so the form is full (state "Completed").
3. As manager, invite a new person (e.g. inv1@x.org) with "skip moderation" ticked (Invitations → invite). Open the link in the invitation email and submit the registration. It goes "On waiting list".
4. In the form settings, switch on moderation and save.
5. Raise the registration limit to 2 and save (a withdrawal or deletion of the first registration instead of step 5 also frees the seat).
6. Look at the invited person's registration (list of registrations, and the email they receive).

**Expected**
The ticket says the promoted registration is "pending if the form is moderated (unless the person was invited with 'skip moderation')". The invited person should therefore become "Completed" (no price on the form), and the email should say there is nothing more to do.

**Observed**
The invited person's registration becomes "Pending", and the email says: "Your registration is now pending: it requires manual approval and you will be notified once it has been processed." As a control, when the same kind of invitation (skip moderation) is used on a moderated form that is not full, the registration is created directly as "Completed".
