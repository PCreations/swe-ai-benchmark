# PR #6183: Allow filtering calendar by keywords (#6183)
Merged 2024-03-05; Python app lines changed: 154; app lines: 345

## PR description
Closes #6127

## Description
This PR adds the possibility to filter in the calendar by keywords.

Keywords can now be registered system-wise so that there is a limited amount of allowed one. If there is no system-wide allowed keywords then the option to filter by keyword is not shown.

Also when editing a booking's keywords different widgets are used to limit the possibilities if needed. Otherwise the old widget is used.

## Screenshots

<img width="1011" alt="Screenshot 2024-02-14 at 16 23 13" src="https://github.com/indico/indico/assets/2722756/14fc1c0d-9e83-44cc-99cf-f205ea33779f">
<img width="1631" alt="Screenshot 2024-02-14 at 16 22 55" src="https://github.com/indico/indico/assets/2722756/720d8a0c-42fb-4038-9fbb-8446c1b136a9">


## Linked issue #6127: Add per-keyword coloring and legend in event calendar view
### Is your feature request related to a problem?
With #6105 and #6106 it will be possible to display event in the event calendar view and its legend based on category and location. It would be useful to also present the legend and color the event based on event keywords.

### Describe the solution you'd like
Add "keyword" to the legend dropdrown, allowing users to select coloring events in the calendar by keyword. Since events can have zero, one or more than one keyword, the legend should include two special items:
- [No keyword]
- [Multiple keywords]

In order to distinguish these special items, we could:
1. Display them always on top of the list.
2. Render text differently (e.g. italic?). 

### Describe alternatives you've considered
One problem with this feature is that event keywords can be arbitrary. The list, hence, can grow pretty large. Based on my discussion with @ThiefMaster last Wednesday, this feature should:
1. Be implemented alongside the possibility to define a list of curated event keywords in the admin settings, perhaps in the `/admin/event-labels/` view.
2. Choosing "keyword" in the event calendar legend should be enabled only when the list of keywords is curated.

Some thoughts for point `1.`:
- Clarify the difference between event keywords in event labels both in `/admin/event-labels/` view and the `/event/<event_id>/manage/` view.
- Once there is a curated list of keywords, the widget in the `/event/<event_id>/manage/` view should be a dropdown. This dropdown could be the same as the one used for choosing labels in event registrations.

**Additional context**
The feature is a stepping stone for filtering events in the calendar by location. 

This feature request comes inspired by [Perimeter Institute](https://perimeterinstitute.ca/)'s in-house developed calendar view:

<img width="1272" alt="image" src="https://github.com/indico/indico/assets/716307/1cca5b7b-da74-47a4-91ed-cdc514ede47e">

## Screening notes
Need: Admins want to restrict event keywords to a predefined list, and calendar users want to filter/colour events by keyword.
Interface a test would need: ['/admin/event-keywords/', 'global_event_settings.allowed_keywords', 'calendar JSON keywords legend']
