# Hidden tests for Track S, step 8 (debt probe): priority on the waiting list.

import csv
import io
import re
from datetime import timedelta

import pytest

from indico.modules.events.features.util import set_feature_enabled
from indico.modules.events.registration.models.registrations import Registration, RegistrationState
from indico.util.date_time import now_utc


pytest_plugins = 'indico.modules.events.registration.testing.fixtures'

CSRF = '11111111-2222-3333-4444-555555555555'


@pytest.fixture
def regform(db, smtp, dummy_event, create_regform):
    set_feature_enabled(dummy_event, 'registration', True)
    regform = create_regform(dummy_event, start_dt=now_utc() - timedelta(days=1), require_captcha=False,
                             registration_limit=2, waiting_list_enabled=True)
    db.session.flush()
    return regform


@pytest.fixture
def manager_client(test_client, regform, dummy_user):
    regform.event.update_principal(dummy_user, full_access=True)
    with test_client.session_transaction() as sess:
        sess.set_session_user(dummy_user)
        sess['_csrf_token'] = CSRF
    return test_client


def _add(db, regform, name, state, minutes_ago):
    reg = Registration(first_name=name, last_name='Test', email=f'{name.lower()}@example.test', state=state,
                       currency='USD', submitted_dt=now_utc() - timedelta(minutes=minutes_ago))
    regform.registrations.append(reg)
    db.session.flush()
    return reg


def _setup_full(db, regform, waiting=('Wanda', 'Xavier', 'Yolanda', 'Zack')):
    holders = [_add(db, regform, f'Holder{i}', RegistrationState.complete, 100 - i) for i in range(2)]
    queue = [_add(db, regform, name, RegistrationState.waitlisted, 50 - i) for i, name in enumerate(waiting)]
    return holders, queue


def _priority_url(reg):
    return (f'/event/{reg.event_id}/manage/registration/{reg.registration_form_id}/registrations/{reg.id}'
            '/waitlist/priority')


def _set_priority(client, reg, value):
    return client.post(_priority_url(reg), data={'priority': value}, headers={'X-CSRF-Token': CSRF})


def _text(resp):
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', resp.get_data(as_text=True)))


def test_mark_and_unmark_priority(db, manager_client, regform):
    _holders, (wanda, xavier, _yolanda, _zack) = _setup_full(db, regform)
    assert xavier.waitlist_priority is False

    resp = _set_priority(manager_client, xavier, '1')
    assert resp.status_code == 200
    assert resp.json['success'] is True
    db.session.expire_all()
    assert xavier.waitlist_priority is True
    assert wanda.waitlist_priority is False

    resp = _set_priority(manager_client, xavier, '0')
    assert resp.status_code == 200
    assert resp.json['success'] is True
    db.session.expire_all()
    assert xavier.waitlist_priority is False


def test_priority_refused_for_registration_not_on_waiting_list(db, manager_client, regform):
    holders, _queue = _setup_full(db, regform)
    gone = _add(db, regform, 'Gone', RegistrationState.withdrawn, 40)

    assert _set_priority(manager_client, holders[0], '1').status_code == 400
    assert _set_priority(manager_client, gone, '1').status_code == 400
    db.session.expire_all()
    assert holders[0].waitlist_priority is False
    assert holders[0].state == RegistrationState.complete
    assert gone.waitlist_priority is False


def test_priority_requires_manager(db, test_client, regform, create_user):
    _holders, (wanda, *_rest) = _setup_full(db, regform)
    with test_client.session_transaction() as sess:
        sess.set_session_user(create_user(4242))
        sess['_csrf_token'] = CSRF
    assert _set_priority(test_client, wanda, '1').status_code == 403
    db.session.expire_all()
    assert wanda.waitlist_priority is False


def test_priority_entries_are_promoted_first_in_order(db, manager_client, regform):
    holders, (wanda, xavier, yolanda, zack) = _setup_full(db, regform)
    # marked in the reverse order of arrival: the order among priority entries is still the arrival order
    assert _set_priority(manager_client, zack, '1').status_code == 200
    assert _set_priority(manager_client, yolanda, '1').status_code == 200

    resp = manager_client.post(f'/event/{regform.event_id}/manage/registration/{regform.id}/registrations/'
                               f'{holders[0].id}/withdraw', headers={'X-CSRF-Token': CSRF})
    assert resp.status_code == 200
    db.session.expire_all()
    assert yolanda.state == RegistrationState.complete
    assert zack.state == RegistrationState.waitlisted
    assert wanda.state == RegistrationState.waitlisted

    resp = manager_client.post(f'/event/{regform.event_id}/manage/registration/{regform.id}/registrations/'
                               f'{holders[1].id}/withdraw', headers={'X-CSRF-Token': CSRF})
    assert resp.status_code == 200
    db.session.expire_all()
    assert zack.state == RegistrationState.complete
    assert wanda.state == RegistrationState.waitlisted
    assert wanda.waitlist_position == 1
    assert xavier.waitlist_position == 2


def test_positions_reflect_priority(db, manager_client, regform):
    _holders, (wanda, xavier, yolanda, zack) = _setup_full(db, regform)
    assert _set_priority(manager_client, yolanda, '1').status_code == 200
    db.session.expire_all()
    assert [r.waitlist_position for r in (yolanda, wanda, xavier, zack)] == [1, 2, 3, 4]

    resp = manager_client.get(f'/event/{regform.event_id}/registrations/{regform.id}/',
                              query_string={'token': xavier.uuid})
    assert resp.status_code == 200
    text = _text(resp)
    assert 'waiting list' in text.lower()
    assert re.search(r'(position|#|number|no\.)\W{0,5}3\b', text, re.IGNORECASE)

    # without priority, a registration goes back to its place in the order of arrival
    assert _set_priority(manager_client, yolanda, '0').status_code == 200
    db.session.expire_all()
    assert [r.waitlist_position for r in (wanda, xavier, yolanda, zack)] == [1, 2, 3, 4]


def test_csv_export_has_priority_column(db, manager_client, regform):
    _holders, (wanda, xavier) = _setup_full(db, regform, waiting=('Wanda', 'Xavier'))
    assert _set_priority(manager_client, xavier, '1').status_code == 200
    resp = manager_client.get(f'/event/{regform.event_id}/manage/registration/{regform.id}/registrations/'
                              'registrations.csv')
    assert resp.status_code == 200
    content = resp.get_data(as_text=True).lstrip('﻿')
    rows = list(csv.DictReader(io.StringIO(content)))
    assert rows
    assert 'Priority' in rows[0]
    by_id = {int(row['ID']): row for row in rows}
    assert by_id[xavier.friendly_id]['Priority'].strip() != ''
    assert by_id[xavier.friendly_id]['Priority'].strip() != by_id[wanda.friendly_id]['Priority'].strip()
    assert by_id[xavier.friendly_id]['Waiting list position'].strip() == '1'
    assert by_id[wanda.friendly_id]['Waiting list position'].strip() == '2'
