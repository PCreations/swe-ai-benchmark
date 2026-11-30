# PR #6813: Log most user profile actions (#6813)
Merged 2025-03-24; Python app lines changed: 172; app lines: 172

## PR description
- Profile data changes
- Email changes
- Account changes
- API key changes
- API token changes
- OAuth app authorizations
- Admin actions (blocking, impersonation)

## Screening notes
Need: Admins want the per-user log to record profile changes, email changes, account/identity changes, API key/token changes, OAuth authorizations and admin actions (block, impersonate).
Interface a test would need: ['UserLogEntry, UserLogRealm (user_profile, management, ...)', 'log summary texts / LogKind']
