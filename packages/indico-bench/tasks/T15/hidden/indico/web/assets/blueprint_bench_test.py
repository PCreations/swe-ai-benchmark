# Hidden bench tests: the user-specific js-vars file must not be cacheable by shared caches (proxies).

from flask import url_for


def _assert_not_publicly_cacheable(resp):
    assert resp.status_code == 200
    cc = resp.cache_control
    assert cc.private or cc.no_store, resp.headers.get('Cache-Control')
    assert not cc.public


def test_js_vars_user_cache_control_anonymous(db, test_client):
    resp = test_client.get(url_for('assets.js_vars_user'))
    _assert_not_publicly_cacheable(resp)


def test_js_vars_user_cache_control_logged_in(db, test_client, dummy_user):
    with test_client.session_transaction() as sess:
        sess.set_session_user(dummy_user)
    resp = test_client.get(url_for('assets.js_vars_user'))
    assert dummy_user.email.encode() in resp.data
    _assert_not_publicly_cacheable(resp)
