# PR #6184: Add "Timetable Sessions" regform field (#6184)
Merged 2024-05-22; Python app lines changed: 182; app lines: 525

## PR description
This PR adds a field that allow users to select the Session Blocks they want to assist.



## Screening notes
Need: Organizers want a registration form field that lets registrants pick which timetable session blocks they will attend, shown in summaries, emails, lists and badges.
Interface a test would need: ["input_type 'sessions'", '/event/<id>/api/registration/session-blocks', 'field data = list of session block ids']
