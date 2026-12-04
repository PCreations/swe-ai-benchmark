## Bug 1: Sign-up refuses a password containing the email address but gives no explanation
**Steps to reproduce**
1. Logged out, open http://indico-qa.test:18090/register/ and enter the email `newbie2@example.org`, then submit.
2. Open the verification link from the email that arrives in the mailbox.
3. Fill in first name `New`, last name `Bie2`.
4. Enter `newbie2@example.org1234` in both "Password" and "Confirm password" and click "Create my Indico profile".

**Expected**
The password is refused with an explanation (ticket: "a new password may not contain one of the user's email addresses (the password is refused with an explanation)"). Other forms show "Passwords may not contain your email address."

**Observed**
The page stays on /register/ and the Password field is only outlined in red. No message or explanation is shown anywhere on the page, so the user cannot tell why the form was rejected. (The same password is refused with the message "Passwords may not contain your email address." on the reset password form, the create-local-account page, the Accounts page and the admin "Create new account" dialog.)
