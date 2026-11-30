# Hidden tests for Track S, step 6: waiting list on paid forms.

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
    set_feature_enabled(dummy_event, 'payment', True)
    regform = create_regform(dummy_event, start_dt=now_utc() - timedelta(days=1), require_captcha=False,
                             registration_limit=1, waiting_list_enabled=True, base_price=30)
    db.session.flush()
    return regform


@pytest.fixture
def manager_client(test_client, regform, dummy_user):
    regform.event.update_principal(dummy_user, full_access=True)
    with test_client.session_transaction() as sess:
        sess.set_session_user(dummy_user)
        sess['_csrf_token'] = CSRF
    return test_client


def _add(db, regform, name, state, minutes_ago, **kwargs):
    reg = Registration(first_name=name, last_name='Test', email=f'{name.lower()}@example.test', state=state,
                       currency='USD', base_price=30, submitted_dt=now_utc() - timedelta(minutes=minutes_ago),
                       **kwargs)
    regform.registrations.append(reg)
    db.session.flush()
    return reg


def _expire():
    from indico.modules.events.registration.tasks import expire_waitlist_offers
    expire_waitlist_offers()


def _withdraw(client, reg):
    return client.post(f'/event/{reg.event_id}/manage/registration/{reg.registration_form_id}/registrations/'
                       f'{reg.id}/withdraw', headers={'X-CSRF-Token': CSRF})


def test_default_payment_delay(db, regform):
    assert regform.waitlist_payment_hours == 48


def test_promotion_sets_payment_deadline(db, manager_client, regform):
    regform.waitlist_payment_hours = 24
    holder = _add(db, regform, 'Holder', RegistrationState.complete, 100)
    wanda = _add(db, regform, 'Wanda', RegistrationState.waitlisted, 10)
    assert _withdraw(manager_client, holder).status_code == 200
    db.session.expire_all()
    assert wanda.state == RegistrationState.unpaid
    assert getattr(wanda, 'payment_deadline_dt', None) is not None
    expected = now_utc() + timedelta(hours=24)
    assert abs((wanda.payment_deadline_dt - expected).total_seconds()) < 600


def test_expired_offer_is_withdrawn_and_next_promoted(db, regform):
    wanda = _add(db, regform, 'Wanda', RegistrationState.unpaid, 100,
                 payment_deadline_dt=now_utc() - timedelta(minutes=5))
    xavier = _add(db, regform, 'Xavier', RegistrationState.waitlisted, 50)
    yolanda = _add(db, regform, 'Yolanda', RegistrationState.waitlisted, 40)
    _expire()
    db.session.expire_all()
    assert wanda.state == RegistrationState.withdrawn
    assert xavier.state == RegistrationState.unpaid
    assert xavier.payment_deadline_dt is not None
    assert xavier.payment_deadline_dt > now_utc() + timedelta(hours=47)
    assert yolanda.state == RegistrationState.waitlisted
    assert yolanda.waitlist_position == 1


def test_offer_before_deadline_is_kept(db, regform):
    wanda = _add(db, regform, 'Wanda', RegistrationState.unpaid, 100,
                 payment_deadline_dt=now_utc() + timedelta(hours=3))
    xavier = _add(db, regform, 'Xavier', RegistrationState.waitlisted, 50)
    _expire()
    db.session.expire_all()
    assert wanda.state == RegistrationState.unpaid
    assert xavier.state == RegistrationState.waitlisted


def test_paid_offer_is_not_withdrawn(db, manager_client, regform):
    wanda = _add(db, regform, 'Wanda', RegistrationState.unpaid, 100,
                 payment_deadline_dt=now_utc() + timedelta(minutes=30))
    xavier = _add(db, regform, 'Xavier', RegistrationState.waitlisted, 50)
    resp = manager_client.post(f'/event/{wanda.event_id}/manage/registration/{regform.id}/registrations/{wanda.id}'
                               '/toggle-payment', data={'pay': '1'}, headers={'X-CSRF-Token': CSRF})
    assert resp.status_code == 200
    db.session.expire_all()
    assert wanda.state == RegistrationState.complete
    if wanda.payment_deadline_dt is not None:
        wanda.payment_deadline_dt = now_utc() - timedelta(minutes=5)
        db.session.flush()
    _expire()
    db.session.expire_all()
    assert wanda.state == RegistrationState.complete
    assert wanda.is_paid
    assert xavier.state == RegistrationState.waitlisted


def test_transfer_keeps_payment_state(db, manager_client, regform):
    regform.registration_limit = 5
    olga = _add(db, regform, 'Olga', RegistrationState.unpaid, 100)
    resp = manager_client.post(f'/event/{olga.event_id}/manage/registration/{regform.id}/registrations/{olga.id}'
                               '/toggle-payment', data={'pay': '1'}, headers={'X-CSRF-Token': CSRF})
    assert resp.status_code == 200
    db.session.expire_all()
    assert olga.state == RegistrationState.complete
    transaction = olga.transaction
    assert olga.is_paid

    resp = manager_client.post(f'/event/{olga.event_id}/registrations/{regform.id}/transfer',
                               data={'first_name': 'Rita', 'last_name': 'Recipient', 'email': 'rita@example.test'},
                               query_string={'token': olga.uuid}, headers={'X-CSRF-Token': CSRF})
    assert resp.status_code == 200
    transfer = RegistrationTransfer.query.filter_by(registration=olga, state=RegistrationTransferState.pending).one()
    resp = manager_client.post(f'/event/{olga.event_id}/manage/registration/{regform.id}/transfers/{transfer.id}'
                               '/approve', headers={'X-CSRF-Token': CSRF})
    assert resp.status_code == 200
    db.session.expire_all()
    assert olga.email == 'rita@example.test'
    assert olga.state == RegistrationState.complete
    assert olga.is_paid
    assert olga.transaction == transaction
