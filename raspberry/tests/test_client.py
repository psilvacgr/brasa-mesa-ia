import asyncio
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

MODULE_PATH = Path(__file__).resolve().parents[1] / 'client.py'
spec = importlib.util.spec_from_file_location('mesa_thin_client', MODULE_PATH)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
TOKEN = 'test-device-token-' + 'a' * 43
SESSION = 'a' * 32


@pytest.fixture
def config_file(tmp_path):
    path = tmp_path / 'private' / 'device.json'
    module.save_config(path, {'server_url': 'https://restaurant.example', 'device_id': 'device-07', 'device_token': TOKEN, 'table': '07', 'gpio_pin': None})
    return path


def bootstrap():
    return {'products': [], 'settings': {}, 'voice': {'configured': True}, 'hardware': {'available': False},
            'deployment': 'linux', 'access': {'role': 'device', 'table': '07', 'device_id': 'device-07'}}


def fixture(config_file, handler=None, **kwargs):
    received = []
    def upstream(request):
        received.append(request)
        if handler:
            return handler(request)
        return httpx.Response(200, json=bootstrap() if request.url.path == '/api/bootstrap' else {'ok': True})
    app = module.create_app(config_path=config_file, transport=httpx.MockTransport(upstream), **kwargs)
    return app, received


def test_unpaired_starts_with_pairing_instructions(tmp_path):
    app = module.create_app(config_path=tmp_path / 'missing.json')
    with TestClient(app, base_url='http://localhost:8080') as client:
        page = client.get('/')
        assert page.status_code == 200
        assert 'código temporário' in page.text
        response = client.get('/api/bootstrap')
        assert response.status_code == 401
        assert response.json()['code'] == 'DEVICE_NOT_PAIRED'


def test_private_config_is_written_atomically_and_only_after_pairing(tmp_path):
    destination = tmp_path / 'private' / 'device.json'
    received = []
    def upstream(request):
        received.append(request)
        return httpx.Response(200, json={'device_id': 'device-07', 'device_token': TOKEN, 'table': '07', 'admin_password': 'not-to-save'})
    public = asyncio.run(module.pair_device('https://restaurant.example/', 'ABC123-XYZ', destination, transport=httpx.MockTransport(upstream)))
    assert public == {'device_id': 'device-07', 'table': '07'}
    data = json.loads(destination.read_text())
    assert data['device_token'] == TOKEN
    assert 'admin_password' not in data
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    assert stat.S_IMODE(destination.parent.stat().st_mode) == 0o700
    assert json.loads(received[0].content) == {'code': 'ABC123-XYZ'}
    assert 'authorization' not in received[0].headers
    assert not list(destination.parent.glob('*.tmp'))


@pytest.mark.parametrize('origin', [
    'http://restaurant.example', 'https://name:password@restaurant.example', 'https://restaurant.example/api',
    'https://restaurant.example?key=x', 'https://restaurant.example#fragment', 'file:///etc/passwd',
    'https://restaurant.example\\@elsewhere.example', ' https://restaurant.example', 'https://restaurant.example:99999',
])
def test_upstream_url_rejects_insecure_or_ambiguous_origins(origin):
    with pytest.raises(module.ClientError):
        module.server_url(origin)


def test_dev_http_is_an_explicit_loopback_only_exception():
    for origin in ['http://127.0.0.1:9000', 'http://localhost:9000', 'http://[::1]:9000']:
        assert module.server_url(origin, True) == origin
        with pytest.raises(module.ClientError):
            module.server_url(origin)
    for origin in ['http://192.168.1.5:9000', 'http://restaurant.example']:
        with pytest.raises(module.ClientError):
            module.server_url(origin, True)


def test_pairing_rejection_does_not_write_file(tmp_path):
    path = tmp_path / 'device.json'
    def upstream(request):
        return httpx.Response(401, json={'device_token': TOKEN, 'error': TOKEN})
    with pytest.raises(module.ClientError) as error:
        asyncio.run(module.pair_device('https://restaurant.example', 'ABC123', path, transport=httpx.MockTransport(upstream)))
    assert error.value.code == 'PAIRING_REJECTED'
    assert TOKEN not in error.value.message
    assert not path.exists()


def test_pairing_does_not_follow_redirect_or_send_code_elsewhere(tmp_path):
    received = []
    def upstream(request):
        received.append(request)
        return httpx.Response(307, headers={'location': 'https://evil.example/collect'})
    with pytest.raises(module.ClientError):
        asyncio.run(module.pair_device('https://restaurant.example', 'ABC123', tmp_path / 'device.json', transport=httpx.MockTransport(upstream)))
    assert len(received) == 1


def test_pairing_network_error_has_no_secret_or_internal_exception_details(tmp_path):
    def upstream(request):
        raise httpx.ConnectError('private debug ' + TOKEN, request=request)
    with pytest.raises(module.ClientError) as error:
        asyncio.run(module.pair_device('https://restaurant.example', 'ABC123', tmp_path / 'device.json', transport=httpx.MockTransport(upstream)))
    assert error.value.code == 'SERVER_UNREACHABLE'
    assert TOKEN not in error.value.message


def test_bootstrap_pins_device_and_only_exposes_local_hardware(config_file):
    app, received = fixture(config_file)
    with TestClient(app, base_url='http://localhost:8080') as client:
        response = client.get('/api/bootstrap')
        assert response.status_code == 200
        assert response.json()['access']['table'] == '07'
        assert response.json()['deployment'] == 'raspberry'
        assert response.json()['hardware'] == {'available': False, 'gpio_pin': None}
        assert TOKEN not in response.text
        assert response.headers['cache-control'] == 'no-store'
    assert received[0].headers['authorization'] == 'Bearer ' + TOKEN


def test_browser_credentials_and_origins_never_reach_upstream(config_file):
    app, received = fixture(config_file)
    with TestClient(app, base_url='http://localhost:8080') as client:
        response = client.post('/api/sessions', json={'table': '07'}, headers={'Authorization': 'Bearer admin-browser-token', 'Cookie': 'admin=browser-session', 'Origin': 'http://localhost:8080', 'Referer': 'http://localhost:8080/?secret=not-for-server'})
        assert response.status_code == 200
    headers = received[0].headers
    assert headers['authorization'] == 'Bearer ' + TOKEN
    assert 'cookie' not in headers and 'origin' not in headers and 'referer' not in headers
    assert headers['host'] == 'restaurant.example'


@pytest.mark.parametrize('method,path', [
    ('GET', '/api/orders'), ('GET', '/api/calls'), ('PATCH', '/api/settings'), ('POST', '/api/auth/login'),
    ('GET', '/api/admin/devices'), ('POST', '/api/admin/pair-codes'), ('PATCH', '/api/products/classic'),
    ('DELETE', '/api/sessions/' + SESSION), ('POST', '/api/sessions/' + SESSION + '/../../admin/pair-codes'),
    ('POST', '/api/sessions/' + SESSION + '%2faction'), ('POST', '/api/sessions/' + SESSION + '%252faction'),
    ('POST', '/api/sessions/' + SESSION + '\\action'), ('POST', '/api/sessions/unknown/action'),
])
def test_proxy_allowlist_cannot_reach_management_routes(config_file, method, path):
    app, received = fixture(config_file)
    with TestClient(app, base_url='http://localhost:8080') as client:
        response = client.request(method, path, json={})
        assert response.status_code == 403
    assert received == []


@pytest.mark.parametrize('host', ['evil.example:8080', '192.168.1.10:8080', 'localhost.evil.example:8080', 'localhost:9999', 'localhost'])
def test_host_guard_blocks_lan_and_dns_rebinding(config_file, host):
    app, received = fixture(config_file)
    with TestClient(app, base_url='http://localhost:8080') as client:
        assert client.get('/api/bootstrap', headers={'Host': host}).status_code == 403
    assert received == []


@pytest.mark.parametrize('headers', [{'Origin': 'https://evil.example'}, {'Origin': 'null'}, {'Sec-Fetch-Site': 'cross-site'}])
def test_cross_origin_requests_never_reach_upstream(config_file, headers):
    app, received = fixture(config_file)
    with TestClient(app, base_url='http://localhost:8080') as client:
        assert client.post('/api/sessions', json={}, headers=headers).status_code == 403
    assert received == []


def test_device_cannot_select_another_table(config_file):
    app, received = fixture(config_file)
    with TestClient(app, base_url='http://localhost:8080') as client:
        response = client.post('/api/sessions', json={'table': '08'})
        assert response.status_code == 403
        assert response.json()['code'] == 'DEVICE_SCOPE'
        assert client.post('/api/sessions', json={}).status_code == 200
    assert len(received) == 1 and json.loads(received[0].content)['table'] == '07'


def test_session_and_voice_routes_proxy_without_adding_local_database(config_file):
    app, received = fixture(config_file)
    with TestClient(app, base_url='http://localhost:8080') as client:
        for method, path, body in [
            ('GET', f'/api/sessions/{SESSION}', None),
            ('GET', f'/api/sessions/{SESSION}/order-status?order_number=12', None),
            ('POST', f'/api/sessions/{SESSION}/action', {'action': 'get_order_status'}),
            ('POST', f'/api/sessions/{SESSION}/chat', {'text': 'Como está meu pedido?'}),
            ('POST', '/api/voice/token', {'session_id': SESSION}),
        ]:
            assert client.request(method, path, json=body).status_code == 200
    assert len(received) == 5
    assert received[1].url.query == b'order_number=12'
    assert not list(config_file.parent.glob('*.sqlite*'))


@pytest.mark.parametrize('path', ['/api/bootstrap?url=https://evil.example', f'/api/sessions/{SESSION}/order-status?order_number=2&url=x', f'/api/sessions/{SESSION}/order-status?order_number=not-a-number'])
def test_query_parameters_cannot_redirect_upstream(config_file, path):
    app, received = fixture(config_file)
    with TestClient(app, base_url='http://localhost:8080') as client:
        assert client.get(path).status_code == 400
    assert received == []


def test_invalid_and_large_json_are_rejected_before_network(config_file):
    app, received = fixture(config_file)
    with TestClient(app, base_url='http://localhost:8080') as client:
        assert client.post('/api/sessions', json=['not-object']).status_code == 400
        assert client.post('/api/sessions', content='{}', headers={'content-type': 'text/plain'}).status_code == 400
        assert client.post('/api/sessions', content='{', headers={'content-type': 'application/json'}).status_code == 400
        assert client.post('/api/sessions', json={'text': 'a' * 33000}).status_code == 413
    assert received == []


def test_misconfigured_or_revoked_device_never_becomes_admin(config_file):
    app, _ = fixture(config_file, lambda request: httpx.Response(401, json={'device_token': TOKEN, 'error': TOKEN}))
    with TestClient(app, base_url='http://localhost:8080') as client:
        result = client.get('/api/bootstrap')
        assert result.status_code == 401 and result.json()['code'] == 'DEVICE_REVOKED'
        assert TOKEN not in result.text
    app, _ = fixture(config_file, lambda request: httpx.Response(200, json={**bootstrap(), 'access': {'role': 'admin'}}))
    with TestClient(app, base_url='http://localhost:8080') as client:
        assert client.get('/api/bootstrap').status_code == 403


def test_upstream_does_not_leak_device_token_or_secret_fields(config_file):
    response = {'message': 'echo ' + TOKEN, 'nested': {'device_token': TOKEN, 'OPENAI_API_KEY': 'not-a-real-key', 'password': 'admin'}, 'free': 'sk-' + 'x' * 35, 'safe': 'value'}
    app, _ = fixture(config_file, lambda request: httpx.Response(200, json=response))
    with TestClient(app, base_url='http://localhost:8080') as client:
        result = client.get(f'/api/sessions/{SESSION}')
        assert TOKEN not in result.text and 'not-a-real-key' not in result.text
        assert 'sk-' + 'x' * 35 not in result.text
        assert result.json()['nested'] == {}


def test_ephemeral_voice_token_is_allowed_but_device_token_is_not(config_file):
    app, _ = fixture(config_file, lambda request: httpx.Response(200, json={'value': 'ek_short_lived_test', 'expires_at': 123, 'device_token': TOKEN}))
    with TestClient(app, base_url='http://localhost:8080') as client:
        result = client.post('/api/voice/token', json={'session_id': SESSION})
        assert result.json() == {'value': 'ek_short_lived_test', 'expires_at': 123}


def test_proxy_does_not_follow_redirect(config_file):
    app, received = fixture(config_file, lambda request: httpx.Response(307, headers={'location': 'https://evil.example/collect'}))
    with TestClient(app, base_url='http://localhost:8080') as client:
        assert client.get('/api/bootstrap').json()['code'] == 'SERVER_REDIRECT'
    assert len(received) == 1


def test_network_and_non_json_errors_are_safe(config_file):
    def failed(request):
        raise httpx.ConnectError('private details ' + TOKEN, request=request)
    app, _ = fixture(config_file, failed)
    with TestClient(app, base_url='http://localhost:8080') as client:
        result = client.get('/api/bootstrap')
        assert result.status_code == 502 and TOKEN not in result.text
    app, _ = fixture(config_file, lambda request: httpx.Response(502, text='private debug ' + TOKEN))
    with TestClient(app, base_url='http://localhost:8080') as client:
        result = client.get('/api/bootstrap')
        assert result.status_code == 502 and TOKEN not in result.text


def test_config_file_permissions_and_symlinks_are_rejected(config_file, tmp_path):
    config_file.chmod(0o644)
    with pytest.raises(module.ClientError) as error:
        module.load_config(config_file)
    assert error.value.code == 'DEVICE_CONFIG_UNSAFE'
    config_file.chmod(0o600)
    alias = tmp_path / 'alias.json'
    alias.symlink_to(config_file)
    with pytest.raises(module.ClientError):
        module.load_config(alias)


def test_static_assets_cannot_expose_runtime_config(config_file, tmp_path):
    web = tmp_path / 'web'
    web.mkdir()
    (web / 'index.html').write_text('<h1>Interface</h1>')
    (web / 'images').mkdir()
    (web / 'images/leak.svg').symlink_to(config_file)
    (web / 'config.json').write_text(json.dumps({'device_token': TOKEN}))
    app, _ = fixture(config_file, web_path=web)
    with TestClient(app, base_url='http://localhost:8080') as client:
        assert client.get('/').text == '<h1>Interface</h1>'
        assert client.get('/images/leak.svg').status_code == 404
        assert client.get('/config.json').status_code == 404
        assert client.get('/../private/device.json').status_code == 404


def test_websocket_is_only_same_origin_and_paired(config_file):
    app, _ = fixture(config_file)
    with TestClient(app, base_url='http://localhost:8080') as client:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect('ws://localhost:8080/api/hardware/events', headers={'Origin': 'https://evil.example'}):
                pass
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect('ws://localhost:8080/api/hardware/events'):
                pass
        with client.websocket_connect('ws://localhost:8080/api/hardware/events', headers={'Origin': 'http://localhost:8080'}) as websocket:
            assert websocket.receive_json() == {'type': 'hardware_control', 'active': True}
            client.portal.call(app.state.hardware.broadcast)
            assert websocket.receive_json() == {'type': 'button_pressed'}


def test_gpio_press_debounces_before_broadcast(monkeypatch):
    async def scenario():
        bridge = module.Hardware()
        await bridge.start()
        socket = FakeSocket()
        await bridge.attach(socket)
        now = [0.0]
        monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: now[0]))
        # The first press must work even at zero; GPIO callbacks may arrive
        # from a background thread. Fast repeated edges are ignored.
        for stamp in [0.0, 0.01, 0.19, 0.21]:
            now[0] = stamp
            await asyncio.to_thread(bridge._pressed)
            await asyncio.sleep(0)
        assert socket.messages.count({'type': 'button_pressed'}) == 2
        await bridge.stop()
    monkeypatch.delenv('GPIO_PIN', raising=False)
    asyncio.run(scenario())


class FakeSocket:
    def __init__(self):
        self.messages = []
        self.closed = False
        self.fail_send = False

    async def send_json(self, value):
        if self.fail_send:
            raise RuntimeError('connection closed')
        self.messages.append(value)

    async def close(self):
        self.closed = True


class FakeButton:
    def __init__(self, pin, *, pull_up, bounce_time):
        self.pin, self.pull_up, self.bounce_time = pin, pull_up, bounce_time
        self.when_pressed = None
        self.pressed = False
        self.close_calls = 0

    def press(self):
        if not self.pressed:
            self.pressed = True
            if self.when_pressed:
                self.when_pressed()

    def release(self):
        self.pressed = False

    def close(self):
        self.close_calls += 1


def test_gpio_lifecycle_uses_pull_up_200ms_and_no_repeat_while_held(monkeypatch):
    created = []
    def build_button(*args, **kwargs):
        button = FakeButton(*args, **kwargs)
        created.append(button)
        return button
    monkeypatch.setitem(sys.modules, 'gpiozero', SimpleNamespace(Button=build_button))
    monkeypatch.delenv('GPIO_PIN', raising=False)
    async def scenario():
        bridge = module.Hardware(26)
        await bridge.start()
        await bridge.start()
        assert len(created) == 1
        button = created[0]
        assert (button.pin, button.pull_up, button.bounce_time) == (26, True, 0.2)
        socket = FakeSocket()
        await bridge.attach(socket)
        now = [10.0]
        monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: now[0]))
        button.press()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        now[0] = 11.0
        button.press()  # Still held: gpiozero does not emit another edge.
        await asyncio.sleep(0)
        assert socket.messages.count({'type': 'button_pressed'}) == 1
        button.release()
        button.press()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert socket.messages.count({'type': 'button_pressed'}) == 2
        await bridge.stop()
        await bridge.stop()
        assert button.close_calls == 1 and button.when_pressed is None
        assert bridge.pin is None and bridge.loop is None and not bridge.tasks
        assert socket.closed
        bridge._pressed()  # A late GPIO callback cannot resurrect an event.
        await bridge.start()
        assert len(created) == 2
        await bridge.stop()
    asyncio.run(scenario())


def test_gpio_permission_failure_is_clear_and_preserves_screen_control(monkeypatch, capsys):
    def denied(*args, **kwargs):
        raise PermissionError('private exception details')
    monkeypatch.setitem(sys.modules, 'gpiozero', SimpleNamespace(Button=denied))
    monkeypatch.delenv('GPIO_PIN', raising=False)
    bridge = module.Hardware(26)
    asyncio.run(bridge.start())
    assert bridge.button is None and bridge.pin is None
    message = capsys.readouterr().out
    assert 'sem permissão' in message and 'grupo gpio' in message
    assert 'controle pela tela continua disponível' in message
    assert 'private exception details' not in message
    asyncio.run(bridge.stop())


def test_missing_gpio_library_does_not_prevent_application_start(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, 'gpiozero', None)
    monkeypatch.delenv('GPIO_PIN', raising=False)
    bridge = module.Hardware(26)
    asyncio.run(bridge.start())
    assert bridge.button is None
    assert 'python3-gpiozero e python3-lgpio' in capsys.readouterr().out
    asyncio.run(bridge.stop())


def test_only_latest_browser_receives_button_and_older_browser_is_not_reconnected():
    async def scenario():
        bridge = module.Hardware()
        older, newer = FakeSocket(), FakeSocket()
        await bridge.attach(older)
        await bridge.attach(newer)
        await bridge.attach(newer)  # Registration is idempotent.
        assert older.messages == [
            {'type': 'hardware_control', 'active': True},
            {'type': 'hardware_control', 'active': False},
        ]
        assert newer.messages == [{'type': 'hardware_control', 'active': True}]
        assert not older.closed
        await bridge.broadcast()
        assert newer.messages[-1] == {'type': 'button_pressed'}
        assert {'type': 'button_pressed'} not in older.messages
        await bridge.detach(newer)
        assert older.messages[-1] == {'type': 'hardware_control', 'active': True}
        await bridge.broadcast()
        assert older.messages[-1] == {'type': 'button_pressed'}
        await bridge.detach(older)
        await bridge.broadcast()
        assert bridge.active_client is None and not bridge.clients
    asyncio.run(scenario())


def test_failed_socket_is_removed_without_replaying_a_possibly_delivered_click():
    async def scenario():
        bridge = module.Hardware()
        older, newer = FakeSocket(), FakeSocket()
        await bridge.attach(older)
        await bridge.attach(newer)
        newer.fail_send = True
        await bridge.broadcast()
        assert newer not in bridge.clients and bridge.active_client is older
        assert {'type': 'button_pressed'} not in older.messages
        await bridge.broadcast()
        assert older.messages[-1] == {'type': 'button_pressed'}
    asyncio.run(scenario())


def test_gpio_callback_after_loop_shutdown_is_ignored():
    bridge = module.Hardware()
    loop = asyncio.new_event_loop()
    bridge.loop = loop
    loop.close()
    bridge._pressed()
    assert not bridge.tasks


def test_a_queued_gpio_callback_cannot_survive_stop_and_restart(monkeypatch):
    monkeypatch.delenv('GPIO_PIN', raising=False)
    async def scenario():
        bridge = module.Hardware()
        await bridge.start()
        bridge._pressed()
        await bridge.stop()
        await bridge.start()
        socket = FakeSocket()
        await bridge.attach(socket)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert socket.messages == [{'type': 'hardware_control', 'active': True}]
        await bridge.stop()
    asyncio.run(scenario())


def test_websocket_ownership_messages_and_latest_consumer_integrate(config_file):
    app, _ = fixture(config_file)
    with TestClient(app, base_url='http://localhost:8080') as client:
        with client.websocket_connect('ws://localhost:8080/api/hardware/events', headers={'Origin': 'http://localhost:8080'}) as older:
            assert older.receive_json() == {'type': 'hardware_control', 'active': True}
            with client.websocket_connect('ws://localhost:8080/api/hardware/events', headers={'Origin': 'http://localhost:8080'}) as newer:
                assert older.receive_json() == {'type': 'hardware_control', 'active': False}
                assert newer.receive_json() == {'type': 'hardware_control', 'active': True}
                client.portal.call(app.state.hardware.broadcast)
                assert newer.receive_json() == {'type': 'button_pressed'}
            assert older.receive_json() == {'type': 'hardware_control', 'active': True}
            client.portal.call(app.state.hardware.broadcast)
            assert older.receive_json() == {'type': 'button_pressed'}


def test_lifespan_releases_hardware_even_if_application_raises(config_file):
    class Bridge:
        started = False
        stopped = False
        async def start(self):
            self.started = True
        async def stop(self):
            self.stopped = True
    bridge = Bridge()
    app, _ = fixture(config_file, hardware=bridge)
    async def scenario():
        with pytest.raises(RuntimeError, match='application failure'):
            async with app.router.lifespan_context(app):
                raise RuntimeError('application failure')
        assert bridge.started and bridge.stopped
    asyncio.run(scenario())


def test_gpio_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv('GPIO_PIN', raising=False)
    bridge = module.Hardware()
    asyncio.run(bridge.start())
    assert bridge.pin is None and bridge.button is None


def test_actual_central_pairing_proxy_scope_and_revocation_integrate(tmp_path, monkeypatch):
    """Use the real central API in-memory, not a permissive mock endpoint."""
    from server.app import create_app as central_app
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    central = central_app(db_path=tmp_path / 'central.sqlite3', public_base_url='https://restaurant.example', development=False)
    transport = httpx.ASGITransport(app=central)
    first = central.state.auth.create_pair_code('Totem da mesa 07', '07')
    path = tmp_path / 'private' / 'device.json'
    credentials = asyncio.run(module.pair_device('https://restaurant.example', first['code'], path, transport=transport))
    private_token = json.loads(path.read_text())['device_token']
    other = central.state.auth.pair_device(central.state.auth.create_pair_code('Outra mesa 07', '07')['code'])
    foreign_session = central.state.store.new_session('07')
    central.state.auth.bind_session(other['device_id'], foreign_session['id'])
    local = module.create_app(config_path=path, transport=transport)
    with TestClient(local, base_url='http://localhost:8080') as client:
        menu = client.get('/api/bootstrap')
        assert menu.status_code == 200
        assert menu.json()['access']['device_id'] == credentials['device_id']
        assert menu.json()['access']['table'] == '07'
        assert private_token not in menu.text
        session = client.post('/api/sessions', json={})
        assert session.status_code == 200
        sid = session.json()['id']
        assert client.get(f'/api/sessions/{sid}').status_code == 200
        foreign = client.get(f'/api/sessions/{foreign_session["id"]}')
        assert foreign.status_code == 404
        assert foreign_session['id'] not in foreign.text
        assert client.post(f'/api/sessions/{sid}/action', json={'action': 'get_order_status'}).json()['order_status']['orders'] == []
        central.state.auth.revoke_device(credentials['device_id'])
        response = client.get('/api/bootstrap')
        assert response.status_code == 401 and response.json()['code'] == 'DEVICE_REVOKED'


def test_kiosk_serves_paired_menu_photo_only_from_its_server(config_file):
    photo = b'\xff\xd8\xff' + b'photo'
    def upstream(request):
        return httpx.Response(200, content=photo, headers={'content-type': 'image/jpeg'})
    app, requests = fixture(config_file, upstream)
    with TestClient(app, base_url='http://localhost:8080') as client:
        result = client.get('/menu-images/risoto.jpg')
        assert result.status_code == 200 and result.content == photo
        assert result.headers['content-type'] == 'image/jpeg'
        assert client.get('/menu-images/notes.txt').status_code == 404
    assert len(requests) == 1
    assert str(requests[0].url) == 'https://restaurant.example/menu-images/risoto.jpg'
    assert requests[0].headers['Authorization'] == 'Bearer ' + TOKEN


def test_kiosk_photo_redirect_is_not_forwarded(config_file):
    app, received = fixture(config_file, lambda req: httpx.Response(302, headers={'location': 'https://other.example'}))
    with TestClient(app, base_url='http://localhost:8080') as client:
        assert client.get('/menu-images/cafe.png').status_code == 502
        assert len(received) == 1


def test_pairing_again_preserves_user_selected_gpio(config_file):
    previous = module.load_config(config_file)
    module.save_config(config_file, {**previous, 'gpio_pin': 17})
    def pair(request):
        return httpx.Response(200, json={'device_id': 'next', 'table': 'Varanda A', 'device_token': 'x' * 48})
    asyncio.run(module.pair_device('https://cafe.example', 'AAA-BBB', config_file, transport=httpx.MockTransport(pair)))
    new = module.load_config(config_file)
    assert new['gpio_pin'] == 17 and new['table'] == 'Varanda A'
    assert new['device_token'] != previous['device_token']
    config_file.write_text('incomplete previous pairing')
    asyncio.run(module.pair_device('https://cafe.example', 'AAA-BBB', config_file, transport=httpx.MockTransport(pair)))
    assert module.load_config(config_file)['gpio_pin'] is None
