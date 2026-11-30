# PR #7427: Add anonymous accompanying person registration (#7427)
Merged 2026-08-05; Python app lines changed: 195; app lines: 373

## PR description
This PR adds an anonymous mode for the accompanying person registration field, which allows to enter only the number of accompanying persons instead of manually entering their names.

In anonymous mode, the registration form shows a numeric input. Price calculation, summaries/emails, and registration-limit accounting continues to work based on the entered count.

Users are allowed to switch anonymous accompanying back and forth as long as there are no accompanying person entries in the database.
Also anonymous accompanying cannot be combined with tickets for accompanying persons, and the setting becomes locked once active registrations exist and vice-versa.

Closes #7383

## Linked issue #7383: Anonymous accompanying persons with numeric count only
## Summary

Add an **"Anonymous" mode** to the accompanying persons field in the registration form, allowing event organizers to collect only a *count* of accompanying persons rather than individual names.

## Motivation

There are use cases — particularly for school/educational events involving minors — where a teacher or group leader needs to register a large number of attendees (e.g. 130 students across multiple classes) but:

- Entering individual first and last names is not feasible at scale
- Collecting names is unnecessary or undesirable under **GDPR**
- The children cannot self-register, and having parents register individually is impractical
- Only the **total headcount** matters for capacity/slot management

## Proposed Solution

Add a checkbox setting to the accompanying persons field configuration in the **form editor** (i.e., decided by the event organizer, not the registrant):

> **[ ] Anonymous accompanying persons**
> *When enabled, registrants will be asked for a number of accompanying persons only. No names will be collected, and badge printing will not be available for these persons.*

### Behavior

- The setting is configured **per-field by the organizer** in the form editor, keeping it consistent within an event
- **Changing this setting should be locked once registrations exist**, to avoid inconsistent data states
- Badge printing is disabled for anonymous accompanying persons (acceptable trade-off)
- Payment is unaffected (accompanying persons are typically free in this use case)

## Technical Notes

The main complexity lies in adapting the slot-counting logic:

- `Registration.occupied_slots`
- `Registration.num_accompanying_persons`

Currently these use a query along the lines of:

```python
select([db.func.coalesce(db.func.sum(db.func.jsonb_array_length(RegistrationData.data)), 0)])
```

This behavior would need to branch based on whether the accompanying persons field is configured as anonymous (numeric count) vs. named (current JSON array approach).

Unit tests will be required.

## References

- Related implementation: https://github.com/indico/indico/pull/5321/files
- Unit Tests: https://github.com/indico/indico/blob/master/indico/modules/events/registration/fields/accompanying_test.py

## Open for discussion
Please feel free to share your opinions on this topic.

@ThiefMaster thanks alot for the brainstorming session!

## Screening notes
Need: Organizers want the accompanying-persons field to optionally ask only for a number of accompanying persons instead of their names. Price, summaries/emails and registration limits must use that count; the mode can only be switched while no accompanying persons are registered and is incompatible with per-person tickets.
Interface a test would need: ['accompanying_persons field config key is_anonymous', 'field data shape for anonymous count', 'regform field management API (/manage/registration/<id>/form/fields)', 'validation error messages on switching']
