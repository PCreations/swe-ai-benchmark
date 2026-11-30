# Accepting an account request with an email that is already in use triggers an exception

We had a situation where a user had a pending request for a local account, then logged in through another authentication provider and changed his email address to that of the request. This triggered an exception when I tried to accept the request.

Below are the steps of what happened. It would be nice if the conflict could be detected before the exception is thrown.

This is in Indico v3.2.9.

1. A user (who also has an LDAP account) requests a new Indico profile with his `cern.ch` email:
```text
2024-12-02 18:48:52,513  INFO     19b6754216884fe9  indico.rh                 GET /register/ [IP=134.79.138.4] [PID=50292]
2024-12-02 18:48:52,548  INFO     0000000000000000  indico.emails             Sent email "[Indico] Verify your email"
2024-12-02 18:48:58,384  INFO     c363e5cd5c704caf  indico.rh                 GET /register/?next=%2Fevent%2F8288%2Fcontributions%2F7762%2Fauthor%2F11559 [IP=134.79.138.4] [PID=50292]
<...>
2024-12-02 18:49:41,070  INFO     0000000000000000  indico.emails             Sent email "[Indico] Indico profile requested"
```
Email:
```text
Subject: [Indico] Indico profile requested
Date: Tue, 03 Dec 2024 02:49:41 -0000
From: noreply@slac.stanford.edu
<...>
First name: Bart
Last name: Simpson
Email address: bart.simpson@cern.ch
Affiliation: University of California Santa Cruz
```

2. The user reconsiders and logs in through LDAP (for the first time):
```text
2024-12-02 18:49:50,751  INFO     b2649396af0249cc  indico.auth               Received identity info: <IdentityInfo(<LDAPIdentityProvider(ldap)>, bsimpson, address=None, affiliation='SLAC', affiliation_data=None, email=None, first_name='Bart', last_name='Simpson', phone=None)>
2024-12-02 18:49:50,784  INFO     b2649396af0249cc  indico.auth               Found existing identity <Identity(1730, 1858, ldap, bsimpson)> for user <User(1858, bsimpson@slac.stanford.edu): "Bart Simpson">
2024-12-02 18:49:50,784  INFO     b2649396af0249cc  indico.auth               Updated data of identity <Identity(1730, 1858, ldap, bsimpson)> for user <User(1858, bsimpson@slac.stanford.edu): "Bart Simpson">
```

3. The user updates his affiliation and primary email address to that of the request:
```text
2024-12-02 21:37:57,994  INFO     d4a82921b5fc4440  indico.users              Profile of user <User(1858, bart.simpson@cern.ch): "Bart Simpson"> updated by <User(1858, bart.simpson@cern.ch): "Bart Simpson">: {'affiliation': 'University of California, Santa Cruz', 'affiliation
_link': None}
```

4. The admin attempts to accept the pending registration and triggers an exception:
```text
2024-12-03 09:12:23,322  INFO     8450dcc201f347c0  indico.rh                 POST /admin/users/registration-requests/1575/accept [IP=134.79.138.4] [PID=63699]
2024-12-03 09:12:23,358  ERROR    8450dcc201f347c0  indico.flask              (psycopg2.errors.UniqueViolation) duplicate key value violates unique constraint "ix_uq_emails_email"

[SQL: INSERT INTO users.emails (user_id, email, is_primary, is_user_deleted) VALUES (%(user_id)s, %(email)s, %(is_primary)s, %(is_user_deleted)s) RETURNING users.emails.id]
[parameters: {'user_id': 3216, 'email': 'bart.simpson@cern.ch', 'is_primary': True, 'is_user_deleted': False}]
(Background on this error at: https://sqlalche.me/e/14/gkpj)
Traceback (most recent call last):
  File "/opt/indico/.venv/lib/python3.9/site-packages/sqlalchemy/engine/base.py", line 1905, in _execute_context
    self.dialect.do_execute(
  File "/opt/indico/.venv/lib/python3.9/site-packages/sqlalchemy/engine/default.py", line 736, in do_execute
    cursor.execute(statement, parameters)
psycopg2.errors.UniqueViolation: duplicate key value violates unique constraint "ix_uq_emails_email"
DETAIL:  Key (email)=(bart.simpson@cern.ch) already exists.

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "/opt/indico/.venv/lib/python3.9/site-packages/flask/app.py", line 1484, in full_dispatch_request
    rv = self.dispatch_request()
  File "/opt/indico/.venv/lib/python3.9/site-packages/flask/app.py", line 1469, in dispatch_request
    return self.ensure_sync(self.view_functions[rule.endpoint])(**view_args)
  File "/opt/indico/.venv/lib/python3.9/site-packages/indico/web/flask/util.py", line 79, in wrapper
    return obj().process()
  File "/opt/indico/.venv/lib/python3.9/site-packages/indico/web/rh.py", line 295, in process
    handle_sqlalchemy_database_error()  # this will re-raise an exception
  File "/opt/indico/.venv/lib/python3.9/site-packages/indico/web/rh.py", line 285, in process
    res = self._do_process()
  File "/opt/indico/.venv/lib/python3.9/site-packages/indico/web/rh.py", line 256, in _do_process
    rv = self._process()
  File "/opt/indico/.venv/lib/python3.9/site-packages/indico/modules/users/controllers.py", line 751, in _process
    user, identity = register_user(self.request.email, self.request.extra_emails, self.request.user_data,
  File "/opt/indico/.venv/lib/python3.9/site-packages/indico/modules/auth/util.py", line 57, in register_user
    user = create_user(email, user_data, identity=identity, settings=settings, other_emails=extra_emails,
  File "/opt/indico/.venv/lib/python3.9/site-packages/indico/modules/users/operations.py", line 56, in create_user
    db.session.flush()
  File "<string>", line 2, in flush
  File "/opt/indico/.venv/lib/python3.9/site-packages/sqlalchemy/orm/session.py", line 3449, in flush
    self._flush(objects)
  File "/opt/indico/.venv/lib/python3.9/site-packages/sqlalchemy/orm/session.py", line 3589, in _flush
    transaction.rollback(_capture_exception=True)
  File "/opt/indico/.venv/lib/python3.9/site-packages/sqlalchemy/util/langhelpers.py", line 70, in __exit__
    compat.raise_(
  File "/opt/indico/.venv/lib/python3.9/site-packages/sqlalchemy/util/compat.py", line 211, in raise_
    raise exception
  File "/opt/indico/.venv/lib/python3.9/site-packages/
