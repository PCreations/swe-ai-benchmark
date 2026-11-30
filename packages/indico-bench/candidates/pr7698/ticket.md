# "UnicodeEncodeError: 'ascii' codec can't encode character '\u200b' in position 12: ordinal not in range(128)" when I try to submit an abstract

When I try to submit an abstract, I get:

"Es ist ein Fehler aufgetreten
UnicodeEncodeError: 'ascii' codec can't encode character '\u200b' in position 12: ordinal not in range(128)"

In the database emails, there is no mail with a zero width space seemingly.

indico=> SELECT id, replace(email, chr(8203), '[HIER]') AS visualisiert_email FROM events.persons WHERE email LIKE '%' || chr(8203) || '%'; 
 id | visualisiert_email 
----+--------------------
(0 rows)

This is what I get in the logs:

```
UnicodeEncodeError: 'ascii' codec can't encode character '\u200b' in position 12: ordinal not in range(128)
2026-07-07 18:45:47,262  ERROR    05819c0a72ab4140  1       indico.flask              'ascii' codec can't encode character '\u200b' in position 12: ordinal not in range(128)
Traceback (most recent call last):
  File "/opt/indico/.venv/lib/python3.12/site-packages/flask/app.py", line 917, in full_dispatch_request
    rv = self.dispatch_request()
         ^^^^^^^^^^^^^^^^^^^^^^^
  File "/opt/indico/.venv/lib/python3.12/site-packages/flask/app.py", line 902, in dispatch_request
    return self.ensure_sync(self.view_functions[rule.endpoint])(**view_args)  # type: ignore[no-any-return]
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/opt/indico/.venv/lib/python3.12/site-packages/indico/web/flask/util.py", line 82, in wrapper
    return obj().process()
           ^^^^^^^^^^^^^^^
  File "/opt/indico/.venv/lib/python3.12/site-packages/indico/web/rh.py", line 312, in process
    res = self._do_process()
          ^^^^^^^^^^^^^^^^^^
  File "/opt/indico/.venv/lib/python3.12/site-packages/indico/modules/events/controllers/base.py", line 106, in _do_process
    rv = RHEventBase._do_process(self)
         ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/opt/indico/.venv/lib/python3.12/site-packages/indico/web/rh.py", line 280, in _do_process
    rv = self._process()
         ^^^^^^^^^^^^^^^
  File "/opt/indico/.venv/lib/python3.12/site-packages/indico/modules/events/abstracts/controllers/display.py", line 72, in _process
    abstract, notifications_sent = create_abstract(self.event, *get_field_values(form.data),
                                   ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/opt/indico/.venv/lib/python3.12/site-packages/indico/modules/events/abstracts/operations.py", line 113, in create_abstract
    notifications_sent = send_abstract_notifications(abstract)
                         ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
```

Is it possible to filter it out? Or is this any known bug? 

I guess somewhere a zero-width-space is added, but I am not sure where.
