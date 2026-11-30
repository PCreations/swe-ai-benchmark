# PR #6751: Add setting to disable usernames (#6751)
Merged 2025-02-17; Python app lines changed: 154; app lines: 263

## PR description
Now that it's possible to login with the email address, some instances may want to avoid the "hassle" of users having to set a username altogether, and just use the email address for this purpose.

## Screening notes
Need: Admins of instances where login is by email want to disable usernames entirely, so signup/local identity forms and emails no longer ask for or mention a username.
Interface a test would need: ['config LOCAL_USERNAMES', 'signup/register form fields', 'create_local_identity / reset_password email contents']
