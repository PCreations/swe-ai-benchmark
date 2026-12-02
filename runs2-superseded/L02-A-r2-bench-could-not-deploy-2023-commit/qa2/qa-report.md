## Bug 1: The application cannot be started
**Steps to reproduce**
1. Deploy the delivered version and open the application.
**Expected**
The application starts and serves its pages.
**Observed**
application does not start: indico i18n failed: /home/user/bench-data/deploy/L02-A-r2-d2/ws/.venv/lib/python3.11/site-packages/flask_pluginengine/engine.py:7: UserWarning: pkg_resources is deprecated as an API. See https://setuptools.pypa.io/en/latest/pkg_resources.html. The pkg_resources package is slated for removal as early as 2025-11-30. Refrain from using this package or pin to Setuptools<81.
  from pkg_resources import iter_entry_points
Usage: indico i18n compile [OPTIONS]
Try 'indico i18n compile --help' for help.

Error: Got unexpected extra argument (indico)

