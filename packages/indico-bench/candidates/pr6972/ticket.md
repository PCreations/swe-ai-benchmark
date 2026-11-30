# Add the possibility to bind registrations to invitation email

### Is your feature request related to a problem? Please describe.
A common workflow is to keep registration forms protected and to send invitations so that only the intended people get registered. The system, however, doesn't lock the email address in the registration form to that of the invitee. This can result on the invitee forwarding the email and having someone else registering instead.

### Describe the solution you'd like
Add a "Bind to this email" configuration setting on the invitation form so that the registration will be bound to the email of the invitee. In practice, this would require for the registration form to make the `Email` field read-only. Potentially, also the `First Name` and `Last Name` fields could be read-only.

### Describe alternatives you've considered
Another approach would be that registrations created from invitations are always bound to the email but this may be problematic. For instance, the event manager sends the invitation to an email address but the person already has an Indico account with a different email.
