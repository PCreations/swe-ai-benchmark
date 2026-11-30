# PR #6445: Add global min/max retention period settings (#6445)
Merged 2024-08-26; Python app lines changed: 201; app lines: 248

## PR description
This PR is to add configuration for the min and max data retention period of registrations, so that each instance can configure their own. If no maximum is set then 10 years is the default maximum. The configuration page is at http://127.0.0.1:8000/admin/data-retention/

## Screening notes
Need: Admins want to configure instance-wide minimum and maximum data retention periods for registration data, which constrain what organizers can choose in registration forms.
Interface a test would need: ['/admin/data-retention/', 'data_retention_settings: minimum_data_retention, maximum_data_retention', 'regform/field retention_period validation']
