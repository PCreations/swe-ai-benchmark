# Hidden bench tests: embedded images in email log entries, and logging emails on non-event objects.

from email.mime.image import MIMEImage

import pytest
from flask import url_for

from indico.core.db import db
from indico.core.notifications import make_email, send_email
from indico.modules.logs.models.entries import AppLogEntry, AppLogRealm, EventLogEntry, EventLogRealm
from indico.modules.users.models.affiliations import Affiliation


PNG_DATA = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4'
            b'\x89\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x00\x05\xfe\x02\xfe\xa7V\xbd\xfa\x00\x00\x00\x00IEND\xaeB`\x82')
CID = 'logo-1234abcd@indico.test'


@pytest.fixture
def email_log_storage(patch_indico_config, tmp_path):
    patch_indico_config('STORAGE_BACKENDS', {'default': 'mem:', 'emaillogtest': f'fs:{tmp_path}'})
    patch_indico_config('EMAIL_LOG_STORAGE', 'emaillogtest')


def _make_email_with_image(extra_attachments=()):
    image = MIMEImage(PNG_DATA, 'png')
    image.add_header('Content-ID', f'<{CID}>')
    image.add_header('Content-Disposition', 'inline', filename='logo.png')
    body = f'<p>Hello</p><img src="cid:{CID}" alt="logo">'
    return make_email(to_list='someone@example.test', subject='Email with picture', body=body, html=True,
                      attachments=[image, *extra_attachments])


def _log_event_email(event, extra_attachments=()):
    send_email(_make_email_with_image(extra_attachments), obj=event, module='Test')
    db.session.flush()
    return EventLogEntry.query.with_parent(event).filter_by(type='email').one()


def _login(test_client, user):
    with test_client.session_transaction() as sess:
        sess.set_session_user(user)


def _manager(create_user, event):
    user = create_user(1001, first_name='Event', last_name='Manager')
    event.update_principal(user, full_access=True)
    db.session.flush()
    return user


@pytest.mark.usefixtures('email_log_storage', 'smtp')
def test_event_email_stores_content_id_of_embedded_image(dummy_event):
    entry = _log_event_email(dummy_event)
    assert entry.realm == EventLogRealm.emails
    stored = entry.data['stored_attachments']
    assert len(stored) == 1
    assert stored[0]['content_id'] == CID
    assert stored[0]['content_type'] == 'image/png'


@pytest.mark.usefixtures('email_log_storage', 'smtp')
def test_event_email_attachment_endpoint_serves_image(dummy_event, create_user, test_client):
    entry = _log_event_email(dummy_event)
    manager = _manager(create_user, dummy_event)
    _login(test_client, manager)
    resp = test_client.get(f'/event/{dummy_event.id}/manage/logs/email-attachment/{entry.id}/0')
    assert resp.status_code == 200
    assert resp.mimetype == 'image/png'
    assert resp.get_data() == PNG_DATA


@pytest.mark.usefixtures('email_log_storage', 'smtp')
def test_event_email_attachment_endpoint_refuses_non_images(dummy_event, create_user, test_client):
    entry = _log_event_email(dummy_event, extra_attachments=[('report.pdf', b'%PDF-1.4 dummy', 'application/pdf')])
    manager = _manager(create_user, dummy_event)
    _login(test_client, manager)
    names = [att['filename'] for att in entry.data['stored_attachments']]
    pdf_index = names.index('report.pdf')
    resp = test_client.get(f'/event/{dummy_event.id}/manage/logs/email-attachment/{entry.id}/{pdf_index}')
    assert resp.status_code == 404
    resp = test_client.get(f'/event/{dummy_event.id}/manage/logs/email-attachment/{entry.id}/42')
    assert resp.status_code == 404


@pytest.mark.usefixtures('email_log_storage', 'smtp')
def test_event_email_attachment_endpoint_requires_management(dummy_event, create_user, test_client):
    entry = _log_event_email(dummy_event)
    other = create_user(1002, first_name='Random', last_name='User')
    _login(test_client, other)
    resp = test_client.get(f'/event/{dummy_event.id}/manage/logs/email-attachment/{entry.id}/0')
    assert resp.status_code == 403


@pytest.mark.usefixtures('email_log_storage', 'smtp')
def test_event_log_displays_embedded_image(dummy_event, create_user, test_client):
    entry = _log_event_email(dummy_event)
    manager = _manager(create_user, dummy_event)
    _login(test_client, manager)
    resp = test_client.get(f'/event/{dummy_event.id}/manage/logs/api/logs', query_string={'filters': 'emails'})
    assert resp.status_code == 200
    entries = [e for e in resp.json['entries'] if e['id'] == entry.id]
    assert len(entries) == 1
    html = entries[0]['html']
    assert f'cid:{CID}' not in html
    assert f'/event/{dummy_event.id}/manage/logs/email-attachment/{entry.id}/0' in html


@pytest.mark.usefixtures('smtp')
def test_email_logged_on_affiliation_goes_to_admin_log():
    affiliation = Affiliation(name='CERN')
    db.session.add(affiliation)
    db.session.flush()
    email = make_email(to_list='someone@example.test', subject='Affiliation email', body='Hello')
    send_email(email, obj=affiliation, module='Affiliations')
    db.session.flush()
    entry = AppLogEntry.query.filter_by(type='email').one()
    assert entry.realm == AppLogRealm.emails
    assert entry.module == 'Affiliations'
    assert entry.data['subject'] == 'Affiliation email'
    assert entry.meta.get('affiliation_id') == affiliation.id


@pytest.mark.usefixtures('email_log_storage', 'smtp')
def test_admin_email_attachment_endpoint_serves_image(create_user, test_client):
    affiliation = Affiliation(name='CERN')
    db.session.add(affiliation)
    db.session.flush()
    send_email(_make_email_with_image(), obj=affiliation, module='Affiliations')
    db.session.flush()
    entry = AppLogEntry.query.filter_by(type='email').one()
    admin = create_user(1003, first_name='Admin', last_name='Istrator', admin=True)
    _login(test_client, admin)
    resp = test_client.get(f'/admin/logs/email-attachment/{entry.id}/0')
    assert resp.status_code == 200
    assert resp.get_data() == PNG_DATA
    other = create_user(1004, first_name='Random', last_name='User')
    _login(test_client, other)
    resp = test_client.get(f'/admin/logs/email-attachment/{entry.id}/0')
    assert resp.status_code == 403
