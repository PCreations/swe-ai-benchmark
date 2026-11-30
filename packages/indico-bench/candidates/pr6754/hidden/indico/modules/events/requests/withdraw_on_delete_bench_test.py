from datetime import timedelta

import pytest

from indico.core import signals
from indico.modules.events.requests.base import RequestDefinitionBase
from indico.modules.events.requests.models.requests import Request, RequestState
from indico.util.date_time import now_utc


class BenchRequestDefinition(RequestDefinitionBase):
    name = 'bench-request'
    title = 'Bench request'

    @classmethod
    def can_be_managed(cls, user):
        return False

    @classmethod
    def get_manager_notification_emails(cls, req):
        return {'request-managers@example.test'}


def _get_definitions(sender, **kwargs):
    return BenchRequestDefinition


@pytest.fixture
def bench_request(db, dummy_event, dummy_user):
    with signals.plugin.get_event_request_definitions.connected_to(_get_definitions):
        req = Request(event=dummy_event, type=BenchRequestDefinition.name, state=RequestState.accepted,
                      data={}, created_by_user=dummy_user)
        db.session.add(req)
        db.session.flush()
        yield req


def _set_dates(event, start, end):
    event.start_dt = start
    event.end_dt = end


def test_delete_past_event_does_not_notify(smtp, bench_request, dummy_event):
    _set_dates(dummy_event, now_utc() - timedelta(days=10), now_utc() - timedelta(days=9))
    dummy_event.delete('bench')
    assert bench_request.state == RequestState.withdrawn
    assert not smtp.outbox


def test_delete_future_event_still_notifies(smtp, bench_request, dummy_event):
    _set_dates(dummy_event, now_utc() + timedelta(days=9), now_utc() + timedelta(days=10))
    dummy_event.delete('bench')
    assert bench_request.state == RequestState.withdrawn
    recipients = {addr for msg in smtp.outbox for addr in msg.get_all('To', [])}
    assert any('request-managers@example.test' in r for r in recipients)
