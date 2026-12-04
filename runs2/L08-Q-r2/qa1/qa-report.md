## Bug 1: Sign-up form refuses a password containing the user's email address without any explanation
**Steps to reproduce** (from the seeded state, instance with LOCAL_USERNAMES = False)
1. Logged out, open http://indico-qa.test:18090/register/, enter `signup3@example.org` and submit.
2. Open the link in the verification email (mailbox).
3. Enter first name `Sig`, last name `Three`, and as Password and Confirm password `signup3@example.org-Qq9`.
4. Click "Create my Indico profile".

**Expected** A new password may not contain one of the user's email addresses, and the password is refused with an explanation (ticket, last acceptance criteria section), as on the other forms, which show "Passwords may not contain your email address."

**Observed** The page reloads on /register/ with the Password field outlined in red, but no message is displayed anywhere, so the user is not told why the password was refused. (The same silent refusal happens with the weak password `aaaaaaaaaa`.) On the other forms tested (password reset, create-local-account page, Accounts page, admin "Create new account"), the message "Passwords may not contain your email address." is shown.
