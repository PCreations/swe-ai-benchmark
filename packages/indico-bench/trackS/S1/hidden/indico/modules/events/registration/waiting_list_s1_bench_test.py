# Hidden tests for Track S, step 1: waiting list when a form is full.

import re
from datetime import timedelta

import pytest

from indico.modules.events.features.util import set_feature_enabled
from indico.modules.events.registration.models.items import PersonalDataType
from indico.modules.events.registration.models.registrations import Registration, RegistrationState
from indico.testing.util import extract_emails
from indico.util.date_time import now_utc


pytest_plugins = 'indico.modules.events.registration.testing.fixtures'


@pytest.fixture
def open_regform(db, smtp, dummy_event, create_regform):
    set_feature_enabled(dummy_event, 'registration', True)
    regform = create_regform(dummy_event, start_dt=now_utc() - timedelta(days=1), require_captcha=False)
    db.session.flush()
    return regform


def _csrf(client):
    with client.session_transaction() as sess:
        sess['_csrf_token'] = '11111111-2222-3333-4444-555555555555'
    return '11111111-2222-3333-4444-555555555555'


def _register(client, regform, first_name, last_name, email):
    data = {}
    for pd_type, value in ((PersonalDataType.first_name, first_name), (PersonalDataType.last_name, last_name),
                           (PersonalDataType.email, email)):
        data[regform.get_personal_data_field(pd_type).html_field_name] = value
    resp = client.post(f'/event/{regform.event_id}/registrations/{regform.id}/', json=data,
                       headers={'X-CSRF-Token': _csrf(client)})
    return resp


def _get_reg(regform, email):
    return Registration.query.filter_by(registration_form=regform, email=email, is_deleted=False).one()


def _fill(db, regform, n):
    for i in range(n):
        regform.registrations.append(Registration(first_name='Seat', last_name=f'Holder{i}', email=f'seat{i}@example.test',
                                                  state=RegistrationState.complete, currency='USD',
                                                  submitted_dt=now_utc() - timedelta(days=2)))
    db.session.flush()


def _text(mail):
    body = mail.get_body(('html', 'plain')).get_content()
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', body))


def test_full_form_with_waiting_list_accepts_waitlisted_registrations(db, test_client, open_regform):
    open_regform.registration_limit = 1
    open_regform.waiting_list_enabled = True
    _fill(db, open_regform, 1)

    resp = _register(test_client, open_regform, 'Alice', 'Waiting', 'alice@example.test')
    assert resp.status_code == 200
    resp = _register(test_client, open_regform, 'Bob', 'Waiting', 'bob@example.test')
    assert resp.status_code == 200

    alice = _get_reg(open_regform, 'alice@example.test')
    bob = _get_reg(open_regform, 'bob@example.test')
    assert alice.state == RegistrationState.waitlisted
    assert bob.state == RegistrationState.waitlisted
    assert alice.waitlist_position == 1
    assert bob.waitlist_position == 2


def test_waiting_list_not_used_while_seats_are_free(db, test_client, open_regform):
    open_regform.registration_limit = 2
    open_regform.waiting_list_enabled = True
    _fill(db, open_regform, 1)

    assert _register(test_client, open_regform, 'Carol', 'Seated', 'carol@example.test').status_code == 200
    carol = _get_reg(open_regform, 'carol@example.test')
    assert carol.state == RegistrationState.complete
    assert carol.waitlist_position is None

    # now the form is full: the next one waits
    assert _register(test_client, open_regform, 'Dave', 'Waiting', 'dave@example.test').status_code == 200
    assert _get_reg(open_regform, 'dave@example.test').state == RegistrationState.waitlisted


def test_full_form_without_waiting_list_still_refuses(db, test_client, open_regform):
    open_regform.registration_limit = 1
    _fill(db, open_regform, 1)
    assert not open_regform.waiting_list_enabled

    resp = _register(test_client, open_regform, 'Eve', 'Refused', 'eve@example.test')
    assert resp.status_code != 200
    assert not Registration.query.filter_by(registration_form=open_regform, email='eve@example.test').has_rows()


def test_waitlisted_registrations_do_not_take_seats(db, test_client, open_regform):
    open_regform.registration_limit = 1
    open_regform.waiting_list_enabled = True
    _fill(db, open_regform, 1)
    assert _register(test_client, open_regform, 'Fay', 'Waiting', 'fay@example.test').status_code == 200
    assert _get_reg(open_regform, 'fay@example.test').state == RegistrationState.waitlisted
    db.session.expire(open_regform)
    assert open_regform.active_registration_count == 1


def test_confirmation_email_mentions_waiting_list_position(db, smtp, test_client, open_regform):
    open_regform.registration_limit = 1
    open_regform.waiting_list_enabled = True
    _fill(db, open_regform, 1)
    _register(test_client, open_regform, 'Gina', 'First', 'gina@example.test')
    smtp.outbox.clear()

    assert _register(test_client, open_regform, 'Hugo', 'Second', 'hugo@example.test').status_code == 200
    mail = extract_emails(smtp, one=True, to='hugo@example.test')
    text = _text(mail)
    assert 'waiting list' in text.lower()
    assert re.search(r'(position|#|number|no\.)\W{0,5}2\b', text, re.IGNORECASE)


def test_registration_page_shows_waiting_list_position(db, test_client, open_regform):
    open_regform.registration_limit = 1
    open_regform.waiting_list_enabled = True
    _fill(db, open_regform, 1)
    _register(test_client, open_regform, 'Ivy', 'First', 'ivy@example.test')
    _register(test_client, open_regform, 'Jack', 'Second', 'jack@example.test')
    jack = _get_reg(open_regform, 'jack@example.test')

    resp = test_client.get(f'/event/{open_regform.event_id}/registrations/{open_regform.id}/',
                           query_string={'token': jack.uuid})
    assert resp.status_code == 200
    text = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', resp.get_data(as_text=True)))
    assert 'waiting list' in text.lower()
    assert re.search(r'(position|#|number|no\.)\W{0,5}2\b', text, re.IGNORECASE)


def test_manager_enables_waiting_list_in_form_settings(db, test_client, open_regform, dummy_user):
    open_regform.event.update_principal(dummy_user, full_access=True)
    with test_client.session_transaction() as sess:
        sess.set_session_user(dummy_user)
    data = {
        'csrf_token': _csrf(test_client),
        'title': open_regform.title,
        'currency': 'USD',
        'modification_mode': 'not_allowed',
        'limit_registrations': 'y',
        'registration_limit': '10',
        'waiting_list_enabled': 'y',
    }
    resp = test_client.post(f'/event/{open_regform.event_id}/manage/registration/{open_regform.id}/edit', data=data)
    assert resp.status_code == 302
    db.session.expire(open_regform)
    assert open_regform.registration_limit == 10
    assert open_regform.waiting_list_enabled


def test_manager_registration_list_shows_waiting_list_state(db, test_client, open_regform, dummy_user):
    open_regform.registration_limit = 1
    open_regform.waiting_list_enabled = True
    _fill(db, open_regform, 1)
    _register(test_client, open_regform, 'Kim', 'Waiting', 'kim@example.test')
    open_regform.event.update_principal(dummy_user, full_access=True)
    with test_client.session_transaction() as sess:
        sess.set_session_user(dummy_user)
    resp = test_client.get(f'/event/{open_regform.event_id}/manage/registration/{open_regform.id}/registrations/')
    assert resp.status_code == 200
    assert 'On waiting list' in resp.get_data(as_text=True)
