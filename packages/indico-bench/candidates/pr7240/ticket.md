# Cannot assign category to invited proposals (abstracts)

**Describe the bug**
When managing abstracts, there is a possibility to add either standard abstracts (as when they come from users) or, for organisers with privileges only, an invited abstract. As opposed to standard abstracts, the category of an invited abstract is not assigned/changed on save, when selected in the editing mask (by a privileged user).

**To Reproduce**
Steps to reproduce the behavior:
1. Go to https://indico.cern.ch/event/1586241 (or any conference type indico event, for which you have admin privileges).
2. Add at least two tracks (Track 1, Track 2) in the Scientific Programme.
3. Go to https://indico.cern.ch/event/1586241/manage/abstracts/ and activate abstract management.
4. Add notification template on https://indico.cern.ch/event/1586241/manage/abstracts/ (Submission / Notification / add one **for invited abstracts**)
5. Go to https://indico.cern.ch/event/1586241/manage/abstracts/list/
6. Add "new, invited abstract". _Don't select any track yet!_
7. Select that abstract from https://indico.cern.ch/event/1586241/manage/abstracts/list/
8. Select one track in the modal edit dialogue (click on pen symbol to open it). Save.
9. See error: Track not selected.

**Expected behavior**:
Track selection saved after edit and save.
