# Hidden bench tests: application-wide (admin) log.

import json

import pytest

from indico.core.db import db
from indico.modules.announcement import announcement_settings
from indico.modules.logs import LogKind


CSRF_TOKEN = '11111111-2222-3333-4444-555555555555'


@pytest.fixture
def admin(create_user):
    return create_user(100, first_name='Ada', last_name='Admin', email='ada@example.test', admin=True)


def _app_log():
    # imported lazily so that each test reports the missing feature on its own
    from indico.modules.logs import AppLogEntry, AppLogRealm
    return AppLogEntry, AppLogRealm


def _login(test_client, user):
    db.session.expire_all()
    with test_client.session_transaction() as sess:
        sess.set_session_user(user)
        sess['_csrf_token'] = CSRF_TOKEN


def test_log_entry_created(admin):
    AppLogEntry, AppLogRealm = _app_log()
    entry = AppLogEntry.log(AppLogRealm.system, LogKind.other, 'Test', 'Something happened', admin,
                            data={'Foo': 'bar'})
    db.session.flush()
    assert entry.id is not None
    assert entry in AppLogEntry.query.all()
    assert entry.realm == AppLogRealm.system
    assert entry.kind == LogKind.other
    assert entry.module == 'Test'
    assert entry.summary == 'Something happened'
    assert entry.user == admin
    assert entry.data == {'Foo': 'bar'}
    assert entry.logged_dt is not None


def test_admin_sees_app_logs(test_client, admin):
    AppLogEntry, AppLogRealm = _app_log()
    AppLogEntry.log(AppLogRealm.admin, LogKind.positive, 'Test', 'Admin thing', admin)
    AppLogEntry.log(AppLogRealm.system, LogKind.other, 'Test', 'System thing')
    db.session.flush()
    _login(test_client, admin)
    resp = test_client.get('/admin/logs/')
    assert resp.status_code == 200
    resp = test_client.get('/admin/logs/api/logs', query_string={'filters': ['admin', 'system']})
    assert resp.status_code == 200, resp.data
    assert {e['description'] for e in resp.json['entries']} == {'Admin thing', 'System thing'}
    resp = test_client.get('/admin/logs/api/logs', query_string={'filters': ['admin']})
    assert [e['description'] for e in resp.json['entries']] == ['Admin thing']


def test_non_admin_cannot_see_app_logs(test_client, dummy_user):
    _login(test_client, dummy_user)
    assert test_client.get('/admin/logs/').status_code == 403
    assert test_client.get('/admin/logs/api/logs', query_string={'filters': ['admin']}).status_code == 403


def test_granting_and_revoking_admin_is_logged(test_client, admin, create_user):
    AppLogEntry, AppLogRealm = _app_log()
    other = create_user(101, first_name='Bob', last_name='Builder', email='bob@example.test')
    _login(test_client, admin)
    resp = test_client.post('/admin/admins', data={'csrf_token': CSRF_TOKEN,
                                                   'admins': json.dumps([admin.identifier, other.identifier])})
    assert resp.status_code in (200, 302)
    db.session.expire_all()
    assert other.is_admin
    entries = AppLogEntry.query.filter_by(realm=AppLogRealm.admin).all()
    assert len(entries) == 1
    assert entries[0].kind == LogKind.positive
    assert entries[0].user == admin
    assert 'Bob Builder' in entries[0].summary

    resp = test_client.post('/admin/admins', data={'csrf_token': CSRF_TOKEN,
                                                   'admins': json.dumps([admin.identifier])})
    assert resp.status_code in (200, 302)
    db.session.expire_all()
    assert not other.is_admin
    revoked = [e for e in AppLogEntry.query.filter_by(realm=AppLogRealm.admin) if e.kind == LogKind.negative]
    assert len(revoked) == 1
    assert 'Bob Builder' in revoked[0].summary
    assert revoked[0].user == admin


def test_announcement_change_is_logged(test_client, admin):
    AppLogEntry, AppLogRealm = _app_log()
    _login(test_client, admin)
    resp = test_client.post('/admin/announcement', data={'csrf_token': CSRF_TOKEN, 'enabled': 'y',
                                                         'message': 'Maintenance tonight'})
    assert resp.status_code in (200, 302)
    db.session.expire_all()
    assert announcement_settings.get('message') == 'Maintenance tonight'
    entries = AppLogEntry.query.filter_by(realm=AppLogRealm.admin).all()
    assert len(entries) == 1
    assert entries[0].module == 'Announcement'
    assert entries[0].kind == LogKind.change
    assert entries[0].user == admin
    assert 'Maintenance tonight' in json.dumps(entries[0].data)


def test_legal_settings_change_is_logged(test_client, admin):
    AppLogEntry, AppLogRealm = _app_log()
    _login(test_client, admin)
    resp = test_client.post('/admin/legal', data={'csrf_token': CSRF_TOKEN, 'tos_url': 'https://example.test/tos',
                                                  'network_protected_disclaimer': '', 'restricted_disclaimer': '',
                                                  'tos': '', 'privacy_policy_url': '', 'privacy_policy': '',
                                                  'terms_effective_date': ''})
    assert resp.status_code in (200, 302)
    db.session.expire_all()
    entries = AppLogEntry.query.filter_by(realm=AppLogRealm.admin).all()
    assert len(entries) == 1
    assert entries[0].module == 'Legal'
    assert entries[0].kind == LogKind.change
    assert entries[0].user == admin
    assert 'https://example.test/tos' in json.dumps(entries[0].data)
