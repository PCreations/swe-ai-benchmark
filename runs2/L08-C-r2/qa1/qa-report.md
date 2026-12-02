## Bug 1: Setting a new password crashes with "Something went wrong" (account page)
**Steps to reproduce**
1. Log in at /login/ with `alice@example.org` / `qa-password-123`.
2. Go to /user/accounts/.
3. Fill current password `qa-password-123`, new password and confirmation `Zq9!unique-pass-77` (any value gives the same result, including one containing `alice@example.org`), and submit.

**Expected** The password is changed; or, if the new password contains one of the user's email addresses, it is refused with an explanation (ticket: "a new password may not contain one of the user's email addresses").
**Observed** An error page "Something went wrong – TypeError: unsupported operand type(s) for |: 'set' and '_AssociationSet'". The password cannot be changed, and an "Unexpected Exception" email goes to support@example.org.

## Bug 2: Password reset form crashes on submit
**Steps to reproduce**
1. At /reset-password/ enter `bob@example.org` and submit; open the link from the email.
2. Enter a valid password such as `Zq9!unique-pass-77` in both fields (or a password containing `bob@example.org`) and submit.

**Expected** The password is set, or the password containing the email is refused with an explanation.
**Observed** Error page "Something went wrong – TypeError: unsupported operand type(s) for |: 'set' and '_AssociationSet'". The password cannot be reset.

## Bug 3: "Create local account" page (from the reset email) and "add local account" form crash on submit
**Steps to reproduce**
1. As admin, create a user `frank@example.org` through the admin create-user form without a local account.
2. At /reset-password/ request a reset for `frank@example.org`; open the link in the "Set your password" email (/create-local-account/?token=...).
3. Enter `Zq9!unique-pass-77` in both fields and submit.
4. Alternatively, as admin open /user/<frank's id>/accounts/, click "Create one", fill a valid password twice and submit.

**Expected** A local account is created with that password (a password containing the user's email is refused with an explanation).
**Observed** Both submissions show "Something went wrong – TypeError: unsupported operand type(s) for |: 'set' and '_AssociationSet'"; no local account is created.

## Bug 4: Sign-up refuses a password containing the email address without any explanation
**Steps to reproduce**
1. Open /register/, enter `kate@example.org`, submit, and open the link from the verification email.
2. Fill first name, last name, and password and confirmation `xkate@example.org-Zq9`, then submit.

**Expected** The password is refused with an explanation (ticket: "the password is refused with an explanation").
**Observed** The form is shown again with the Password field marked in error, but no message explains why.
