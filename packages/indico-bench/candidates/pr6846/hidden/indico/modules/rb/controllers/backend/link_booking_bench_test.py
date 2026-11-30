from datetime import date, datetime, time, timedelta

import pytest

from indico.util.date_time import server_to_utc


pytestmark = pytest.mark.usefixtures('no_csrf_check')

DAY = date.today() + timedelta(days=7)


def _server_dt(hour):
    return datetime.combine(DAY, time(hour, 0))


@pytest.fixture
def linkable_event(create_event, dummy_user):
    # event from 10:00 to 12:00 (server time)
    return create_event(1, creator=dummy_user, creator_has_privileges=True,
                        start_dt=server_to_utc(_server_dt(10)), end_dt=server_to_utc(_server_dt(12)))


def _link(test_client, dummy_user, occurrence, event):
    with test_client.session_transaction() as sess:
        sess.set_session_user(dummy_user)
    url = (f'/rooms/api/bookings/{occurrence.reservation_id}/{occurrence.start_dt.date().isoformat()}'
           f'/link/{event.id}')
    return test_client.post(url)


def test_link_booking_overlapping_event(test_client, dummy_user, create_occurrence, linkable_event):
    occ = create_occurrence(start_dt=_server_dt(11), end_dt=_server_dt(13))
    resp = _link(test_client, dummy_user, occ, linkable_event)
    assert resp.status_code == 200
    assert occ.linked_object == linkable_event


def test_link_booking_before_event(test_client, dummy_user, create_occurrence, linkable_event):
    # e.g. catering setting things up shortly before the event starts
    occ = create_occurrence(start_dt=_server_dt(8), end_dt=_server_dt(9))
    resp = _link(test_client, dummy_user, occ, linkable_event)
    assert resp.status_code == 200
    assert occ.linked_object == linkable_event


def test_link_booking_after_event(test_client, dummy_user, create_occurrence, linkable_event):
    # e.g. cleaning staff after the event has finished
    occ = create_occurrence(start_dt=_server_dt(13), end_dt=_server_dt(14))
    resp = _link(test_client, dummy_user, occ, linkable_event)
    assert resp.status_code == 200
    assert occ.linked_object == linkable_event
