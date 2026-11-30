# Hidden bench tests: rejecting an already approved registration from the registration list.

import pytest

from indico.modules.events.features.util import set_feature_enabled
from indico.modules.events.registration.models.registrations import RegistrationState
from indico.web.flask.util import url_for


pytest_plugins = 'indico.modules.events.registration.testing.fixtures'
pytestmark = pytest.mark.usefixtures('no_csrf_check')

CSRF_TOKEN = '00000000-0000-4000-8000-000000000000'


def _reject(test_client, user, regform, registrations):
    set_feature_enabled(regform.event, 'registration', True)
    with test_client.session_transaction() as sess:
        sess.set_session_user(user)
        sess['_csrf_token'] = CSRF_TOKEN
    url = url_for('event_registration.registrations_reject', regform)
    return test_client.post(url, data={
        'csrf_token': CSRF_TOKEN,
        'submitted': '1',
        'rejection_reason': 'No more seats',
        'registration_id': [str(r.id) for r in registrations],
    })


@pytest.fixture
def manager(create_user):
    return create_user(1001, first_name='Event', last_name='Manager', admin=True)


def test_reject_approved_registration(db, test_client, manager, dummy_regform, dummy_reg, smtp):
    dummy_regform.moderation_enabled = True
    assert dummy_reg.state == RegistrationState.complete
    db.session.flush()

    resp = _reject(test_client, manager, dummy_regform, [dummy_reg])
    assert resp.status_code < 500
    assert resp.status_code != 404
    db.session.expire_all()
    if dummy_reg.state == RegistrationState.rejected:
        # the registration was actually rejected: the registrant gets the rejection email
        assert any('1337@example.test' in str(m['To']) for m in smtp.outbox)
        return
    # otherwise the user must not be told the rejection succeeded
    assert dummy_reg.state == RegistrationState.complete
    if resp.status_code == 200 and resp.is_json:
        flashed = resp.json.get('flashed_messages') or ''
        assert 'success-message-box' not in flashed
        assert 'message-box' in flashed


def test_reject_pending_registration(db, test_client, manager, dummy_regform, dummy_reg, smtp):
    dummy_regform.moderation_enabled = True
    dummy_reg.state = RegistrationState.pending
    db.session.flush()

    resp = _reject(test_client, manager, dummy_regform, [dummy_reg])
    assert resp.status_code == 200
    db.session.expire_all()
    assert dummy_reg.state == RegistrationState.rejected
