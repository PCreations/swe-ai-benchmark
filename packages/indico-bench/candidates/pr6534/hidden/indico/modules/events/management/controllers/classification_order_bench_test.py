import re

import pytest


def _positions(html, *labels):
    positions = []
    for text in labels:
        match = re.search(r'>\s*' + re.escape(text) + r'\s*<', html)
        assert match is not None, f'{text!r} not found in:\n{html}'
        positions.append(match.start())
    return positions


def _login_manager(test_client, dummy_event, dummy_user):
    dummy_event.update_principal(dummy_user, full_access=True)
    with test_client.session_transaction() as sess:
        sess.set_session_user(dummy_user)


def _display_html(test_client, dummy_event):
    resp = test_client.get(f'/event/{dummy_event.id}/manage/')
    assert resp.status_code == 200
    return resp.get_data(as_text=True)


def _edit_html(test_client, dummy_event):
    resp = test_client.get(f'/event/{dummy_event.id}/manage/settings/classification')
    assert resp.status_code == 200
    return resp.get_json()['html']


@pytest.mark.usefixtures('request_context')
def test_classification_edit_form_keeps_display_order(test_client, dummy_event, dummy_user, create_label):
    create_label('Cancelled')
    _login_manager(test_client, dummy_event, dummy_user)

    kw_display, label_display = _positions(_display_html(test_client, dummy_event), 'Keywords', 'Label')
    kw_edit, label_edit = _positions(_edit_html(test_client, dummy_event), 'Keywords', 'Label')

    # The ticket does not care which field comes first, only that the edit
    # form shows the fields in the same order as the settings page.
    assert (kw_display < label_display) == (kw_edit < label_edit)

