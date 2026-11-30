# Hidden tests for Track S, step 7: waiting list reporting.

import csv
import io
import re
import zipfile
from datetime import timedelta

import pytest

from indico.modules.events.features.util import set_feature_enabled
from indico.modules.events.registration.models.registrations import Registration, RegistrationState
from indico.util.date_time import now_utc


pytest_plugins = 'indico.modules.events.registration.testing.fixtures'

CSRF = '11111111-2222-3333-4444-555555555555'


@pytest.fixture
def regform(db, dummy_event, create_regform):
    set_feature_enabled(dummy_event, 'registration', True)
    regform = create_regform(dummy_event, start_dt=now_utc() - timedelta(days=1), require_captcha=False,
                             registration_limit=5, waiting_list_enabled=True)
    db.session.flush()
    return regform


def _add(db, regform, name, state, minutes_ago):
    reg = Registration(first_name=name, last_name='Test', email=f'{name.lower()}@example.test', state=state,
                       currency='USD', submitted_dt=now_utc() - timedelta(minutes=minutes_ago))
    regform.registrations.append(reg)
    db.session.flush()
    return reg


def _populate(db, regform, holders=2, waiting=3):
    seated = [_add(db, regform, f'Holder{i}', RegistrationState.complete, 200 + i) for i in range(holders)]
    queue = [_add(db, regform, f'Waiting{i}', RegistrationState.waitlisted, 100 - i) for i in range(waiting)]
    return seated, queue


def _manager(client, regform, user):
    regform.event.update_principal(user, full_access=True)
    with client.session_transaction() as sess:
        sess.set_session_user(user)
        sess['_csrf_token'] = CSRF


def _text(resp):
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', resp.get_data(as_text=True)))


def test_csv_export_has_waiting_list_position(db, test_client, regform, dummy_user):
    seated, queue = _populate(db, regform, holders=2, waiting=2)
    _manager(test_client, regform, dummy_user)
    resp = test_client.get(f'/event/{regform.event_id}/manage/registration/{regform.id}/registrations/'
                           'registrations.csv')
    assert resp.status_code == 200
    content = resp.get_data(as_text=True).lstrip('﻿')
    rows = list(csv.DictReader(io.StringIO(content)))
    assert rows
    assert 'Waiting list position' in rows[0]
    by_id = {int(row['ID']): row['Waiting list position'].strip() for row in rows}
    assert by_id[queue[0].friendly_id] == '1'
    assert by_id[queue[1].friendly_id] == '2'
    assert by_id[seated[0].friendly_id] == ''
    assert by_id[seated[1].friendly_id] == ''


def test_excel_export_has_waiting_list_position(db, test_client, regform, dummy_user):
    _populate(db, regform, holders=1, waiting=2)
    _manager(test_client, regform, dummy_user)
    resp = test_client.get(f'/event/{regform.event_id}/manage/registration/{regform.id}/registrations/'
                           'registrations.xlsx')
    assert resp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(resp.data)) as zf:
        xml = ''.join(zf.read(name).decode() for name in zf.namelist() if name.endswith('.xml'))
    assert 'Waiting list position' in xml


def test_management_form_list_shows_waiting_list_count(db, test_client, regform, dummy_user):
    _populate(db, regform, holders=2, waiting=3)
    _manager(test_client, regform, dummy_user)
    resp = test_client.get(f'/event/{regform.event_id}/manage/registration/')
    assert resp.status_code == 200
    text = _text(resp)
    assert '3 on the waiting list' in text
    assert re.search(r'\b2 ?/ ?5\b', text)


def test_public_page_shows_waiting_list_count_when_published(db, test_client, regform):
    _populate(db, regform, holders=5, waiting=3)
    regform.publish_registration_count = True
    db.session.flush()
    resp = test_client.get(f'/event/{regform.event_id}/registrations/{regform.id}/')
    assert resp.status_code == 200
    assert '3 on the waiting list' in _text(resp)


def test_public_page_hides_waiting_list_count_when_not_published(db, test_client, regform):
    _populate(db, regform, holders=5, waiting=3)
    regform.publish_registration_count = False
    db.session.flush()
    resp = test_client.get(f'/event/{regform.event_id}/registrations/{regform.id}/')
    assert resp.status_code == 200
    assert not re.search(r'\d+ on the waiting list', _text(resp))
