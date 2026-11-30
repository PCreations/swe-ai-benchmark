# Cancelled events have wrong title in dashboard category export

A cancelled event usually shows up with the "[Cancelled]" label added to its title in the ics file, e.g.:

```
SUMMARY:Compute Accelerator Forum [Cancelled]
DTSTART:20230809T143000Z
URL:https://indico.cern.ch/event/1264299/
```
This also works fine when exporting/syncing an entire event category.

However, when using the Dashboard export/sync of "Your categories" the title appears unaltered:
```
SUMMARY:Compute Accelerator Forum
DTSTART:20230809T143000Z
URL:https://indico.cern.ch/event/1264299/
```

---

# Cancelled tag to appear in subscribed calendars

**Is your feature request related to a problem? Please describe.**
When an event gets cancelled via the Cancelled label, everything displays correctly on the indico event page.
However, for synced calendars, eg. the `dashboard.ics?` subscription link to sync all events from categories marked as favourite into your calendar, this is not indicated. Thus a cancelled event still shows in the calendar as if it was happening. 

**Describe the solution you'd like**
Add a `[CANCELLED]` string into the title of such events, so they show as cancelled clearly in a synced/subscribed calendar.
