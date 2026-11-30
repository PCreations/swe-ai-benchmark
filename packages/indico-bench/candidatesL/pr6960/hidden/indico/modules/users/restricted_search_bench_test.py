# Hidden bench tests: ALLOW_PUBLIC_USER_SEARCH restricts user search and registration email checks.

import pytest

from indico.core.config import config
from indico.core.db import db
from indico.modules.events.features.util import set_feature_enabled


pytest_plugins = 'indico.modules.events.registration.testing.fixtures'


@pytest.fixture
def restricted(patch_indico_config):
    patch_indico_config('ALLOW_PUBLIC_USER_SEARCH', False)


@pytest.fixture
def regular_user(create_user):
    return create_user(10, first_name='Regular', last_name='User', email='regular@example.test')


@pytest.fixture
def other_user(create_user):
    return create_user(11, first_name='Other', last_name='Person', email='other.person@example.test')


@pytest.fixture
def regform(dummy_event, dummy_regform):
    set_feature_enabled(dummy_event, 'registration', True)
    db.session.flush()
    return dummy_regform


def _login(test_client, user):
    with test_client.session_transaction() as sess:
        sess.set_session_user(user)


def _check_email(test_client, event, regform, email, management=False):
    if management:
        url = f'/event/{event.id}/manage/registration/{regform.id}/registrations/check-email'
    else:
        url = f'/event/{event.id}/registrations/{regform.id}/check-email'
    resp = test_client.get(url, query_string={'email': email})
    assert resp.status_code == 200, resp.data
    return resp.json


def test_public_user_search_allowed_by_default():
    assert config.ALLOW_PUBLIC_USER_SEARCH is True


def test_registration_email_of_other_user_shows_user_when_public(test_client, dummy_event, regform,
                                                                 regular_user, other_user):
    _login(test_client, regular_user)
    data = _check_email(test_client, dummy_event, regform, other_user.email)
    assert data['status'] == 'ok'
    assert data['user'] == other_user.full_name


@pytest.mark.usefixtures('restricted')
def test_registration_email_of_other_user_refused_when_restricted(test_client, dummy_event, regform,
                                                                  regular_user, other_user):
    _login(test_client, regular_user)
    data = _check_email(test_client, dummy_event, regform, other_user.email)
    assert data['status'] == 'error'
    assert data['conflict'] == 'email-other-user-restricted'
    assert other_user.full_name not in str(data)


@pytest.mark.usefixtures('restricted')
def test_registration_own_email_ok_when_restricted(test_client, dummy_event, regform, regular_user):
    _login(test_client, regular_user)
    data = _check_email(test_client, dummy_event, regform, regular_user.email)
    assert data['status'] == 'ok'
    assert data['self'] is True


@pytest.mark.usefixtures('restricted')
def test_registration_email_check_for_managers_unaffected(test_client, dummy_user, dummy_event, regform,
                                                          other_user):
    dummy_event.update_principal(dummy_user, full_access=True)
    db.session.flush()
    _login(test_client, dummy_user)
    data = _check_email(test_client, dummy_event, regform, other_user.email, management=True)
    assert data['status'] == 'ok'
    assert data['user'] == other_user.full_name


@pytest.mark.usefixtures('restricted')
def test_user_search_refused_for_regular_user_when_restricted(test_client, regular_user, other_user):
    _login(test_client, regular_user)
    resp = test_client.get('/user/search/', query_string={'email': other_user.email, 'exact': 'true'})
    assert resp.status_code == 403


@pytest.mark.usefixtures('restricted')
def test_search_token_refused_without_management_rights(test_client, dummy_event, regular_user):
    _login(test_client, regular_user)
    resp = test_client.get('/user/search/token', query_string={'event_id': dummy_event.id})
    assert resp.status_code == 403


@pytest.mark.usefixtures('restricted')
def test_event_manager_can_search_users_with_token(test_client, dummy_event, regular_user, other_user):
    dummy_event.update_principal(regular_user, full_access=True)
    db.session.flush()
    _login(test_client, regular_user)
    resp = test_client.get('/user/search/token', query_string={'event_id': dummy_event.id})
    assert resp.status_code == 200, resp.data
    token = resp.json['token']
    assert token
    resp = test_client.get('/user/search/', query_string={'email': other_user.email, 'exact': 'true',
                                                          'token': token})
    assert resp.status_code == 200, resp.data
    assert other_user.email in resp.get_data(as_text=True)
