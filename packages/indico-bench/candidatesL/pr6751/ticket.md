# Setting to disable usernames for local accounts (log in with the email address only)

## Context

Local Indico accounts have a username and a password, and users can now also log in with their email address instead
of the username. Many instances would rather not bother their users with choosing (and forgetting) a username at all:
the email address is all they need.

## Need

Administrators want a server setting that turns usernames off for local accounts. When it is off, nobody is asked for a
username anymore, and the email address is the only login name. The default keeps the current behaviour.

## Acceptance criteria

- A new configuration setting `LOCAL_USERNAMES` (in `indico.conf`), enabled by default. When enabled, everything
  behaves as today.
- When `LOCAL_USERNAMES` is disabled:
  - Login: local accounts can log in only with one of the user's email addresses (primary or secondary) and the
    password; logging in with a username is treated as an unknown user. The login field is labelled as an email field.
  - Sign-up (local registration), the "create local account" page reached from the password reset email, the "add
    local account" form in the user's "Accounts" page, the admin "create user" form, the initial setup (bootstrap) page
    and the `indico user create` CLI command no longer ask for a username; the account is created with only a password.
    Internally each local account still gets a unique identifier, which users never see or type.
  - The "edit local account" form (Accounts page) and the password reset form no longer show a username.
  - Password reset emails do not mention any username; the email sent to users without a local account to let them set
    a password talks about setting a password only (no username).
  - The text on the "create local account" page talks about setting a password only.
- In all cases, a new password may not contain one of the user's email addresses (the password is refused with an
  explanation), in addition to the existing password rules.
- The email sent to a user who has no local account yet uses a subject about setting a password rather than "Create
  local account".

## Expected interface

- Config setting: `LOCAL_USERNAMES` (boolean, default `True`), available as `config.LOCAL_USERNAMES`.
- `GET/POST /create-local-account/?token=...` (existing): with usernames disabled the form only has `password` and
  `confirm_password`.
- `POST /user/accounts/` (existing "add local account" form): same fields when usernames are disabled.
- Email templates `auth/emails/reset_password.txt` and `auth/emails/create_local_identity.txt` (existing), with the same
  context variables as today (`user`, `username`, `alternatives`, `url`).
