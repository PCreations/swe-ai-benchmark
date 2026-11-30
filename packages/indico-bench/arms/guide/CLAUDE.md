# Indico — project guide

Indico is a web application for managing events (conferences, meetings, lectures), with room booking,
registration forms, abstracts and papers, payments and more. Back end: Python 3.12, Flask, SQLAlchemy,
PostgreSQL, Celery/Redis. Front end: Jinja templates with legacy jQuery code, and React for newer screens.

## This workspace

- Python dependencies are already installed in `.venv` (Indico itself is installed in editable mode). Use
  `.venv/bin/python`, `.venv/bin/pytest`, `.venv/bin/ruff`, or `source .venv/bin/activate`.
- There is no network access. Nothing can be downloaded or installed.
- A PostgreSQL database is reserved for tests; its address is in `INDICO_TEST_DATABASE_URI`. The test
  suite creates and empties its tables itself. `redis-server` is on the `PATH`; the test suite starts its
  own instance.
- There is no configured Indico instance (`indico.conf`), so the development server and the `indico`
  commands that need a database or a configuration are not available. The web assets are not built.

## Where things live

- `indico/modules/<module>/` — one directory per feature area (`events`, `rb` for room booking,
  `categories`, `users`, `attachments`, `receipts`...). `indico/modules/events/` holds the event
  sub-areas: `registration`, `abstracts`, `contributions`, `timetable`, `editing`, `papers`, `persons`,
  `payment`, `surveys`...
- Inside a module, by convention:
  - `models/` — SQLAlchemy models;
  - `controllers/` or `controllers.py` — request handlers, classes named `RH...` (request handler)
    deriving from `indico.web.rh.RH` or from a module base class that checks access;
  - `blueprint.py` — the URL rules mapping URLs to request handlers;
  - `views.py`, `templates/` — server-rendered pages (Jinja);
  - `forms.py` — WTForms forms; `schemas.py` — marshmallow schemas used by the JSON APIs;
  - `operations.py` — functions that change state (create, update, delete) and log what they did;
  - `util.py` — helpers; `settings.py` — event or module settings; `notifications.py` — emails;
  - `clone.py` — what is copied when an event is cloned;
  - `client/js/` — the React and JavaScript code of the module.
- `indico/core/` — the framework parts (database helpers, settings, signals, permissions, storage,
  notifications, caching). `indico/util/` — generic helpers (dates, i18n, strings, serialization...).
  `indico/web/` — the Flask application, forms, HTTP API, and shared client code.
- `indico/migrations/versions/` — Alembic migrations, one file per schema change, named
  `<date>_<time>_<revision>_<slug>.py`.
- `indico/testing/fixtures/` — the pytest fixtures shared by all tests.
- `CHANGES.rst` — the changelog, one entry per user-visible change, in the section of the unreleased
  version.

## Tests

- Tests are pytest tests written next to the code they test, in files named `*_test.py`
  (`indico/modules/events/registration/util_test.py` tests `util.py`). Some modules also have a `tests/`
  sub-package.
- Run a file, a test, or a selection:

  ```
  .venv/bin/pytest indico/modules/events/registration/util_test.py
  .venv/bin/pytest indico/modules/events/registration/util_test.py::test_name
  .venv/bin/pytest indico/modules/events/registration -k checkin
  ```

- The whole suite has about 3,400 tests and takes about 3 minutes in this environment:
  `.venv/bin/pytest`. Warnings are turned into errors (`pytest.ini`).
- Shared fixtures, among many others: `db` (database session, rolled back after each test), `app`,
  `dummy_user`, `dummy_category`, `dummy_event`, `create_event`, `dummy_contribution`,
  `dummy_reg`/`dummy_regform` (registration), `dummy_room`/`create_reservation` (room booking),
  `test_client` (a Flask test client for HTTP requests), `smtp` (captures emails), `mocker`
  (pytest-mock). Look at `indico/testing/fixtures/*.py` and at the existing tests of a module before
  writing new ones.
- A request handler can be tested through `test_client` (log in with `test_client.session_transaction()`
  or the helpers used by the existing controller tests), or by calling the underlying functions directly.

## Code style

- Python: `ruff` with the project's configuration (`ruff.toml`): single quotes, lines up to 120
  characters, sorted imports. Check with `.venv/bin/ruff check <files>`.
- Every Python file starts with the project's license header (copy it from a neighbouring file).
- User-facing strings are translatable: `_('...')` from `indico.util.i18n` in Python, `Translate` /
  `Param` in React, `{% trans %}` in templates.
- Schema changes come with an Alembic migration in `indico/migrations/versions/`, and models are kept
  in sync with it.
- JavaScript and SCSS are checked with eslint, biome and stylelint (see `pre-commit.githook`); their
  node dependencies are not installed in this workspace.
- Commit messages: short subject in the imperative mood.
