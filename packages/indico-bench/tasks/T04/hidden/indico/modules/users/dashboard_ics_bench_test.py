# Hidden bench tests for the dashboard ICS export of labelled (e.g. cancelled) events.

import icalendar
from flask import url_for


def _summaries(data):
    cal = icalendar.Calendar.from_ical(data)
    return {str(comp.get('url')): str(comp.get('summary')) for comp in cal.walk('VEVENT')}


def _get_dashboard_ics(test_client, user):
    with test_client.session_transaction() as sess:
        sess.set_session_user(user)
    resp = test_client.get(url_for('users.export_dashboard_ics'))
    assert resp.status_code == 200
    return resp.data


def test_dashboard_ics_category_event_label_in_title(db, test_client, dummy_user, dummy_category, create_event,
                                                     create_label):
    dummy_user.favorite_categories.add(dummy_category)
    label = create_label('Cancelled')
    cancelled = create_event(101, title='Compute Accelerator Forum', category=dummy_category, label=label)
    normal = create_event(102, title='Regular Meeting', category=dummy_category)
    db.session.flush()

    summaries = _summaries(_get_dashboard_ics(test_client, dummy_user))
    cancelled_summary = summaries[cancelled.external_url]
    assert 'Compute Accelerator Forum' in cancelled_summary
    assert '[Cancelled]'.lower() in cancelled_summary.lower()
    assert summaries[normal.external_url].strip() == 'Regular Meeting'

