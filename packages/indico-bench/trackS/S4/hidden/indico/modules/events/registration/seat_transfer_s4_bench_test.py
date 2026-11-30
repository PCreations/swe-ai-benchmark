# Hidden tests for Track S, step 4: seat transfer requests.

from datetime import timedelta

import pytest

from indico.modules.events.features.util import set_feature_enabled
from indico.modules.events.registration.models.items import PersonalDataType
from indico.modules.events.registration.models.registrations import Registration, RegistrationState
from indico.testing.util import extract_emails
from indico.util.date_time import now_utc


pytest_plugins = 'indico.modules.events.registration.testing.fixtures'

CSRF = '11111111-2222-3333-4444-555555555555'


@pytest.fixture
def regform(db, smtp, dummy_event, create_regform):
    set_feature_enabled(dummy_event, 'registration', True)
    regform = create_regform(dummy_event, start_dt=now_utc() - timedelta(days=1), require_captcha=False,
                             registration_limit=10)
    db.session.flush()
    return regform


def _models():
    # imported lazily: the module is part of the requested feature
    from indico.modules.events.registration.models.transfers import RegistrationTransfer, RegistrationTransferState
    return RegistrationTransfer, RegistrationTransferState


def _session(client, user=None):
    with client.session_transaction() as sess:
        if user is not None:
            sess.set_session_user(user)
        sess['_csrf_token'] = CSRF


def _register(client, regform, first_name, last_name, email):
    _session(client)
    data = {}
    for pd_type, value in ((PersonalDataType.first_name, first_name), (PersonalDataType.last_name, last_name),
                           (PersonalDataType.email, email)):
        data[regform.get_personal_data_field(pd_type).html_field_name] = value
    resp = client.post(f'/event/{regform.event_id}/registrations/{regform.id}/', json=data,
                       headers={'X-CSRF-Token': CSRF})
    assert resp.status_code == 200
    reg = Registration.query.filter_by(registration_form=regform, email=email, is_deleted=False).one()
    assert reg.state == RegistrationState.complete
    return reg


def _request(client, regform, token=None, **data):
    return client.post(f'/event/{regform.event_id}/registrations/{regform.id}/transfer', data=data,
                       query_string={'token': token} if token else {}, headers={'X-CSRF-Token': CSRF})


def _decide(client, transfer, action):
    regform = transfer.registration.registration_form
    return client.post(f'/event/{regform.event_id}/manage/registration/{regform.id}/transfers/{transfer.id}/{action}',
                       headers={'X-CSRF-Token': CSRF})


def _manager(client, regform, user):
    regform.event.update_principal(user, full_access=True)
    _session(client, user)


def _make_request(client, reg, first_name='Rita', last_name='Recipient', email='rita@example.test'):
    _session(client)
    resp = _request(client, reg.registration_form, token=reg.uuid, first_name=first_name, last_name=last_name,
                    email=email)
    assert resp.status_code == 200
    assert resp.json['success'] is True
    RegistrationTransfer = _models()[0]
    return RegistrationTransfer.query.filter_by(registration=reg).one()


def test_request_transfer_with_token(db, test_client, regform):
    reg = _register(test_client, regform, 'Olga', 'Owner', 'olga@example.test')
    before = now_utc()
    transfer = _make_request(test_client, reg)
    RegistrationTransferState = _models()[1]
    assert transfer.state == RegistrationTransferState.pending
    assert transfer.registration == reg
    assert (transfer.first_name, transfer.last_name, transfer.email) == ('Rita', 'Recipient', 'rita@example.test')
    assert transfer.requested_dt is not None
    assert transfer.requested_dt >= before - timedelta(minutes=1)
    db.session.expire_all()
    assert (reg.first_name, reg.last_name, reg.email) == ('Olga', 'Owner', 'olga@example.test')


def test_request_transfer_logged_in(db, test_client, regform, dummy_user):
    RegistrationTransfer, RegistrationTransferState = _models()  # noqa: N806
    reg = _register(test_client, regform, 'Olga', 'Owner', 'olga@example.test')
    reg.user = dummy_user
    db.session.flush()
    _session(test_client, dummy_user)
    resp = _request(test_client, regform, first_name='Rita', last_name='Recipient', email='rita@example.test')
    assert resp.status_code == 200
    assert resp.json['success'] is True
    assert RegistrationTransfer.query.filter_by(registration=reg, state=RegistrationTransferState.pending).has_rows()


def test_request_transfer_invalid_data_refused(db, test_client, regform):
    RegistrationTransfer, RegistrationTransferState = _models()  # noqa: N806
    reg = _register(test_client, regform, 'Olga', 'Owner', 'olga@example.test')
    resp = _request(test_client, regform, token=reg.uuid, first_name='Rita', last_name='', email='rita@example.test')
    assert resp.status_code == 400
    resp = _request(test_client, regform, token=reg.uuid, first_name='Rita', last_name='Recipient', email='not-an-email')
    assert resp.status_code == 400
    assert not RegistrationTransfer.query.filter_by(registration=reg).has_rows()


def test_request_transfer_requires_registration(db, test_client, regform):
    _register(test_client, regform, 'Olga', 'Owner', 'olga@example.test')
    resp = _request(test_client, regform, first_name='Rita', last_name='Recipient', email='rita@example.test')
    assert resp.status_code != 200
    RegistrationTransfer = _models()[0]
    assert not RegistrationTransfer.query.has_rows()


def test_approve_transfer(db, smtp, test_client, regform, dummy_user, create_user):
    RegistrationTransfer, RegistrationTransferState = _models()  # noqa: N806
    reg = _register(test_client, regform, 'Olga', 'Owner', 'olga@example.test')
    old_token = reg.uuid
    rita = create_user(777, first_name='Rita', last_name='Recipient', email='rita@example.test')
    transfer = _make_request(test_client, reg)
    smtp.outbox.clear()

    _manager(test_client, regform, dummy_user)
    resp = _decide(test_client, transfer, 'approve')
    assert resp.status_code == 200
    assert resp.json['success'] is True
    db.session.expire_all()
    assert transfer.state == RegistrationTransferState.approved
    assert (reg.first_name, reg.last_name, reg.email) == ('Rita', 'Recipient', 'rita@example.test')
    personal_data = reg.get_personal_data()
    assert personal_data['first_name'] == 'Rita'
    assert personal_data['last_name'] == 'Recipient'
    assert personal_data['email'] == 'rita@example.test'
    assert reg.user == rita
    assert reg.state == RegistrationState.complete
    extract_emails(smtp, required=True, to='olga@example.test')
    extract_emails(smtp, required=True, to='rita@example.test')

    _session(test_client)
    resp = test_client.get(f'/event/{regform.event_id}/registrations/{regform.id}/', query_string={'token': old_token})
    assert resp.status_code >= 400


def test_reject_transfer(db, smtp, test_client, regform, dummy_user):
    RegistrationTransfer, RegistrationTransferState = _models()  # noqa: N806
    reg = _register(test_client, regform, 'Olga', 'Owner', 'olga@example.test')
    transfer = _make_request(test_client, reg)
    smtp.outbox.clear()

    _manager(test_client, regform, dummy_user)
    resp = _decide(test_client, transfer, 'reject')
    assert resp.status_code == 200
    assert resp.json['success'] is True
    db.session.expire_all()
    assert transfer.state == RegistrationTransferState.rejected
    assert (reg.first_name, reg.last_name, reg.email) == ('Olga', 'Owner', 'olga@example.test')
    extract_emails(smtp, required=True, to='olga@example.test')
    assert not extract_emails(smtp, required=False, to='rita@example.test')


def test_decided_transfer_cannot_be_decided_again(db, test_client, regform, dummy_user):
    RegistrationTransfer, RegistrationTransferState = _models()  # noqa: N806
    reg = _register(test_client, regform, 'Olga', 'Owner', 'olga@example.test')
    transfer = _make_request(test_client, reg)
    _manager(test_client, regform, dummy_user)
    assert _decide(test_client, transfer, 'reject').status_code == 200
    assert _decide(test_client, transfer, 'approve').status_code == 400
    db.session.expire_all()
    assert transfer.state == RegistrationTransferState.rejected
    assert reg.email == 'olga@example.test'


def test_only_managers_decide(db, test_client, regform, create_user):
    RegistrationTransfer, RegistrationTransferState = _models()  # noqa: N806
    reg = _register(test_client, regform, 'Olga', 'Owner', 'olga@example.test')
    transfer = _make_request(test_client, reg)
    _session(test_client, create_user(4242))
    assert _decide(test_client, transfer, 'approve').status_code == 403
    db.session.expire_all()
    assert transfer.state == RegistrationTransferState.pending
    assert reg.email == 'olga@example.test'
