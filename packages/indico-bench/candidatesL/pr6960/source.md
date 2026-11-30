# PR #6960: Support restricting user search (#6960)
Merged 2025-07-10; Python app lines changed: 247; app lines: 575

## PR description
Some admins would prefer to lock down the user search more tightly. This gives them the ability to do so.

This is a re-implementation of #5024 in what I think is a cleaner and more maintainable way.

TODO:

- [x] Limit registration email check endpoint ~~(or remove from setting description)~~
- [x] Disable person link email check logic in CfA when search is restricted
- [x] Potentially ~~disallow~~ unlisted events w/o an ACL on who can create them when search is restricted. Added a warning instead.

## Screening notes
Need: Admins want to restrict user search so that only privileged users (e.g. event/category managers) can search the user directory, preventing ordinary users from enumerating accounts.
Interface a test would need: ['config ALLOW_PUBLIC_USER_SEARCH', 'user search endpoint behaviour (403/empty)', "conflict 'email-other-user-restricted'"]
