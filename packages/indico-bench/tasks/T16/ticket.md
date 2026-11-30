# Unclear "database error" message when importing from a public event into an unlisted one and copying ACLs

**Describe the bug**
Creating an unlisted event, and then importing from a listed / public event, and activating the checkbox:
```
ACLs and protection settings
```
leads to a database error message which is quite confusing for the user:
[screenshot not available]

The underlying cause is:
```
[SQL: UPDATE events.events SET protection_mode=%(protection_mode)s WHERE events.events.id = %(events_events_id)s]
[parameters: {'protection_mode': <ProtectionMode.public: 0>, 'events_events_id': 1605}]
(Background on this error at: https://sqlalche.me/e/14/gkpj)

Traceback (most recent call last):
  File "/opt/indico/.venv/lib/python3.12/site-packages/sqlalchemy/engine/base.py", line 1910, in _execute_context
    self.dialect.do_execute(
  File "/opt/indico/.venv/lib/python3.12/site-packages/sqlalchemy/engine/default.py", line
736, in do_execute
    cursor.execute(statement, parameters)
psycopg2.errors.CheckViolation: FEHLER:  neue Zeile für Relation »events« verletzt
Check-Constraint »ck_events_unlisted_events_always_inherit«
DETAIL:  Fehlgeschlagene Zeile enthält (1605, f, f, 202, null, null, null, 2026-05-21 13:19:40.927009, 2026-10-19 07:00:00, 2026-10-22 12:00:00, Europe/Berlin, 3, null, {}, null, null, null, null, null, null, 0, 0, 0, My Fancy Event, , , , null, , null, , , 0, null, , , null, t).
```
i.e. the attempt to also copy the `protection_mode` from the public / listed event into the unlisted event. 

**To Reproduce**
Steps to reproduce the behavior:
1. Create an event and publish it in a public / listed category (or choose any existing public event on your instance). 
2. Create an unlisted event. 
3. In the management area of that event, choose "Import..." and activate `ACLs and protection settings`. 
4. Finish the wizard and see the error. 

**Expected behavior**
A more clear error message (i.e. "can not import protection mode of the event" or maybe something more human-parseable) would be nicer, or maybe skipping protection mode in case the import is done into the unlisted event. 

**Screenshots**
See above.
