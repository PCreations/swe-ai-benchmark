# Hidden bench tests: access control lists for custom conference menu entries.

import json
from datetime import timedelta

import pytest

from indico.core.db import db
from indico.core.db.sqlalchemy.protection import ProtectionMode
from indico.modules.events.contributions.models.persons import ContributionPersonLink
from indico.modules.events.features.util import set_feature_enabled
from indico.modules.events.layout import layout_settings
from indico.modules.events.layout.models.menu import EventPage, MenuEntry, MenuEntryType
from indico.modules.events.models.events import EventType
from indico.modules.events.models.persons import EventPerson
from indico.modules.events.models.roles import EventRole
from indico.modules.events.registration.models.forms import RegistrationForm
from indico.modules.events.registration.models.registrations import Registration, RegistrationState


SECRET = 'Expense-policy-for-sponsored-attendees'


@pytest.fixture
def conference(create_event):
    event = create_event(42, type_=EventType.conference, title='Conf')
    layout_settings.set(event, 'use_custom_menu', True)
    db.session.flush()
    return event


def _page_entry(event, **kwargs):
    page = EventPage(event=event, html=f'<p>{SECRET}</p>')
    entry = MenuEntry(event=event, type=MenuEntryType.page, page=page, title='Expenses', position=99, **kwargs)
    db.session.add(entry)
    db.session.flush()
    return entry


def _register(event, user, regform):
    reg = Registration(registration_form=regform, first_name=user.first_name, last_name=user.last_name,
                       email=user.email, user=user, state=RegistrationState.complete, currency='USD')
    event.registrations.append(reg)
    db.session.flush()
    return reg


def _login(test_client, user):
    with test_client.session_transaction() as sess:
        sess.set_session_user(user)


def test_new_entry_inherits_from_event(conference, create_user):
    entry = _page_entry(conference)
    assert entry.protection_mode == ProtectionMode.inheriting
    user = create_user(10)
    assert entry.can_access(user)
    conference.protection_mode = ProtectionMode.protected
    assert not entry.can_access(user)
    conference.update_principal(user, read_access=True)
    assert entry.can_access(user)


def test_protected_entry_user_acl(conference, create_user):
    entry = _page_entry(conference, protection_mode=ProtectionMode.protected)
    allowed = create_user(10)
    other = create_user(11)
    conference.update_principal(other, read_access=True)  # event access alone is not enough
    assert not entry.can_access(allowed)
    acl_entry = entry.update_principal(allowed, read_access=True)
    assert acl_entry in entry.acl_entries
    assert allowed in entry.acl
    assert entry.can_access(allowed)
    assert not entry.can_access(other)
    assert not entry.can_access(None)


def test_protected_entry_regform_group_and_role(conference, create_user, dummy_group):
    entry = _page_entry(conference, protection_mode=ProtectionMode.protected)
    set_feature_enabled(conference, 'registration', True)
    sponsored = RegistrationForm(event=conference, title='Sponsored attendees', currency='USD')
    regular = RegistrationForm(event=conference, title='Regular attendees', currency='USD')
    db.session.flush()
    sponsored_user = create_user(10)
    regular_user = create_user(11)
    _register(conference, sponsored_user, sponsored)
    _register(conference, regular_user, regular)
    entry.update_principal(sponsored, read_access=True)
    assert entry.can_access(sponsored_user)
    assert not entry.can_access(regular_user)

    group_user = create_user(12, groups={dummy_group})
    assert not entry.can_access(group_user)
    entry.update_principal(dummy_group, read_access=True)
    assert entry.can_access(group_user)

    role_user = create_user(13)
    role = EventRole(event=conference, name='Sponsors', code='SPO', color='005272')
    db.session.flush()
    role.members.add(role_user)
    assert not entry.can_access(role_user)
    entry.update_principal(role, read_access=True)
    assert entry.can_access(role_user)


def test_protected_entry_speakers(conference, create_user, create_contribution):
    entry = _page_entry(conference, protection_mode=ProtectionMode.protected)
    speaker = create_user(10)
    person = EventPerson.create_from_user(speaker, conference)
    create_contribution(conference, 'Talk', duration=timedelta(minutes=20),
                        person_links=[ContributionPersonLink(person=person, is_speaker=True)])
    db.session.flush()
    assert not entry.speakers_can_access
    assert not entry.can_access(speaker)
    entry.speakers_can_access = True
    assert entry.can_access(speaker)
    assert not entry.can_access(create_user(11))


def test_child_entry_inherits_from_parent_entry(conference, create_user):
    parent = MenuEntry(event=conference, type=MenuEntryType.user_link, title='Restricted', link_url='https://x.test',
                       position=98, protection_mode=ProtectionMode.protected)
    db.session.add(parent)
    db.session.flush()
    child = _page_entry(conference, parent=parent, protection_mode=ProtectionMode.inheriting)
    allowed = create_user(10)
    other = create_user(11)
    assert not child.can_access(allowed)
    parent.update_principal(allowed, read_access=True)
    assert child.can_access(allowed)
    assert not child.can_access(other)


def test_page_display_refused_without_access(conference, create_user, test_client):
    entry = _page_entry(conference, protection_mode=ProtectionMode.protected)
    allowed = create_user(10)
    other = create_user(11)
    entry.update_principal(allowed, read_access=True)
    db.session.flush()
    url = f'/event/{conference.id}/page/{entry.page.id}'

    _login(test_client, other)
    resp = test_client.get(url, follow_redirects=True)
    assert resp.status_code == 403
    assert SECRET.encode() not in resp.data

    _login(test_client, allowed)
    resp = test_client.get(url, follow_redirects=True)
    assert resp.status_code == 200
    assert SECRET.encode() in resp.data


def test_default_page_not_shown_without_access(conference, create_user, test_client):
    entry = _page_entry(conference, protection_mode=ProtectionMode.protected)
    allowed = create_user(10)
    other = create_user(11)
    entry.update_principal(allowed, read_access=True)
    conference.default_page = entry.page
    db.session.flush()

    _login(test_client, other)
    resp = test_client.get(f'/event/{conference.id}/', follow_redirects=True)
    assert resp.status_code == 200
    assert SECRET.encode() not in resp.data

    _login(test_client, allowed)
    resp = test_client.get(f'/event/{conference.id}/', follow_redirects=True)
    assert resp.status_code == 200
    assert SECRET.encode() in resp.data


def test_add_protected_page_through_form(conference, dummy_user, create_user, test_client):
    conference.update_principal(dummy_user, full_access=True)
    allowed = create_user(10)
    db.session.flush()
    _login(test_client, dummy_user)
    token = 'bench-csrf-token'
    with test_client.session_transaction() as sess:
        sess['_csrf_token'] = token
    resp = test_client.post(f'/event/{conference.id}/manage/layout/menu/add?type=page', data={
        'csrf_token': token,
        'title': 'Sponsored expenses',
        'is_enabled': 'y',
        'html': f'<p>{SECRET}</p>',
        'protection_mode': 'protected',
        'acl': json.dumps([allowed.identifier]),
        'speakers_can_access': 'y',
    }, headers={'X-CSRF-Token': token})
    assert resp.status_code == 200, resp.data
    assert resp.json.get('success'), resp.json
    entry = MenuEntry.query.filter_by(event_id=conference.id, title='Sponsored expenses').one()
    assert entry.protection_mode == ProtectionMode.protected
    assert entry.acl == {allowed}
    assert entry.speakers_can_access
    assert entry.can_access(allowed)
    assert not entry.can_access(create_user(11))
