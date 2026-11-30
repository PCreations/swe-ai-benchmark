# Hidden tests for Track S, step 3: managers handle the waiting list by hand.

from datetime import timedelta

import pytest

from indico.modules.events.features.util import set_feature_enabled
from indico.modules.events.registration.models.registrations import Registration, RegistrationState
from indico.testing.util import extract_emails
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


def _waiting(db, regform, names=('Wanda', 'Xavier', 'Yolanda')):
    return [_add(db, regform, name, RegistrationState.waitlisted, 50 - i) for i, name in enumerate(names)]


def _url(reg, action):
    return (f'/event/{reg.event_id}/manage/registration/{reg.registration_form_id}/registrations/{reg.id}'
            f'/waitlist/{action}')


def _post(client, reg, action, **data):
    return client.post(_url(reg, action), data=data, headers={'X-CSRF-Token': CSRF})


def _seat_holders(regform):
    return [r for r in regform.registrations
            if not r.is_deleted and r.state in (RegistrationState.complete, RegistrationState.pending,
                                                RegistrationState.unpaid)]


def test_promote_out_of_order_with_free_seat(db, smtp, manager_client, regform):
    _add(db, regform, 'Holder', RegistrationState.complete, 100)
    wanda, xavier, yolanda = _waiting(db, regform)

    resp = _post(manager_client, yolanda, 'promote')
    assert resp.status_code == 200
    assert resp.json['success'] is True
    db.session.expire_all()
    assert yolanda.state == RegistrationState.complete
    assert yolanda.waitlist_position is None
    assert wanda.waitlist_position == 1
    assert xavier.waitlist_position == 2
    mails = extract_emails(smtp, to='yolanda@example.test')
    assert any('waiting list' in mail['Subject'].lower() for mail in mails)


def test_promote_without_free_seat_needs_force(db, manager_client, regform):
    _add(db, regform, 'HolderA', RegistrationState.complete, 100)
    _add(db, regform, 'HolderB', RegistrationState.complete, 99)
    wanda, xavier, yolanda = _waiting(db, regform)

    resp = _post(manager_client, xavier, 'promote')
    assert resp.status_code == 400
    db.session.expire_all()
    assert xavier.state == RegistrationState.waitlisted
    assert xavier.waitlist_position == 2

    resp = _post(manager_client, xavier, 'promote', force='1')
    assert resp.status_code == 200
    assert resp.json['success'] is True
    db.session.expire_all()
    assert xavier.state == RegistrationState.complete
    assert len(_seat_holders(regform)) == 3
    assert wanda.waitlist_position == 1
    assert yolanda.waitlist_position == 2


def test_promote_on_moderated_form_gives_pending(db, manager_client, regform):
    regform.moderation_enabled = True
    (wanda,) = _waiting(db, regform, ('Wanda',))
    resp = _post(manager_client, wanda, 'promote')
    assert resp.status_code == 200
    db.session.expire_all()
    assert wanda.state == RegistrationState.pending


def test_demote_goes_to_end_and_frees_seat_for_head(db, manager_client, regform):
    holder_a = _add(db, regform, 'HolderA', RegistrationState.complete, 100)
    holder_b = _add(db, regform, 'HolderB', RegistrationState.complete, 99)
    wanda, xavier = _waiting(db, regform, ('Wanda', 'Xavier'))

    resp = _post(manager_client, holder_a, 'demote')
    assert resp.status_code == 200
    assert resp.json['success'] is True
    db.session.expire_all()
    assert holder_a.state == RegistrationState.waitlisted
    assert wanda.state == RegistrationState.complete
    assert holder_b.state == RegistrationState.complete
    assert xavier.waitlist_position == 1
    assert holder_a.waitlist_position == 2


def test_invalid_waitlist_actions_are_refused(db, manager_client, regform):
    holder = _add(db, regform, 'Holder', RegistrationState.complete, 100)
    gone = _add(db, regform, 'Gone', RegistrationState.withdrawn, 90)
    (wanda,) = _waiting(db, regform, ('Wanda',))

    assert _post(manager_client, holder, 'promote').status_code == 400
    assert _post(manager_client, wanda, 'demote').status_code == 400
    assert _post(manager_client, gone, 'demote').status_code == 400
    db.session.expire_all()
    assert holder.state == RegistrationState.complete
    assert wanda.state == RegistrationState.waitlisted
    assert gone.state == RegistrationState.withdrawn


def test_waitlist_actions_require_manager(db, test_client, regform, create_user):
    (wanda,) = _waiting(db, regform, ('Wanda',))
    with test_client.session_transaction() as sess:
        sess.set_session_user(create_user(4242))
        sess['_csrf_token'] = CSRF
    assert _post(test_client, wanda, 'promote').status_code == 403
    db.session.expire_all()
    assert wanda.state == RegistrationState.waitlisted
