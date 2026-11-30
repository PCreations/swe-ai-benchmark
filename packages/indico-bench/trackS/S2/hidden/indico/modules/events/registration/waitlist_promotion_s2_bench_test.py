# Hidden tests for Track S, step 2: automatic promotion from the waiting list.

from datetime import timedelta

import pytest

from indico.modules.events.features.util import set_feature_enabled
from indico.modules.events.registration.models.registrations import Registration, RegistrationState
from indico.modules.logs.models.entries import EventLogEntry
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


def _login(client, user=None):
    with client.session_transaction() as sess:
        if user is not None:
            sess.set_session_user(user)
        sess['_csrf_token'] = CSRF


def _manager(client, regform, user):
    regform.event.update_principal(user, full_access=True)
    _login(client, user)


def _add(db, regform, name, state, minutes_ago, **kwargs):
    reg = Registration(first_name=name, last_name='Test', email=f'{name.lower()}@example.test', state=state,
                       currency='USD', submitted_dt=now_utc() - timedelta(minutes=minutes_ago), **kwargs)
    regform.registrations.append(reg)
    db.session.flush()
    return reg


def _setup_full(db, regform, holder_state=RegistrationState.complete):
    holders = [_add(db, regform, f'Holder{i}', holder_state, 100 + i) for i in range(2)]
    waiting = [_add(db, regform, name, RegistrationState.waitlisted, 50 - i)
               for i, name in enumerate(('Wanda', 'Xavier', 'Yolanda'))]
    return holders, waiting


def _refresh(db, *regs):
    db.session.expire_all()
    return regs


def test_withdrawal_promotes_head_of_waiting_list(db, test_client, regform):
    holders, (wanda, xavier, yolanda) = _setup_full(db, regform)
    _login(test_client)
    resp = test_client.post(f'/event/{regform.event_id}/registrations/{regform.id}/withdraw',
                            query_string={'token': holders[0].uuid}, headers={'X-CSRF-Token': CSRF})
    assert resp.status_code < 400
    _refresh(db)
    assert holders[0].state == RegistrationState.withdrawn
    assert wanda.state == RegistrationState.complete
    assert wanda.waitlist_position is None
    assert xavier.state == RegistrationState.waitlisted
    assert xavier.waitlist_position == 1
    assert yolanda.waitlist_position == 2


def test_manager_withdrawal_sends_promotion_email(db, smtp, test_client, regform, dummy_user):
    holders, (wanda, xavier, yolanda) = _setup_full(db, regform)
    _manager(test_client, regform, dummy_user)
    resp = test_client.post(f'/event/{regform.event_id}/manage/registration/{regform.id}/registrations/'
                            f'{holders[1].id}/withdraw', headers={'X-CSRF-Token': CSRF})
    assert resp.status_code == 200
    _refresh(db)
    assert wanda.state == RegistrationState.complete
    mails = extract_emails(smtp, to='wanda@example.test')
    assert any('waiting list' in mail['Subject'].lower() for mail in mails)


def test_raising_capacity_promotes_as_many_as_free_seats(db, test_client, regform, dummy_user):
    holders, (wanda, xavier, yolanda) = _setup_full(db, regform)
    _manager(test_client, regform, dummy_user)
    data = {
        'csrf_token': CSRF,
        'title': regform.title,
        'currency': 'USD',
        'modification_mode': 'not_allowed',
        'limit_registrations': 'y',
        'registration_limit': '4',
        'waiting_list_enabled': 'y',
    }
    resp = test_client.post(f'/event/{regform.event_id}/manage/registration/{regform.id}/edit', data=data)
    assert resp.status_code == 302
    _refresh(db)
    assert regform.registration_limit == 4
    assert wanda.state == RegistrationState.complete
    assert xavier.state == RegistrationState.complete
    assert yolanda.state == RegistrationState.waitlisted
    assert yolanda.waitlist_position == 1


def test_rejection_on_moderated_form_promotes_to_pending(db, test_client, regform, dummy_user):
    regform.moderation_enabled = True
    holders, (wanda, xavier, yolanda) = _setup_full(db, regform, holder_state=RegistrationState.pending)
    _manager(test_client, regform, dummy_user)
    resp = test_client.post(f'/event/{regform.event_id}/manage/registration/{regform.id}/registrations/reject',
                            data={'csrf_token': CSRF, 'registration_id': [holders[0].id], 'rejection_reason': '', 'submitted': 'y'})
    assert resp.status_code == 200
    _refresh(db)
    assert holders[0].state == RegistrationState.rejected
    assert wanda.state == RegistrationState.pending
    assert xavier.state == RegistrationState.waitlisted
    assert xavier.waitlist_position == 1


def test_deletion_promotes_and_logs(db, test_client, regform, dummy_user):
    holders, (wanda, xavier, yolanda) = _setup_full(db, regform)
    _manager(test_client, regform, dummy_user)
    entries_before = {e.id for e in EventLogEntry.query.filter_by(event_id=regform.event_id)}
    resp = test_client.post(f'/event/{regform.event_id}/manage/registration/{regform.id}/registrations/delete',
                            data={'csrf_token': CSRF, 'registration_id': [holders[0].id]})
    assert resp.status_code == 200
    _refresh(db)
    assert holders[0].is_deleted
    assert wanda.state == RegistrationState.complete
    assert xavier.waitlist_position == 1
    new_entries = [e for e in EventLogEntry.query.filter_by(event_id=regform.event_id) if e.id not in entries_before]
    assert any('Wanda' in e.summary or 'Wanda' in str(e.data) for e in new_entries)


def test_paid_form_promotes_to_unpaid(db, test_client, regform, dummy_user):
    set_feature_enabled(regform.event, 'payment', True)
    regform.base_price = 25
    holders = [_add(db, regform, f'Holder{i}', RegistrationState.complete, 100 + i) for i in range(2)]
    wanda = _add(db, regform, 'Wanda', RegistrationState.waitlisted, 10, base_price=25)
    _manager(test_client, regform, dummy_user)
    resp = test_client.post(f'/event/{regform.event_id}/manage/registration/{regform.id}/registrations/'
                            f'{holders[0].id}/withdraw', headers={'X-CSRF-Token': CSRF})
    assert resp.status_code == 200
    _refresh(db)
    assert wanda.state == RegistrationState.unpaid


def test_withdrawing_waitlisted_registration_promotes_nobody(db, test_client, regform):
    holders, (wanda, xavier, yolanda) = _setup_full(db, regform)
    _login(test_client)
    resp = test_client.post(f'/event/{regform.event_id}/registrations/{regform.id}/withdraw',
                            query_string={'token': wanda.uuid}, headers={'X-CSRF-Token': CSRF})
    assert resp.status_code < 400
    _refresh(db)
    assert wanda.state == RegistrationState.withdrawn
    assert xavier.state == RegistrationState.waitlisted
    assert xavier.waitlist_position == 1
    assert yolanda.waitlist_position == 2
    assert all(h.state == RegistrationState.complete for h in holders)
