import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import core
from server.app import COOKIE_NAME, configuration, create_app

PASSWORD = 'A-test-only-password-287!'


@pytest.fixture
def app(tmp_path, monkeypatch):
    for name in ('OPENAI_API_KEY', 'ADMIN_TOKEN', 'GPIO_PIN', 'MESA_DEVELOPMENT', 'PUBLIC_BASE_URL'):
        monkeypatch.delenv(name, raising=False)
    web = tmp_path / 'dist'
    web.mkdir()
    (web / 'index.html').write_text('<h1>Brasa</h1>')
    value = create_app(tmp_path / 'data' / 'mesa.sqlite3', Path(core.__file__).with_name('catalog.json'), web_path=web,
                       public_base_url='http://testserver', development=True)
    value.state.auth.create_admin('admin', PASSWORD)
    return value


@pytest.fixture
def client(app):
    with TestClient(app, headers={'Origin': 'http://testserver'}) as value:
        yield value


def login(client):
    response = client.post('/api/auth/login', json={'username': 'admin', 'password': PASSWORD})
    assert response.status_code == 200, response.text
    return response


def pair(client, name='Mesa 07', table='07'):
    login(client)
    response = client.post('/api/admin/pair-codes', json={'name': name, 'table': table})
    assert response.status_code == 200, response.text
    code = response.json()['code']
    response = client.post('/api/devices/pair', json={'code': code})
    assert response.status_code == 200, response.text
    return response.json(), code


def device_client(app, credentials):
    return TestClient(app, headers={'Authorization': 'Bearer ' + credentials['device_token']})


def test_configuration_fails_closed(monkeypatch):
    monkeypatch.delenv('PUBLIC_BASE_URL', raising=False)
    monkeypatch.delenv('MESA_DEVELOPMENT', raising=False)
    with pytest.raises(RuntimeError):
        configuration()
    for url in ('http://public.example', 'https://u:p@public.example', 'https://public.example/path',
                'https://public.example?query=yes', 'https://public.example#fragment'):
        with pytest.raises(RuntimeError):
            configuration(url, False)
    with pytest.raises(RuntimeError):
        configuration('https://public.example', True)
    assert configuration('http://terminal.local:4173', True)['development'] is True
    assert configuration('https://mesa.example', False)['secure_cookie'] is True


def test_localhost_is_not_authentication(app, client):
    assert client.get('/healthz').json() == {'status': 'ok'}
    assert client.get('/api/auth/session').json() == {'authenticated': False}
    for path in ('bootstrap', 'orders', 'calls', 'admin/devices', 'sessions/not-a-session'):
        assert client.get('/api/' + path).status_code == 401
    assert client.post('/api/sessions', json={'table': '07'}).status_code == 401
    assert client.get('/', headers={'Host': 'other.example'}).status_code == 400
    assert client.get('/.env').status_code == 404
    assert client.get('/../data/mesa.sqlite3').status_code == 404


def test_admin_login_cookie_logout_and_no_bearer_token_in_body(app, client):
    failed = client.post('/api/auth/login', json={'username': 'admin', 'password': 'incorrect'})
    unknown = client.post('/api/auth/login', json={'username': 'unknown', 'password': 'incorrect'})
    assert failed.status_code == unknown.status_code == 401
    assert failed.json() == unknown.json()
    response = login(client)
    assert response.json() == {'authenticated': True, 'role': 'admin', 'username': 'admin'}
    cookie = response.headers['set-cookie']
    assert 'HttpOnly' in cookie and 'SameSite=strict' in cookie
    assert PASSWORD not in response.text and 'token' not in response.json()
    assert client.get('/api/auth/session').json()['authenticated'] is True
    assert client.get('/api/bootstrap').json()['access']['role'] == 'admin'
    assert client.get('/api/orders').status_code == 200
    assert client.post('/api/auth/logout').status_code == 200
    assert client.get('/api/bootstrap').status_code == 401


def test_production_cookie_is_secure_and_csp_active(tmp_path):
    app = create_app(tmp_path / 'production.sqlite3', public_base_url='https://mesa.example', development=False)
    app.state.auth.create_admin('owner', PASSWORD)
    with TestClient(app, base_url='https://mesa.example', headers={'Origin': 'https://mesa.example'}) as client:
        response = client.post('/api/auth/login', json={'username': 'owner', 'password': PASSWORD})
        assert response.status_code == 200
        assert 'Secure' in response.headers['set-cookie']
        assert response.headers['strict-transport-security'].startswith('max-age=')
        assert "frame-ancestors 'none'" in response.headers['content-security-policy']
        assert client.get('/api/bootstrap').status_code == 200


def test_production_ip_and_port_keep_login_and_origin_protection(tmp_path):
    origin = 'https://203.0.113.7:8443'
    app = create_app(tmp_path / 'ip.sqlite3', public_base_url=origin, development=False)
    app.state.auth.create_admin('owner', PASSWORD)
    with TestClient(app, base_url=origin, headers={'Origin': origin}) as client:
        response = client.post('/api/auth/login', json={'username': 'owner', 'password': PASSWORD})
        assert response.status_code == 200
        assert 'Secure' in response.headers['set-cookie']
        assert client.get('/api/bootstrap').status_code == 200
        assert client.get('/api/bootstrap', headers={'Host': '203.0.113.7:8080'}).status_code == 400
        assert client.post('/api/sessions', json={'table': '07'},
                           headers={'Origin': 'https://203.0.113.7'}).status_code == 403
        assert client.post('/api/sessions', json={'table': '07'}).status_code == 200
    with pytest.raises(RuntimeError):
        configuration('http://203.0.113.7:8443', False)


def test_csrf_and_content_type_cannot_modify_orders(client):
    login(client)
    for headers in ({'Origin': 'https://attacker.example'}, {'Sec-Fetch-Site': 'cross-site'}):
        assert client.post('/api/sessions', json={'table': '07'}, headers=headers).status_code == 403
    client.headers.pop('Origin')
    assert client.post('/api/sessions', json={'table': '07'}).status_code == 403
    client.headers['Origin'] = 'http://testserver'
    assert client.post('/api/sessions', content='table=07', headers={'Content-Type': 'application/x-www-form-urlencoded'}).status_code == 415
    assert client.post('/api/sessions', json=['bad']).status_code == 400
    assert client.post('/api/sessions', content='x' * 40000, headers={'Content-Type': 'application/json'}).status_code == 413


def test_login_rate_limit_is_persistent(app, client):
    for _ in range(10):
        assert client.post('/api/auth/login', json={'username': 'nobody', 'password': 'wrong'}).status_code == 401
    assert client.post('/api/auth/login', json={'username': 'admin', 'password': PASSWORD}).status_code == 429
    reopened = create_app(app.state.store.path, public_base_url='http://testserver', development=True)
    with TestClient(reopened) as another:
        assert another.post('/api/auth/login', json={'username': 'admin', 'password': PASSWORD}).status_code == 429


def test_pairing_is_one_time_and_credentials_are_hash_only(app, client):
    credentials, code = pair(client)
    assert client.post('/api/devices/pair', json={'code': code}).status_code == 401
    records = client.get('/api/admin/devices').json()
    assert len(records) == 1 and records[0]['table'] == '07'
    assert not any('token' in key or 'hash' in key or 'code' in key for key in records[0])
    with app.state.store.connect() as db:
        dump = '\n'.join(db.iterdump())
    assert credentials['device_token'] not in dump
    assert code not in dump and code.replace('-', '') not in dump
    assert PASSWORD not in dump
    with device_client(app, credentials) as device:
        boot = device.get('/api/bootstrap').json()
        assert boot['access'] == {'role': 'device', 'table': '07', 'device_id': credentials['device_id']}
        assert boot['deployment'] == 'linux'
        assert credentials['device_token'] not in json.dumps(boot)


def test_pairing_race_consumes_once(app, client):
    login(client)
    code = client.post('/api/admin/pair-codes', json={'name': 'Race', 'table': '03'}).json()['code']
    def attempt(_):
        with TestClient(app) as worker:
            return worker.post('/api/devices/pair', json={'code': code}).status_code
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(attempt, range(8)))
    assert results.count(200) == 1
    assert results.count(401) == 7
    assert len(app.state.auth.devices()) == 1


@pytest.mark.parametrize('method,path,body', [
    ('GET', '/api/orders', None), ('GET', '/api/calls', None), ('GET', '/api/admin/devices', None),
    ('POST', '/api/admin/pair-codes', {'name': 'Attack', 'table': '08'}),
    ('POST', '/api/auth/logout', None), ('PATCH', '/api/settings', {'assistant_name': 'Changed'}),
    ('PATCH', '/api/products/classic', {'price_cents': 1}), ('POST', '/api/calls', {'session_id': 'foreign'}),
])
def test_devices_cannot_access_administration(app, client, method, path, body):
    credentials, _ = pair(client)
    with device_client(app, credentials) as device:
        response = device.request(method, path, json=body)
        assert response.status_code == 403


def test_device_cannot_change_table_or_access_other_sessions_even_same_table(app, client):
    first, _ = pair(client, 'Primeiro')
    second, _ = pair(client, 'Segundo')
    with device_client(app, first) as one, device_client(app, second) as two:
        assert one.post('/api/sessions', json={'table': '08'}).status_code == 403
        own = one.post('/api/sessions', json={'table': '07'}).json()
        foreign = two.post('/api/sessions', json={'table': '07'}).json()
        assert own['table'] == foreign['table'] == '07'
        assert one.get('/api/sessions/' + own['id']).status_code == 200
        for suffix in ('', '/order-status'):
            assert one.get('/api/sessions/' + foreign['id'] + suffix).status_code == 404
        for suffix, body in (('/action', {'action': 'call_waiter'}), ('/chat', {'text': 'chamar garçom', 'mode': 'demo'})):
            assert one.post('/api/sessions/' + foreign['id'] + suffix, json=body).status_code == 404
        assert one.post('/api/voice/token', json={'session_id': foreign['id']}).status_code == 404
        assert one.post('/api/voice/token', json={'session_id': {'bad': 'id'}}).status_code == 404
        assert app.state.store.records('calls') == []


def test_invalid_bearer_does_not_fall_back_to_admin_cookie(app, client):
    login(client)
    assert client.get('/api/orders', headers={'Authorization': 'Bearer invalid'}).status_code == 401


def test_device_revocation_is_immediate_and_persistent(app, client):
    credentials, _ = pair(client)
    with device_client(app, credentials) as device:
        s = device.post('/api/sessions', json={'table': '07'}).json()
        assert device.get('/api/sessions/' + s['id']).status_code == 200
        response = client.post('/api/admin/devices/' + credentials['device_id'] + '/revoke')
        assert response.status_code == 200 and response.json()['revoked_at']
        assert device.get('/api/bootstrap').status_code == 401
        assert device.post('/api/sessions/' + s['id'] + '/action', json={'action': 'call_waiter'}).status_code == 401
    reopened = create_app(app.state.store.path, public_base_url='http://testserver', development=True)
    with device_client(reopened, credentials) as device:
        assert device.get('/api/bootstrap').status_code == 401


def test_device_order_status_urgent_calls_and_admin_kitchen_share_database(app, client):
    credentials, _ = pair(client)
    with device_client(app, credentials) as device:
        s = device.post('/api/sessions', json={'table': '07'}).json()
        path = '/api/sessions/' + s['id'] + '/action'
        added = device.post(path, json={'action': 'add_item', 'product_id': 'classic', 'quantity': 1}).json()
        review = device.post(path, json={'action': 'review_order'}).json()
        submitted = device.post(path, json={'action': 'confirm_order', 'revision': review['session']['revision'], 'confirmed': True}).json()
        order = submitted['order']
        assert client.get('/api/orders').json()[0]['id'] == order['id']
        client.patch('/api/orders/' + order['id'], json={'status': 'preparing'})
        status = device.get('/api/sessions/' + s['id'] + '/order-status').json()
        assert status['orders'][0]['status'] == 'preparing'
        first = device.post(path, json={'action': 'call_waiter', 'request_id': 'intent-one'}).json()['call']
        retry = device.post(path, json={'action': 'call_waiter', 'request_id': 'intent-one'}).json()['call']
        reinforced = device.post(path, json={'action': 'call_waiter', 'request_id': 'intent-two'}).json()['call']
        assert first['id'] == retry['id'] == reinforced['id']
        assert retry['request_count'] == 1 and reinforced['request_count'] == 2
        assert first['created_at'] == reinforced['created_at']
        assert client.get('/api/calls').json()[0]['request_count'] == 2


def test_voice_secret_is_ephemeral_scoped_and_limited(app, client, monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'server-only-test-sentinel')
    calls = []
    async def upstream(path, payload, key):
        calls.append((path, payload, key))
        return {'value': 'ephemeral-test', 'expires_at': 1234}
    monkeypatch.setattr(core, 'openai_post', upstream)
    credentials, _ = pair(client)
    with device_client(app, credentials) as device:
        s = device.post('/api/sessions', json={'table': '07'}).json()
        for _ in range(5):
            response = device.post('/api/voice/token', json={'session_id': s['id']})
            assert response.json() == {'value': 'ephemeral-test', 'expires_at': 1234}
        assert device.post('/api/voice/token', json={'session_id': s['id']}).status_code == 429
        assert 'server-only-test-sentinel' not in json.dumps(device.get('/api/bootstrap').json())
    assert len(calls) == 5
    payload = calls[0][1]
    assert payload['expires_after']['seconds'] == 60
    assert payload['session']['audio']['output']['voice'] == 'marin'
    assert len(payload['session']['audio']['input']['transcription']['prompt']) <= 900
    assert any(tool['name'] == 'get_order_status' for tool in payload['session']['tools'])


def test_password_reset_revokes_existing_login(app, client):
    login(client)
    app.state.auth.replace_admin_password('admin', 'A-new-test-password-481!')
    assert client.get('/api/bootstrap').status_code == 401
    assert client.post('/api/auth/login', json={'username': 'admin', 'password': PASSWORD}).status_code == 401
    assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'A-new-test-password-481!'}).status_code == 200


def test_admin_password_has_no_default_and_database_permissions(app):
    for password in ('', '123456', 'a' * 1025):
        with pytest.raises(core.APIError):
            app.state.auth.create_admin('new', password)
    with pytest.raises(core.APIError):
        app.state.auth.create_admin('admin', PASSWORD)
    assert app.state.store.path.stat().st_mode & 0o777 == 0o600


def test_expired_pair_code_and_session_are_rejected(app, client):
    login(client)
    code = client.post('/api/admin/pair-codes', json={'name': 'Expirado', 'table': '07'}).json()['code']
    with app.state.auth.connect() as db:
        db.execute('UPDATE auth_pair_codes SET expires_at=0')
    assert client.post('/api/devices/pair', json={'code': code}).status_code == 401
    with app.state.auth.connect() as db:
        db.execute('UPDATE auth_sessions SET expires_at=0')
    assert client.get('/api/bootstrap').status_code == 401


def test_management_backup_is_consistent_private_and_never_overwrites(app, tmp_path, capsys):
    from server.manage import main
    output = tmp_path / 'backup' / 'copy.sqlite3'
    main(['--db', str(app.state.store.path), 'backup', '--output', str(output)])
    assert output.stat().st_mode & 0o777 == 0o600
    with sqlite3.connect(output) as db:
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert db.execute('SELECT COUNT(*) FROM auth_admins').fetchone()[0] == 1
    original = output.read_bytes()
    with pytest.raises(SystemExit):
        main(['--db', str(app.state.store.path), 'backup', '--output', str(output)])
    assert output.read_bytes() == original
    missing = tmp_path / 'missing.sqlite3'
    with pytest.raises(SystemExit):
        main(['--db', str(missing), 'backup', '--output', str(tmp_path / 'should-not-exist.sqlite3')])
    assert not missing.exists() and not (tmp_path / 'should-not-exist.sqlite3').exists()
