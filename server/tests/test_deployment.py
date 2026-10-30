import json
import sqlite3
from pathlib import Path

from server import deployment


def database(tmp_path):
    path = tmp_path / 'mesa.sqlite3'
    with sqlite3.connect(path) as c:
        c.execute('CREATE TABLE orders(data TEXT)')
        c.execute('CREATE TABLE calls(data TEXT)')
    return path


def test_old_missing_or_invalid_tracking_never_allows_automatic_update(tmp_path):
    path = database(tmp_path)
    assert not deployment.readiness(path, now=10000)['tracking_available']
    assert not deployment.readiness(tmp_path / 'missing')['ready']
    assert not (tmp_path / 'missing').exists()
    deployment.initialize(path)
    with sqlite3.connect(path) as c:
        c.execute('UPDATE deployment_activity SET last_activity=?', (10001,))
    assert not deployment.readiness(path, now=10000)['ready']


def test_real_activity_delays_update_but_idle_polls_need_not_write(tmp_path):
    path = database(tmp_path)
    deployment.initialize(path)
    assert deployment.readiness(path, now=10000)['ready']
    assert deployment.record_activity(path, at=9800)
    assert not deployment.readiness(path, now=10000)['ready']
    assert deployment.readiness(path, now=10400)['ready']


def test_pending_work_blocks_update_even_after_quiet_window(tmp_path):
    path = database(tmp_path)
    deployment.initialize(path)
    with sqlite3.connect(path) as c:
        for state in ['received', 'preparing', 'ready', 'delivered', 'unknown']:
            c.execute('INSERT INTO orders VALUES(?)', (json.dumps({'status': state}),))
        for state in ['pending', 'attending', 'done']:
            c.execute('INSERT INTO calls VALUES(?)', (json.dumps({'status': state}),))
    result = deployment.readiness(path, now=10000)
    assert result['active_orders'] == 4 and result['open_calls'] == 2
    assert result['tracking_available'] and not result['ready']


def test_tracking_failure_marks_unreliable_without_failing_committed_request(tmp_path):
    path = database(tmp_path)
    assert deployment.record_activity(path, at=9000) is False
    assert deployment.marker(path).exists()
    deployment.initialize(path)
    assert not deployment.readiness(path, now=10000)['ready']
    assert deployment.record_activity(path, at=1000)
    assert not deployment.marker(path).exists()
    assert deployment.readiness(path, now=10000)['ready']


def test_invalid_business_json_fails_closed(tmp_path):
    path = database(tmp_path)
    deployment.initialize(path)
    with sqlite3.connect(path) as c:
        c.execute('INSERT INTO orders VALUES(?)', ('broken',))
    assert not deployment.readiness(path, now=10000)['ready']


def test_customer_heartbeat_tracks_voice_but_polling_and_failed_requests_do_not(tmp_path):
    from fastapi.testclient import TestClient
    from server.app import create_app

    path = tmp_path / 'api.sqlite3'
    app = create_app(path, public_base_url='http://testserver', development=True)
    password = 'Only-a-test-password-576!'
    app.state.auth.create_admin('owner', password)
    with TestClient(app, headers={'Origin': 'http://testserver'}) as client:
        assert client.post('/api/auth/login', json={'username': 'owner', 'password': password}).status_code == 200
        session = client.post('/api/sessions', json={'table': '07'}).json()
        deployment.record_activity(path, at=100)
        assert client.get('/api/bootstrap').status_code == 200
        assert client.get('/api/sessions/' + session['id']).status_code == 200
        assert client.get('/api/sessions/' + session['id'] + '/order-status').status_code == 200
        assert client.post('/api/sessions/' + '0' * 32 + '/activity', json={}).status_code == 404
        assert deployment.readiness(path, now=1000)['ready']
        assert client.post('/api/sessions/' + session['id'] + '/activity', json={}).status_code == 200
        assert not deployment.readiness(path)['ready']


def test_bootstrap_revision_exposes_only_a_commit_identifier(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from server.app import create_app

    app = create_app(tmp_path / 'revision.sqlite3', public_base_url='http://testserver', development=True)
    password = 'Only-a-test-password-576!'
    app.state.auth.create_admin('owner', password)
    with TestClient(app, headers={'Origin': 'http://testserver'}) as client:
        assert client.post('/api/auth/login', json={'username': 'owner', 'password': password}).status_code == 200
        monkeypatch.setenv('BRASA_REVISION', 'a' * 40)
        assert client.get('/api/bootstrap').json()['revision'] == 'a' * 40
        monkeypatch.setenv('BRASA_REVISION', '/untrusted/metadata')
        assert client.get('/api/bootstrap').json()['revision'] == ''
