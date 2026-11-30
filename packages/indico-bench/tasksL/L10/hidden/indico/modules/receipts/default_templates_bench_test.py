# Hidden bench tests: built-in default document templates (receipt) that managers can start from.

import pytest
import yaml
from flask import g

from indico.modules.receipts.models.templates import ReceiptTemplate
from indico.modules.receipts.settings import receipts_settings
from indico.modules.receipts.util import TemplateStackEntry, compile_jinja_code, get_dummy_preview_data


pytestmark = pytest.mark.usefixtures('no_csrf_check')

URL = '/receipts/default-templates/{}'


def _login(test_client, user):
    with test_client.session_transaction() as sess:
        sess.set_session_user(user)


def _get_default_receipt(test_client, create_user):
    admin = create_user(1001, first_name='Admin', last_name='Istrator', admin=True)
    _login(test_client, admin)
    resp = test_client.get(URL.format('receipt'))
    assert resp.status_code == 200
    return resp.json


def test_get_default_receipt_template(test_client, create_user):
    data = _get_default_receipt(test_client, create_user)
    assert data['title'] == 'Receipt (v1)'
    assert data['default_filename'] == 'receipt'
    assert len(data['html']) > 100
    assert data['css'].strip()
    metadata = yaml.safe_load(data['yaml'])
    assert isinstance(metadata, dict)
    assert metadata.get('custom_fields')


def test_get_unknown_default_template(test_client, create_user):
    admin = create_user(1001, first_name='Admin', last_name='Istrator', admin=True)
    _login(test_client, admin)
    resp = test_client.get(URL.format('does-not-exist'))
    assert resp.status_code == 404


def test_default_template_access(test_client, create_user):
    resp = test_client.get(URL.format('receipt'), headers={'Content-type': 'application/json'})
    assert resp.status_code != 200
    user = create_user(1002, first_name='Random', last_name='User')
    _login(test_client, user)
    resp = test_client.get(URL.format('receipt'))
    assert resp.status_code == 403
    receipts_settings.acls.set('authorized_users', {user})
    resp = test_client.get(URL.format('receipt'))
    assert resp.status_code == 200
    assert resp.json['title'] == 'Receipt (v1)'


def test_default_template_can_be_added_to_event(test_client, create_user, dummy_event):
    data = _get_default_receipt(test_client, create_user)
    resp = test_client.post(f'/event/{dummy_event.id}/manage/receipts/add', json={
        'title': data['title'],
        'default_filename': data['default_filename'],
        'html': data['html'],
        'css': data['css'],
        'yaml': data['yaml'],
    })
    assert resp.status_code == 200
    template = ReceiptTemplate.query.filter_by(event=dummy_event).one()
    assert template.title == 'Receipt (v1)'
    assert template.default_filename == 'receipt'
    assert template.html.strip() == data['html'].strip()


def test_default_receipt_template_renders(test_client, create_user):
    data = _get_default_receipt(test_client, create_user)
    custom_fields = (yaml.safe_load(data['yaml']) or {}).get('custom_fields', [])
    g.template_stack = [TemplateStackEntry(None)]
    preview_data = get_dummy_preview_data(custom_fields)
    html = compile_jinja_code(data['html'], preview_data, use_stack=True)
    assert 'How to build a Stargate' in html
    assert 'Jack' in html
    assert 'Neill' in html
    assert '4,019' in html
