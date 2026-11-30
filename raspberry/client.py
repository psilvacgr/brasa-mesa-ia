"""Cliente de mesa: interface local, GPIO e proxy autenticado para o servidor central.

Não contém banco, chave OpenAI ou credenciais administrativas. A credencial limitada
do dispositivo é criada no pareamento e fica fora do pacote, com permissão 0600.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import getpass
import ipaddress
import json
import os
import re
import stat
import sys
import tempfile
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

ROOT = Path(__file__).resolve().parent
BODY_LIMIT = 32768
MAX_PHOTO_BYTES = 4 * 1024 * 1024
PHOTO_TYPES = {'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'png': 'image/png', 'webp': 'image/webp'}
SID = r'[a-fA-F0-9]{32}'
SECRET_FIELDS = {'device_token', 'api_key', 'openai_api_key', 'password', 'password_hash', 'authorization', 'admin_token', 'session_token'}


class ClientError(Exception):
    def __init__(self, message: str, code: str = 'CLIENT_CONFIGURATION', status: int = 400):
        self.message, self.code, self.status = message, code, status


def default_config_path() -> Path:
    return Path(os.getenv('MESA_DEVICE_CONFIG', str(Path.home() / '.config' / 'brasa-mesa-ia' / 'device.json')))


def server_url(value: Any, development_local_http: bool = False) -> str:
    if not isinstance(value, str) or not value or len(value) > 500 or value != value.strip() or '\\' in value or any(ord(c) < 33 for c in value):
        raise ClientError('Informe a URL HTTPS pública do servidor central.')
    try:
        parts = urlsplit(value)
        port = parts.port
        host = parts.hostname
    except ValueError:
        raise ClientError('URL do servidor inválida.')
    if not host or parts.username or parts.password or parts.query or parts.fragment or parts.path not in ('', '/'):
        raise ClientError('Use somente a origem do servidor, sem usuário, senha, caminho ou parâmetros.')
    if port is not None and not 1 <= port <= 65535:
        raise ClientError('Porta do servidor inválida.')
    local = host == 'localhost'
    with contextlib.suppress(ValueError):
        local = local or ipaddress.ip_address(host).is_loopback
    if parts.scheme != 'https' and not (development_local_http and local and parts.scheme == 'http'):
        raise ClientError('O servidor central precisa usar HTTPS válido. HTTP é permitido apenas em teste local explícito.')
    return value.rstrip('/')


def validate_config(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ClientError('Configuração do dispositivo inválida.')
    development = data.get('development_local_http') is True
    origin = server_url(data.get('server_url'), development)
    token, device, table = data.get('device_token'), data.get('device_id'), data.get('table')
    if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{32,512}', token):
        raise ClientError('Pareie o dispositivo novamente.', 'DEVICE_NOT_PAIRED', 401)
    if not isinstance(device, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', device):
        raise ClientError('Identificação do dispositivo inválida.', 'DEVICE_NOT_PAIRED', 401)
    if not isinstance(table, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 _-]{0,11}', table):
        raise ClientError('Identificação da mesa inválida.', 'DEVICE_NOT_PAIRED', 401)
    pin = data.get('gpio_pin')
    if pin is not None and (type(pin) is not int or not 2 <= pin <= 27):
        raise ClientError('GPIO_PIN deve ser um número BCM entre 2 e 27 ou ficar desativado.')
    return {**data, 'server_url': origin, 'development_local_http': development}


def load_config(path: Path) -> Optional[dict[str, Any]]:
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_file():
        raise ClientError('O arquivo de pareamento precisa ser um arquivo local regular.', 'DEVICE_CONFIG_UNSAFE', 503)
    metadata = path.stat()
    if os.name == 'posix' and (stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_uid != os.getuid()):
        raise ClientError('Proteja o arquivo de pareamento com permissão 600 e o usuário do serviço.', 'DEVICE_CONFIG_UNSAFE', 503)
    try:
        if metadata.st_size > 8192:
            raise ValueError()
        return validate_config(json.loads(path.read_text(encoding='utf-8')))
    except (ValueError, UnicodeError):
        raise ClientError('O arquivo de pareamento está inválido. Pareie novamente.', 'DEVICE_CONFIG_INVALID', 503)


def save_config(path: Path, data: dict[str, Any]) -> None:
    validate_config(data)
    if path.is_symlink() or path.parent.is_symlink():
        raise ClientError('Não use links simbólicos para o arquivo de pareamento.')
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == 'posix':
        path.parent.chmod(0o700)
    descriptor, temporary = tempfile.mkstemp(prefix='.device-', suffix='.tmp', dir=path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


async def pair_device(origin: str, code: str, path: Path, *, development_local_http: bool = False, transport=None) -> dict[str, Any]:
    origin = server_url(origin, development_local_http)
    if not isinstance(code, str) or not re.fullmatch(r'[A-Za-z0-9-]{6,40}', code.strip()):
        raise ClientError('Informe o código temporário exibido pelo administrador.')
    try:
        previous = load_config(path)
    except ClientError as error:
        if error.code == 'DEVICE_CONFIG_UNSAFE':
            raise
        # An explicit re-pair can also recover an invalid local pairing.
        previous = None
    gpio_pin = previous.get('gpio_pin') if previous else None
    try:
        async with httpx.AsyncClient(transport=transport, timeout=20, follow_redirects=False, trust_env=False) as client:
            response = await client.post(origin + '/api/devices/pair', json={'code': code.strip()}, headers={'Accept': 'application/json'})
    except httpx.HTTPError:
        raise ClientError('Não foi possível conectar ao servidor por HTTPS. Confira rede, endereço e certificado.', 'SERVER_UNREACHABLE', 502)
    if response.status_code != 200:
        raise ClientError('O pareamento não foi aceito. Confira o código, a validade e o endereço do servidor.', 'PAIRING_REJECTED', 401)
    try:
        result = response.json()
        data = validate_config({'server_url': origin, 'device_id': result['device_id'], 'device_token': result['device_token'],
                                'table': result['table'], 'gpio_pin': gpio_pin, 'development_local_http': development_local_http,
                                'paired_at': datetime.now(timezone.utc).isoformat()})
    except (ValueError, KeyError, TypeError, ClientError):
        raise ClientError('O servidor retornou um pareamento inválido.', 'INVALID_PAIRING_RESPONSE', 502)
    save_config(path, data)
    return {'device_id': data['device_id'], 'table': data['table']}


def safe_payload(value: Any, token: str) -> Any:
    if isinstance(value, dict):
        return {key: safe_payload(item, token) for key, item in value.items() if str(key).lower() not in SECRET_FIELDS}
    if isinstance(value, list):
        return [safe_payload(item, token) for item in value]
    if isinstance(value, str):
        return re.sub(r'\bsk-[A-Za-z0-9_-]{20,}\b', '[credencial removida]', value.replace(token, '[credencial removida]'))
    return value


def permitted(method: str, path: str) -> bool:
    if method == 'GET' and path == 'bootstrap' or method == 'POST' and path in ('sessions', 'voice/token'):
        return True
    return bool(method == 'GET' and re.fullmatch(fr'sessions/{SID}(?:/order-status)?', path)
                or method == 'POST' and re.fullmatch(fr'sessions/{SID}/(?:action|chat|activity)', path))


class Hardware:
    DEBOUNCE_SECONDS = 0.2

    def __init__(self, pin=None):
        self.requested_pin = pin
        self.button, self.pin, self.loop = None, None, None
        self.clients = {}
        self.active_client = None
        self.control_lock = asyncio.Lock()
        self.last_press = None
        self.tasks = set()
        self.generation = 0

    async def start(self):
        # A lifespan may be entered twice by a host. Never register two GPIO
        # callbacks or reserve the same line twice.
        if self.loop is not None:
            return
        self.loop = asyncio.get_running_loop()
        self.generation += 1
        self.last_press = None
        raw = os.getenv('GPIO_PIN', '').strip()
        pin = int(raw) if raw.isdecimal() else self.requested_pin
        if raw and not raw.isdecimal():
            print('GPIO indisponível: confira a configuração BCM e a pinagem da tela.', flush=True)
            return
        if pin is None:
            return
        try:
            if type(pin) is not int or not 2 <= pin <= 27:
                raise ValueError()
            from gpiozero import Button
            self.button = Button(pin, pull_up=True, bounce_time=self.DEBOUNCE_SECONDS)
            self.pin = pin
            # when_pressed is an edge, unlike when_held: holding the button
            # cannot generate repeated toggles.
            self.button.when_pressed = self._pressed
        except Exception as error:
            if self.button is not None:
                with contextlib.suppress(Exception):
                    self.button.close()
            self.button, self.pin = None, None
            if isinstance(error, ImportError):
                message = 'instale python3-gpiozero e python3-lgpio do sistema.'
            elif isinstance(error, PermissionError):
                message = 'sem permissão para o GPIO; confira o grupo gpio e os dispositivos /dev/gpiochip* e /dev/gpiomem.'
            else:
                message = 'confira a pinagem da tela, a disponibilidade do pino e as permissões do grupo gpio.'
            print(f'GPIO indisponível: {message} O controle pela tela continua disponível.', flush=True)

    def _pressed(self):
        # gpiozero invokes callbacks on its worker thread. Schedule all state
        # changes and WebSocket I/O on the application's loop.
        loop = self.loop
        if loop is not None and not loop.is_closed():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(self._schedule_press, self.generation)

    def _schedule_press(self, generation):
        if generation != self.generation or self.loop is None or self.loop.is_closed():
            return
        stamp = time.monotonic()
        if self.last_press is not None and stamp - self.last_press < self.DEBOUNCE_SECONDS:
            return
        self.last_press = stamp
        task = self.loop.create_task(self.broadcast())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _control(self, connection, active):
        try:
            await connection.send_json({'type': 'hardware_control', 'active': active})
            return True
        except Exception:
            self.clients.pop(connection, None)
            return False

    async def _promote(self):
        self.active_client = None
        while self.clients:
            candidate = next(reversed(self.clients))
            if await self._control(candidate, True):
                self.active_client = candidate
                return

    async def attach(self, connection):
        async with self.control_lock:
            if connection in self.clients:
                return
            previous = self.active_client
            self.clients[connection] = None
            # Keep the older socket connected: forcibly closing it would make
            # an automatic reconnect repeatedly steal control from the kiosk.
            if previous is not None:
                await self._control(previous, False)
            await self._promote()

    async def detach(self, connection):
        async with self.control_lock:
            self.clients.pop(connection, None)
            if connection is self.active_client:
                await self._promote()

    async def broadcast(self):
        async with self.control_lock:
            connection = self.active_client
            if connection is None:
                return
            try:
                await connection.send_json({'type': 'button_pressed'})
            except Exception:
                self.clients.pop(connection, None)
                # Do not replay this click: a failed send may already have
                # reached its browser. The next click uses the surviving tab.
                await self._promote()

    async def stop(self):
        # Disable queued callbacks before releasing the pin or sockets.
        self.loop = None
        self.generation += 1
        if self.button is not None:
            with contextlib.suppress(Exception):
                self.button.when_pressed = None
                self.button.close()
        self.button = None
        self.pin = None
        for task in self.tasks:
            task.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks.clear()
        connections = list(self.clients)
        self.clients.clear()
        self.active_client = None
        for connection in connections:
            with contextlib.suppress(Exception):
                await connection.close()


PAIRING_PAGE = '''<!doctype html><html lang="pt-BR"><head><meta name="viewport" content="width=device-width, initial-scale=1"><meta charset="utf-8"><title>Parear totem · Brasa</title><style>body{font:17px system-ui;background:#f8f8f5;color:#242923;max-width:560px;margin:12vh auto;padding:24px}h1{color:#d6552e}code{display:block;background:white;padding:16px;border-radius:10px;overflow-wrap:anywhere}p{line-height:1.7}</style></head><body><h1>Vamos conectar esta mesa.</h1><p>Peça ao administrador um código temporário em <strong>Configurações → Totens do restaurante</strong>.</p><p>No terminal do Raspberry, na pasta do cliente, execute:</p><code>./.venv/bin/python client.py pair --server https://SEU-DOMINIO</code><p>Digite o código quando solicitado e reinicie o serviço. O pacote não contém chave OpenAI nem senha administrativa.</p></body></html>'''


def create_app(config_path: Optional[Path] = None, web_path: Optional[Path] = None, *, local_port: int = 8080, transport=None, hardware=None):
    if type(local_port) is not int or not 1024 <= local_port <= 65535:
        raise ClientError('A porta local deve ficar entre 1024 e 65535.')
    path = Path(config_path or default_config_path())
    web = Path(web_path or ROOT / 'web').resolve()
    config, config_error = None, None
    try:
        config = load_config(path)
    except ClientError as error:
        config_error = error
    bridge = hardware or Hardware(config.get('gpio_pin') if config else None)
    allowed_hosts = {f'localhost:{local_port}', f'127.0.0.1:{local_port}', f'[::1]:{local_port}'}
    allowed_origins = {f'http://{host}' for host in allowed_hosts}

    @asynccontextmanager
    async def lifespan(app):
        await bridge.start()
        try:
            async with httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(45, connect=10), follow_redirects=False, trust_env=False) as upstream:
                app.state.upstream = upstream
                yield
        finally:
            await bridge.stop()

    app = FastAPI(title='Brasa · Cliente de mesa', lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.hardware = bridge
    app.state.last_activity_monotonic = None

    def local_peer(host):
        if host == 'testclient':
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False

    @app.get('/healthz')
    async def health():
        revision = ROOT / 'REVISION'
        try:
            value = revision.read_text(encoding='utf-8').strip()
            if not re.fullmatch(r'(?:[a-f0-9]{40}|[a-f0-9]{64})', value):
                value = 'unmanaged'
        except (OSError, UnicodeError):
            value = 'unmanaged'
        age = None if app.state.last_activity_monotonic is None else max(0, time.monotonic() - app.state.last_activity_monotonic)
        return JSONResponse({'status': 'ok' if config_error is None else 'configuration_error',
                             'revision': value, 'last_activity_age_seconds': age},
                            status_code=200 if config_error is None else 503)

    @app.exception_handler(ClientError)
    async def client_error(request, error):
        return JSONResponse({'error': error.message, 'code': error.code}, status_code=error.status)

    @app.middleware('http')
    async def local_only(request: Request, call_next):
        host = request.headers.get('host', '').lower()
        origin = request.headers.get('origin')
        if not request.client or not local_peer(request.client.host) or host not in allowed_hosts:
            return JSONResponse({'error': 'O cliente de mesa aceita somente acesso local.', 'code': 'LOCAL_ONLY'}, status_code=403)
        if origin is not None and origin not in allowed_origins or request.headers.get('sec-fetch-site') == 'cross-site':
            return JSONResponse({'error': 'Origem não autorizada.', 'code': 'INVALID_ORIGIN'}, status_code=403)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Content-Security-Policy'] = "frame-ancestors 'none'; base-uri 'self'; object-src 'none'"
        if request.url.path.startswith('/api/') or response.headers.get('content-type', '').startswith('text/html'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.api_route('/api/{api_path:path}', methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'])
    async def proxy(api_path: str, request: Request):
        raw_path = request.scope.get('raw_path', b'').split(b'?', 1)[0]
        if b'%' in raw_path or '\\' in api_path or '..' in api_path or not permitted(request.method, api_path):
            raise ClientError('Esta operação não está disponível no totem.', 'DEVICE_ROUTE_FORBIDDEN', 403)
        if config_error:
            raise config_error
        if config is None:
            raise ClientError('Este totem ainda não foi pareado com o restaurante.', 'DEVICE_NOT_PAIRED', 401)
        if request.url.query and (not api_path.endswith('/order-status') or list(request.query_params.keys()) != ['order_number'] or not re.fullmatch(r'[0-9]{1,10}', request.query_params['order_number'])):
            raise ClientError('Parâmetros inválidos.', 'INVALID_REQUEST', 400)
        try:
            declared = int(request.headers.get('content-length', '0'))
        except ValueError:
            raise ClientError('Solicitação inválida.', 'INVALID_REQUEST', 400)
        if declared < 0 or declared > BODY_LIMIT:
            raise ClientError('Solicitação muito grande.', 'BODY_TOO_LARGE', 413)
        content = bytearray()
        async for chunk in request.stream():
            content.extend(chunk)
            if len(content) > BODY_LIMIT:
                raise ClientError('Solicitação muito grande.', 'BODY_TOO_LARGE', 413)
        if request.method == 'POST':
            if request.headers.get('content-type', '').split(';', 1)[0].lower() != 'application/json':
                raise ClientError('Envie um objeto JSON.', 'INVALID_REQUEST', 400)
            try:
                data = json.loads(content or b'{}')
                if not isinstance(data, dict):
                    raise ValueError()
                if api_path == 'sessions':
                    if data.get('table', config['table']) != config['table']:
                        raise ClientError('Este dispositivo está vinculado a outra mesa.', 'DEVICE_SCOPE', 403)
                    data['table'] = config['table']
                content = json.dumps(data).encode()
            except (ValueError, UnicodeError):
                raise ClientError('Envie um objeto JSON válido.', 'INVALID_REQUEST', 400)
            app.state.last_activity_monotonic = time.monotonic()
        url = config['server_url'] + '/api/' + api_path
        if request.url.query:
            url += '?' + request.url.query
        try:
            upstream = await app.state.upstream.request(request.method, url, content=bytes(content) if content else None,
                headers={'Authorization': 'Bearer ' + config['device_token'], 'Accept': 'application/json', 'Content-Type': 'application/json'})
        except httpx.HTTPError:
            raise ClientError('O servidor do restaurante não respondeu. Confira a internet e tente novamente.', 'SERVER_UNREACHABLE', 502)
        if 300 <= upstream.status_code < 400:
            raise ClientError('O endereço do servidor precisa apontar diretamente para o sistema HTTPS.', 'SERVER_REDIRECT', 502)
        if upstream.status_code == 401:
            raise ClientError('Este dispositivo precisa ser pareado novamente pelo administrador.', 'DEVICE_REVOKED', 401)
        try:
            payload = upstream.json()
        except ValueError:
            raise ClientError('O servidor retornou uma resposta inválida.', 'SERVER_RESPONSE_INVALID', 502)
        payload = safe_payload(payload, config['device_token'])
        if upstream.status_code == 200 and api_path == 'bootstrap':
            if not isinstance(payload, dict) or payload.get('access', {}).get('role') != 'device' or payload.get('access', {}).get('table') != config['table']:
                raise ClientError('O servidor não reconheceu o acesso de mesa deste equipamento.', 'DEVICE_SCOPE', 403)
            payload['deployment'] = 'raspberry'
            payload['hardware'] = {'available': bridge.button is not None, 'gpio_pin': bridge.pin}
        return JSONResponse(payload, status_code=upstream.status_code)

    @app.websocket('/api/hardware/events')
    async def hardware_events(websocket: WebSocket):
        if (not websocket.client or not local_peer(websocket.client.host)
                or websocket.headers.get('host', '').lower() not in allowed_hosts
                or websocket.headers.get('origin') not in allowed_origins or config is None or config_error):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        await bridge.attach(websocket)
        try:
            while True:
                await websocket.receive_text()
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            await bridge.detach(websocket)

    @app.get('/menu-images/{name}')
    async def menu_photo(name: str):
        if config_error:
            raise config_error
        if config is None:
            raise ClientError('Pareie o totem para ver o cardápio.', 'DEVICE_NOT_PAIRED', 401)
        match = re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,99}\.(jpg|jpeg|png|webp)', name)
        if not match:
            return Response(status_code=404)
        mime = PHOTO_TYPES[match[1]]
        headers = {'Authorization': 'Bearer ' + config['device_token'], 'Accept': mime, 'Accept-Encoding': 'identity'}
        try:
            async with app.state.upstream.stream('GET', config['server_url'] + '/menu-images/' + name, headers=headers) as source:
                if source.status_code != 200:
                    return Response(status_code=source.status_code if source.status_code in (401, 403, 404) else 502)
                if source.headers.get('content-type') != mime or source.headers.get('content-encoding', 'identity') != 'identity':
                    return Response(status_code=502)
                image = bytearray()
                async for chunk in source.aiter_bytes(chunk_size=65536):
                    if len(image) + len(chunk) > MAX_PHOTO_BYTES:
                        return Response(status_code=502)
                    image.extend(chunk)
        except httpx.HTTPError:
            return Response(status_code=502)
        return Response(bytes(image), media_type=mime, headers={'Cache-Control': 'private, no-store'})

    @app.get('/{asset_path:path}')
    async def static(asset_path: str):
        if config is None or config_error:
            if asset_path in ('', 'index.html'):
                return HTMLResponse(PAIRING_PAGE, status_code=200 if config_error is None else 503)
            raise ClientError('Pareie este totem primeiro.', 'DEVICE_NOT_PAIRED', 401)
        if asset_path and asset_path not in ('index.html', 'favicon.svg') and not re.fullmatch(r'(?:assets|images)/[A-Za-z0-9_./-]+\.(?:css|js|png|jpe?g|webp|svg|gif|ico|woff2?)', asset_path):
            raise ClientError('Arquivo não encontrado.', 'NOT_FOUND', 404)
        target = (web / asset_path).resolve()
        if target.is_relative_to(web) and target.is_file():
            return FileResponse(target)
        index = web / 'index.html'
        if asset_path in ('', 'index.html') and index.is_file():
            return FileResponse(index)
        if not index.is_file():
            return HTMLResponse('<h1>Brasa · Mesa IA</h1><p>A interface não está instalada. Use o pacote completo do cliente Raspberry.</p>', status_code=503)
        raise ClientError('Arquivo não encontrado.', 'NOT_FOUND', 404)

    return app


def main():
    parser = argparse.ArgumentParser(description='Cliente de mesa Brasa · Mesa IA')
    parser.add_argument('--config', type=Path, default=default_config_path(), help='Arquivo de pareamento privado do usuário do serviço.')
    commands = parser.add_subparsers(dest='command', required=True)
    pair = commands.add_parser('pair', help='Parear usando código temporário do administrador.')
    pair.add_argument('--server', required=True, help='URL HTTPS do servidor central.')
    pair.add_argument('--replace', action='store_true', help='Substituir um pareamento anterior neste equipamento.')
    pair.add_argument('--development-local-http', action='store_true', help='Somente testes contra HTTP em loopback.')
    serve = commands.add_parser('serve', help='Abrir interface e botão somente em loopback.')
    serve.add_argument('--port', type=int, default=os.getenv('MESA_LOCAL_PORT', '8080'))
    args = parser.parse_args()
    try:
        if args.command == 'pair':
            if args.config.exists() and not args.replace:
                raise ClientError('Este usuário já possui um pareamento. Use --replace para substituí-lo.')
            code = getpass.getpass('Código temporário de pareamento: ')
            result = asyncio.run(pair_device(args.server, code, args.config, development_local_http=args.development_local_http))
            print(f"Pareamento concluído para a mesa {result['table']}. Reinicie o serviço do cliente.")
        else:
            import uvicorn
            uvicorn.run(create_app(args.config, local_port=args.port), host='127.0.0.1', port=args.port, access_log=False)
    except (ClientError, ValueError) as error:
        print(error.message if isinstance(error, ClientError) else 'Configuração inválida.', file=sys.stderr)
        raise SystemExit(1)


if __name__ == '__main__':
    main()
