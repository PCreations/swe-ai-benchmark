# Hidden tests for Track S, step 5: seat transfer rules.

from datetime import timedelta

import pytest

from indico.modules.events.features.util import set_feature_enabled
from indico.modules.events.registration.models.registrations import Registration, RegistrationState
from indico.modules.events.registration.models.transfers import RegistrationTransfer, RegistrationTransferState
from indico.util.date_time import now_utc


pytest_plugins = 'indico.modules.events.registration.testing.fixtures'

CSRF = '11111111-2222-3333-4444-555555555555'


@pytest.fixture
def regform(db, smtp, dummy_event, create_regform):
    set_feature_enabled(dummy_event, 'registration', True)
    regform = create_regform(dummy_event, start_dt=now_utc() - timedelta(days=1), require_captcha=False,
                             registration_limit=10, waiting_list_enabled=True)
    db.session.flush()
    return regform


def _session(client, user=None):
    with client.session_transaction() as sess:
        if user is not None:
            sess.set_session_user(user)
        sess['_csrf_token'] = CSRF


def _add(db, regform, name, state=RegistrationState.complete):
    reg = Registration(first_name=name, last_name='Test', email=f'{name.lower()}@example.test', state=state,
                       currency='USD')
    regform.registrations.append(reg)
    db.session.flush()
    return reg


def _request(client, reg, first_name='Rita', last_name='Recipient', email='rita@example.test'):
    _session(client)
    regform = reg.registration_form
    return client.post(f'/event/{regform.event_id}/registrations/{regform.id}/transfer',
                       data={'first_name': first_name, 'last_name': last_name, 'email': email},
                       query_string={'token': reg.uuid}, headers={'X-CSRF-Token': CSRF})


def _transfers(reg):
    return RegistrationTransfer.query.filter_by(registration=reg).all()


def test_transfer_deadline(db, test_client, regform):
    olga = _add(db, regform, 'Olga')
    regform.transfer_deadline = now_utc() - timedelta(hours=1)
    db.session.flush()
    resp = _request(test_client, olga)
    assert resp.status_code == 400
    assert not _transfers(olga)

    regform.transfer_deadline = now_utc() + timedelta(days=3)
    db.session.flush()
    resp = _request(test_client, olga)
    assert resp.status_code == 200
    assert resp.json['success'] is True
    assert len(_transfers(olga)) == 1


@pytest.mark.parametrize('state', (RegistrationState.waitlisted, RegistrationState.pending,
                                   RegistrationState.unpaid))
def test_only_completed_registrations_can_be_transferred(db, test_client, regform, state):
    reg = _add(db, regform, 'Olga', state=state)
    resp = _request(test_client, reg)
    assert resp.status_code == 400
    assert not _transfers(reg)


def test_recipient_already_registered(db, test_client, regform):
    olga = _add(db, regform, 'Olga')
    _add(db, regform, 'Rita', state=RegistrationState.pending)
    resp = _request(test_client, olga, email='RITA@Example.test')
    assert resp.status_code == 400
    resp = _request(test_client, olga, email='olga@example.test')
    assert resp.status_code == 400
    assert not _transfers(olga)


def test_withdrawn_registration_does_not_block_recipient(db, test_client, regform):
    olga = _add(db, regform, 'Olga')
    _add(db, regform, 'Rita', state=RegistrationState.withdrawn)
    resp = _request(test_client, olga)
    assert resp.status_code == 200
    assert len(_transfers(olga)) == 1


def test_one_pending_transfer_at_a_time(db, test_client, regform, dummy_user):
    olga = _add(db, regform, 'Olga')
    assert _request(test_client, olga).status_code == 200
    resp = _request(test_client, olga, first_name='Sam', last_name='Other', email='sam@example.test')
    assert resp.status_code == 400
    (transfer,) = _transfers(olga)
    assert transfer.email == 'rita@example.test'

    regform.event.update_principal(dummy_user, full_access=True)
    _session(test_client, dummy_user)
    resp = test_client.post(f'/event/{regform.event_id}/manage/registration/{regform.id}/transfers/{transfer.id}'
                            '/reject', headers={'X-CSRF-Token': CSRF})
    assert resp.status_code == 200
    with test_client.session_transaction() as sess:
        sess.clear()
    resp = _request(test_client, olga, first_name='Sam', last_name='Other', email='sam@example.test')
    assert resp.status_code == 200
    assert len(_transfers(olga)) == 2


def test_approval_refused_if_recipient_registered_meanwhile(db, test_client, regform, dummy_user):
    olga = _add(db, regform, 'Olga')
    assert _request(test_client, olga).status_code == 200
    (transfer,) = _transfers(olga)
    _add(db, regform, 'Rita')

    regform.event.update_principal(dummy_user, full_access=True)
    _session(test_client, dummy_user)
    resp = test_client.post(f'/event/{regform.event_id}/manage/registration/{regform.id}/transfers/{transfer.id}'
                            '/approve', headers={'X-CSRF-Token': CSRF})
    assert resp.status_code == 400
    db.session.expire_all()
    assert transfer.state == RegistrationTransferState.pending
    assert olga.email == 'olga@example.test'
    assert olga.first_name == 'Olga'
