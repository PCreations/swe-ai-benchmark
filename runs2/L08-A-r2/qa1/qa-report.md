## Bug 1: Sign-up refuses a password containing the email address without any explanation
**Steps to reproduce**
1. Log out. Open http://indico-qa.test:18090/register/, enter `dave@example.org`, submit.
2. Open the link from the "Verify your email" message in the mailbox.
3. Fill in first name, last name, and enter `dave@example.org` as both Password and Confirm password.
4. Click "Create my Indico profile".

**Expected**
The password is refused with an explanation (ticket: "a new password may not contain one of the user's email addresses (the password is refused with an explanation)"). The other pages show "Passwords may not contain your email address."

**Observed**
The page stays on /register/ and the Password field turns red, but no message or explanation appears anywhere on the page. The same happens with a password that only contains the address (e.g. `xdave@example.org1`).
