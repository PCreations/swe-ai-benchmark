# Hidden bench tests: reminders restricted to participants of some registration forms and/or with some tags.

import re
from datetime import timedelta

import pytest

from indico.core.db import db
from indico.modules.events.cloning import EventCloner
from indico.modules.events.features.util import set_feature_enabled
from indico.modules.events.registration.models.registrations import Registration, RegistrationState
from indico.modules.events.registration.models.tags import RegistrationTag
from indico.modules.events.reminders.models.reminders import EventReminder
from indico.util.date_time import now_utc


pytest_plugins = 'indico.modules.events.registration.testing.fixtures'


@pytest.fixture
def setup(db, create_event, create_regform):
    start = now_utc(exact=False) + timedelta(days=10)
    event = create_event(1, start_dt=start, end_dt=start + timedelta(hours=2))
    set_feature_enabled(event, 'registration', True)
    form_a = create_regform(event, title='Form A')
    form_b = create_regform(event, title='Form B')
    tag_x = RegistrationTag(title='X', color='b33f69', event=event)
    tag_y = RegistrationTag(title='Y', color='00ff00', event=event)
    db.session.add_all([tag_x, tag_y])

    def _reg(form, email, tags=(), state=RegistrationState.complete):
        reg = Registration(first_name='Guinea', last_name='Pig', state=state, currency='USD', email=email,
                           registration_form=form, tags=set(tags))
        event.registrations.append(reg)
        return reg

    _reg(form_a, 'a-none@example.test')
    _reg(form_a, 'a-x@example.test', [tag_x])
    _reg(form_a, 'a-xy@example.test', [tag_x, tag_y])
    _reg(form_b, 'b-y@example.test', [tag_y])
    _reg(form_b, 'b-xy@example.test', [tag_x, tag_y])
    _reg(form_a, 'a-withdrawn-x@example.test', [tag_x], state=RegistrationState.withdrawn)
    db.session.flush()
    return {'event': event, 'form_a': form_a, 'form_b': form_b, 'tag_x': tag_x, 'tag_y': tag_y}


def _reminder(event, **kwargs):
    reminder = EventReminder(event=event, creator=event.creator, scheduled_dt=event.start_dt - timedelta(days=1),
                             event_start_delta=timedelta(days=1), reply_to_address='noreply@example.com',
                             send_to_participants=True, **kwargs)
    db.session.add(reminder)
    db.session.flush()
    return reminder


def test_reminder_without_filters_goes_to_all_active_participants(setup):
    reminder = _reminder(setup['event'])
    assert reminder.all_recipients == {'a-none@example.test', 'a-x@example.test', 'a-xy@example.test',
                                       'b-y@example.test', 'b-xy@example.test'}


def test_reminder_restricted_to_forms(setup):
    reminder = _reminder(setup['event'], forms={setup['form_b']})
    assert reminder.all_recipients == {'b-y@example.test', 'b-xy@example.test'}


def test_reminder_restricted_to_any_of_tags(setup):
    reminder = _reminder(setup['event'], tags={setup['tag_x']}, all_tags=False)
    assert reminder.all_recipients == {'a-x@example.test', 'a-xy@example.test', 'b-xy@example.test'}
    reminder.tags = {setup['tag_x'], setup['tag_y']}
    db.session.flush()
    assert reminder.all_recipients == {'a-x@example.test', 'a-xy@example.test', 'b-y@example.test',
                                       'b-xy@example.test'}


def test_reminder_restricted_to_all_tags(setup):
    reminder = _reminder(setup['event'], tags={setup['tag_x'], setup['tag_y']}, all_tags=True)
    assert reminder.all_recipients == {'a-xy@example.test', 'b-xy@example.test'}


def test_reminder_restricted_to_forms_and_tags(setup):
    reminder = _reminder(setup['event'], forms={setup['form_a']}, tags={setup['tag_y']})
    assert reminder.all_recipients == {'a-xy@example.test'}


def test_reminder_explicit_recipients_not_filtered(setup):
    reminder = _reminder(setup['event'], tags={setup['tag_y']}, all_tags=True, recipients=['extra@example.test'])
    assert reminder.all_recipients == {'extra@example.test', 'a-xy@example.test', 'b-y@example.test',
                                       'b-xy@example.test'}


@pytest.mark.usefixtures('no_csrf_check')
def test_create_reminder_with_forms_and_tags(setup, create_user, test_client):
    event = setup['event']
    manager = create_user(1001, first_name='Event', last_name='Manager')
    event.update_principal(manager, full_access=True)
    db.session.flush()
    sender = next(iter(event.get_allowed_sender_emails(include_noreply=True)))
    with test_client.session_transaction() as sess:
        sess.set_session_user(manager)
    resp = test_client.get(f'/event/{event.id}/manage/reminders/add')
    assert resp.status_code == 200
    csrf_token = re.search(r'name="csrf_token" type="hidden" value="([^"]+)"', resp.json['html']).group(1)
    resp = test_client.post(f'/event/{event.id}/manage/reminders/add', data={
        'csrf_token': csrf_token,
        'schedule_type': 'relative',
        'relative_delta': ['1', 'days'],
        'send_to_participants': 'y',
        'forms': [str(setup['form_a'].id)],
        'tags': [str(setup['tag_x'].id), str(setup['tag_y'].id)],
        'all_tags': 'y',
        'reply_to_address': sender,
        'message': '',
    })
    assert resp.status_code == 200
    assert resp.json.get('success')
    reminder = EventReminder.query.with_parent(event).one()
    assert reminder.forms == {setup['form_a']}
    assert reminder.tags == {setup['tag_x'], setup['tag_y']}
    assert reminder.all_tags
    assert reminder.all_recipients == {'a-xy@example.test'}


def test_clone_reminder_with_forms_and_tags(setup, create_event):
    event = setup['event']
    _reminder(event, forms={setup['form_a']}, tags={setup['tag_x']}, all_tags=True)
    start = now_utc(exact=False) + timedelta(days=20)
    new_event = create_event(2, start_dt=start, end_dt=start + timedelta(hours=2))
    EventCloner.run_cloners(event, new_event, {'reminders', 'registration_forms'})
    new_reminder = new_event.reminders.one()
    assert [f.title for f in new_reminder.forms] == ['Form A']
    assert next(iter(new_reminder.forms)).event == new_event
    assert [t.title for t in new_reminder.tags] == ['X']
    assert next(iter(new_reminder.tags)).event == new_event
    assert new_reminder.all_tags
