# Hidden bench tests: paper file types (management API) and typed paper submission.

import io

import pytest

from indico.core.db import db
from indico.modules.events.features.util import set_feature_enabled
from indico.modules.events.models.events import EventType


pytestmark = pytest.mark.usefixtures('no_csrf_check')


@pytest.fixture
def conf(create_event, dummy_user):
    event = create_event(1, type_=EventType.conference)
    event.update_principal(dummy_user, full_access=True)
    set_feature_enabled(event, 'papers', True)
    event.cfp.open()
    db.session.flush()
    return event


@pytest.fixture
def submitter(create_user):
    return create_user(2, first_name='Paper', last_name='Author', email='author@example.test')


@pytest.fixture
def contrib(conf, create_contribution, submitter):
    contrib = create_contribution(conf, 'My contribution')
    contrib.update_principal(submitter, add_permissions={'submit'})
    db.session.flush()
    return contrib


def _login(test_client, user):
    with test_client.session_transaction() as sess:
        sess.set_session_user(user)


def _types_url(event, file_type_id=None):
    url = f'/event/{event.id}/papers/api/file-types/'
    return f'{url}{file_type_id}' if file_type_id is not None else url


def _create_type(test_client, event, **data):
    payload = {'name': 'Paper', 'extensions': [], 'allow_multiple_files': False, 'required': False,
               'publishable': True, 'filename_template': None}
    payload.update(data)
    return test_client.post(_types_url(event), json=payload)


def _upload(test_client, event, contrib, filename, content=b'data'):
    resp = test_client.post(f'/event/{event.id}/contributions/{contrib.id}/paper/upload',
                            data={'file': (io.BytesIO(content), filename)}, content_type='multipart/form-data')
    assert resp.status_code in (200, 201), resp.data
    return resp.json['uuid']


def _submit(test_client, event, contrib, files):
    return test_client.post(f'/event/{event.id}/contributions/{contrib.id}/paper/submit',
                            json={'files': {str(k): v for k, v in files.items()}})


def test_manager_creates_and_lists_file_types(test_client, dummy_user, conf):
    _login(test_client, dummy_user)
    resp = test_client.get(_types_url(conf))
    assert resp.status_code == 200
    assert resp.json == []
    resp = _create_type(test_client, conf, name='Manuscript', extensions=['pdf'], required=True)
    assert resp.status_code in (200, 201), resp.data
    created = resp.json
    assert created['name'] == 'Manuscript'
    assert created['extensions'] == ['pdf']
    assert created['required'] is True
    assert created['allow_multiple_files'] is False
    assert created['publishable'] is True
    assert isinstance(created['id'], int)
    resp = _create_type(test_client, conf, name='Ethics statement', extensions=['pdf', 'docx'])
    assert resp.status_code in (200, 201), resp.data
    listed = test_client.get(_types_url(conf)).json
    assert {ft['name'] for ft in listed} == {'Manuscript', 'Ethics statement'}
    assert all(ft['is_used'] is False for ft in listed)


def test_file_type_name_must_be_unique(test_client, dummy_user, conf):
    _login(test_client, dummy_user)
    assert _create_type(test_client, conf, name='Manuscript').status_code in (200, 201)
    resp = _create_type(test_client, conf, name='manuscript')
    assert resp.status_code == 422
    assert len(test_client.get(_types_url(conf)).json) == 1


def test_non_manager_cannot_create_file_type(test_client, submitter, conf):
    _login(test_client, submitter)
    resp = _create_type(test_client, conf, name='Manuscript')
    assert resp.status_code == 403


def test_manager_edits_and_deletes_unused_file_type(test_client, dummy_user, conf):
    _login(test_client, dummy_user)
    ft_id = _create_type(test_client, conf, name='Source').json['id']
    resp = test_client.patch(_types_url(conf, ft_id), json={'name': 'Source files', 'allow_multiple_files': True,
                                                            'extensions': ['tex', 'zip']})
    assert resp.status_code == 200, resp.data
    assert resp.json['name'] == 'Source files'
    assert resp.json['allow_multiple_files'] is True
    assert resp.json['extensions'] == ['tex', 'zip']
    resp = test_client.delete(_types_url(conf, ft_id))
    assert resp.status_code in (200, 204)
    assert test_client.get(_types_url(conf)).json == []


def test_submit_paper_with_file_types(test_client, dummy_user, submitter, conf, contrib):
    _login(test_client, dummy_user)
    manuscript = _create_type(test_client, conf, name='Manuscript', extensions=['pdf'], required=True).json['id']
    ethics = _create_type(test_client, conf, name='Ethics statement', extensions=['pdf'], required=True).json['id']
    _login(test_client, submitter)
    files = {manuscript: [_upload(test_client, conf, contrib, 'paper.pdf')],
             ethics: [_upload(test_client, conf, contrib, 'ethics.pdf')]}
    resp = _submit(test_client, conf, contrib, files)
    assert resp.status_code in (200, 201, 204), resp.data
    db.session.expire_all()
    paper = contrib.paper
    assert paper is not None
    revision_files = paper.last_revision.files
    assert {(f.filename, f.file_type.id) for f in revision_files} == {('paper.pdf', manuscript),
                                                                     ('ethics.pdf', ethics)}


def test_submit_refused_when_required_type_missing(test_client, dummy_user, submitter, conf, contrib):
    _login(test_client, dummy_user)
    manuscript = _create_type(test_client, conf, name='Manuscript', extensions=['pdf'], required=True).json['id']
    _create_type(test_client, conf, name='Ethics statement', extensions=['pdf'], required=True)
    _login(test_client, submitter)
    resp = _submit(test_client, conf, contrib, {manuscript: [_upload(test_client, conf, contrib, 'paper.pdf')]})
    assert resp.status_code == 422
    db.session.expire_all()
    assert contrib.paper is None


def test_submit_refused_with_wrong_extension(test_client, dummy_user, submitter, conf, contrib):
    _login(test_client, dummy_user)
    manuscript = _create_type(test_client, conf, name='Manuscript', extensions=['pdf'], required=True).json['id']
    _login(test_client, submitter)
    resp = _submit(test_client, conf, contrib, {manuscript: [_upload(test_client, conf, contrib, 'paper.docx')]})
    assert resp.status_code == 422
    db.session.expire_all()
    assert contrib.paper is None


def test_submit_refused_with_several_files_in_single_file_type(test_client, dummy_user, submitter, conf, contrib):
    _login(test_client, dummy_user)
    manuscript = _create_type(test_client, conf, name='Manuscript', extensions=['pdf']).json['id']
    _login(test_client, submitter)
    files = {manuscript: [_upload(test_client, conf, contrib, 'a.pdf'), _upload(test_client, conf, contrib, 'b.pdf')]}
    resp = _submit(test_client, conf, contrib, files)
    assert resp.status_code == 422
    db.session.expire_all()
    assert contrib.paper is None


def test_used_file_type_cannot_be_deleted(test_client, dummy_user, submitter, conf, contrib):
    _login(test_client, dummy_user)
    manuscript = _create_type(test_client, conf, name='Manuscript', extensions=['pdf'], required=True).json['id']
    _login(test_client, submitter)
    resp = _submit(test_client, conf, contrib, {manuscript: [_upload(test_client, conf, contrib, 'paper.pdf')]})
    assert resp.status_code in (200, 201, 204), resp.data
    _login(test_client, dummy_user)
    listed = test_client.get(_types_url(conf)).json
    assert [ft['is_used'] for ft in listed] == [True]
    resp = test_client.delete(_types_url(conf, manuscript))
    assert 400 <= resp.status_code < 500
    assert [ft['id'] for ft in test_client.get(_types_url(conf)).json] == [manuscript]
