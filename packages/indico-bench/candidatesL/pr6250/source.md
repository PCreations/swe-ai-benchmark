# PR #6250: Add default receipt templates (#6250)
Merged 2024-03-28; Python app lines changed: 51; app lines: 372

## PR description
This PR adds two default templates, which can be added to any event/category in the "Document Templates" mgmt page:
![image](https://github.com/indico/indico/assets/27357203/a1d14c6a-4a79-4563-83ae-7b0a7f610108)

It also includes a util to dump a template from the DB onto the `default_templates` directory, which can be run as such:

```
./bin/maintenance/dump-template.py <name-of-template> <template-id> [-t/--target <target output directory>]
```

Closes #6246


## Linked issue #5060: Add ability to issue attendance+presentation certificates
Many funders require a conference-issued certificate of attendance & presentation, perhaps with specific requirements such as "conference headed paper" and "organiser signatures". The closest Indico comes to this is the Badge system, but this does not have access to the participant's presentation(s) title, type, or date. This information is available for each contribution individually in the Contributions list, but this does not meet some funders' requirements of heading, signature, etc.

It would be ideal if there was a built-in Certificates facility that could be enabled, to provide each attendee with a certificate PDF customisable by the meeting organisers to add signature images etc. if necessary. Much of the backend could presumably be shared with the badge facility, just extended to include the contribution details currently available via the Contribution pages. I expect that a certificate _per contribution_ would also be acceptable, provided the heading / signature customisations are possible.

As certificates are essentially a personal document for the contributor, I would not think this should be publicly available -- either generate+email-able via the registration / contributor lists, or accessible specific to the user's Indico login.

## Linked issue #6246: Add default receipt (and possibly certificate of attendance) template
This is mainly a placeholder for me so I don't forget this before the release.

Some possibilities:

- Alembic revision that just adds it in the database on the root category (plus code to store them during a new setup where alembic is not used)
- Store the templates as files somewhere in the indico package, and provide UI (on the category/event level) to "import" a default template

The second one is probably the cleanest option since it completely removes the need for upgrades etc. as users could just import the updated default.

Bonus option: Add a version number for the default templates and keep track on whether such template has been cloned from a default one, and show a "update to latest version" option if applicable.

## Screening notes
Need: Organizers want to start document templates from ready-made default templates (e.g. a receipt) instead of writing one from scratch.
Interface a test would need: ['/receipts/default-templates/<template_name>', 'add-from-default endpoint', "default template name 'receipt'"]
