# PR #7256: Add option to favorite contributions (#7256)
Merged 2026-05-08; Python app lines changed: 228; app lines: 611

## PR description
closes #3524

## Linked issue #3524: Favourite contributions
I would like to suggest a new feature. I often encounter a talk that I feel I might want to refer to in future. For instance, it might be documenting an issue that affects a large number of people, so there is a good change I will have to point somebody to it. It would be nice if I could add such talks to a searchable list of favourites or bookmarks. Is this something you might consider implementing at some point?

## Screening notes
Need: Participants want to mark contributions as favourites and see their favourites (and own contributions) in a personal list/timetable, so they can plan which talks to attend.
Interface a test would need: ['/event/<id>/api/contributions/favorites (GET)', '/event/<id>/api/contributions/favorites/<contrib_id> (PUT/DELETE)', 'User.favorite_contributions', '/event/<id>/contributions/my-timetable']
