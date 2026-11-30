"""Central Linux application. All API access is authenticated, including loopback."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse

from . import core, deployment, menu_images
from .auth import AuthStore
from .client_updates import package_response, snapshot_package

PROJECT_ROOT = Path(__file__).resolve().parents[1]
COOKIE_NAME = 'brasa_admin'
PUBLIC_API = {'/api/auth/login', '/api/auth/session', '/api/devices/pair'}
DEVICE_PATH = re.compile(r'^/api/(?:bootstrap|sessions(?:/[A-Za-z0-9_-]{1,100}(?:/(?:action|chat|order-status|activity))?)?|voice/token|client-update/(?:manifest|package))$')
SAFE_METHODS = {'GET', 'HEAD', 'OPTIONS'}


def configuration(public_base_url=None, development=None):
    load_dotenv(PROJECT_ROOT / '.env', override=False)
    dev = os.getenv('MESA_DEVELOPMENT') == '1' if development is None else development
    base = (public_base_url or os.getenv('PUBLIC_BASE_URL', '')).strip().rstrip('/')
    parsed = urlsplit(base)
    local_names = {'localhost', '127.0.0.1', '::1', 'testserver', 'terminal.local'}
    if (not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path or parsed.scheme not in ('http', 'https')):
        raise RuntimeError('Defina PUBLIC_BASE_URL com a origem HTTPS do sistema, sem caminho ou credenciais.')
    if parsed.scheme != 'https' and not (dev and parsed.hostname in local_names):
        raise RuntimeError('PUBLIC_BASE_URL exige HTTPS; HTTP é permitido somente no desenvolvimento local explícito.')
    if dev and parsed.hostname not in local_names:
        raise RuntimeError('O modo de desenvolvimento é permitido somente em um endereço local de teste.')
    return {'base_url': base, 'host': parsed.netloc.lower(), 'development': bool(dev), 'secure_cookie': not dev}


def create_app(db_path: Optional[Path] = None, catalog_path: Optional[Path] = None,
               web_path: Optional[Path] = None, public_base_url=None, development=None):
    config = configuration(public_base_url, development)
    os.umask(0o077)
    database = Path(db_path or os.getenv('MESA_DB_PATH', str(PROJECT_ROOT / 'data' / 'mesa.sqlite3')))
    store = core.Store(database, catalog_path)
    auth = AuthStore(database)
    deployment.initialize(database)
    web = Path(web_path or PROJECT_ROOT / 'dist').resolve()
    app = FastAPI(title='Brasa · Mesa IA', docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store, app.state.auth, app.state.config = store, auth, config

    @app.exception_handler(core.APIError)
    async def api_error(request, error):
        return JSONResponse({'error': error.message, 'code': error.code, **error.details}, status_code=error.status)

    def denied(message, code, status):
        return JSONResponse({'error': message, 'code': code}, status_code=status,
                            headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

    def request_principal(request):
        authorization = request.headers.get('authorization', '')
        if authorization:
            if not authorization.startswith('Bearer '):
                return None
            return auth.principal(None, authorization[7:].strip())
        return auth.principal(request.cookies.get(COOKIE_NAME), None)

    menu_images.register(app, database.parent / 'menu-images', request_principal)

    @app.middleware('http')
    async def security(request, call_next):
        path = request.url.path
        if path != '/healthz' and request.headers.get('host', '').lower() != config['host']:
            return denied('Endereço de servidor não autorizado.', 'INVALID_HOST', 400)
        try:
            length = int(request.headers.get('content-length', '0'))
        except ValueError:
            return denied('Tamanho da solicitação inválido.', 'INVALID_REQUEST', 400)
        if length > 32768 or length < 0:
            return denied('Solicitação muito grande.', 'BODY_TOO_LARGE', 413)
        if request.method not in SAFE_METHODS:
            origin = request.headers.get('origin')
            if request.headers.get('sec-fetch-site') == 'cross-site' or (origin and origin != config['base_url']):
                return denied('Origem não autorizada.', 'INVALID_ORIGIN', 403)
            # Cookie-authenticated writes always require explicit same-origin evidence.
            if request.cookies.get(COOKIE_NAME) and not request.headers.get('authorization') and origin != config['base_url']:
                return denied('Atualize a página e tente novamente.', 'ORIGIN_REQUIRED', 403)
        if path.startswith('/api/'):
            principal = request_principal(request)
            request.state.principal = principal
            if path not in PUBLIC_API:
                if not principal:
                    return denied('Entre no sistema para continuar.', 'AUTH_REQUIRED', 401)
                if principal['role'] == 'device' and not DEVICE_PATH.fullmatch(path):
                    return denied('Operação indisponível para este dispositivo.', 'FORBIDDEN', 403)
        response = await call_next(request)
        if (response.status_code < 400 and request.method not in SAFE_METHODS
                and getattr(request.state, 'principal', None)
                and (path == '/api/voice/token' or path == '/api/sessions' or path.startswith('/api/sessions/'))):
            deployment.record_activity(database)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['X-Frame-Options'] = 'DENY'
        if path.startswith('/api/') or path == '/':
            response.headers['Cache-Control'] = 'no-store'
        if not config['development']:
            response.headers['Strict-Transport-Security'] = 'max-age=31536000'
            response.headers['Content-Security-Policy'] = (
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                "font-src 'self' https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self' https://api.openai.com; "
                "media-src 'self' blob:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'")
        return response

    async def body(request):
        if request.headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'application/json':
            raise core.APIError(415, 'Envie um objeto JSON.', 'JSON_REQUIRED')
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > 32768:
                raise core.APIError(413, 'Solicitação muito grande.', 'BODY_TOO_LARGE')
        try:
            value = json.loads(data or b'{}')
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except (ValueError, UnicodeError):
            raise core.APIError(400, 'Envie um objeto JSON válido.', 'INVALID_JSON')

    def admin(request):
        principal = request.state.principal
        if not principal or principal['role'] != 'admin':
            raise core.APIError(403, 'Operação exclusiva da administração.', 'FORBIDDEN')
        return principal

    def session_access(request, sid):
        if not isinstance(sid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', sid):
            raise core.APIError(404, 'Atendimento não encontrado.', 'SESSION_NOT_FOUND')
        principal = request.state.principal
        if principal['role'] == 'device' and not auth.owns_session(principal['id'], sid):
            # Do not reveal whether another customer's session exists.
            raise core.APIError(404, 'Atendimento não encontrado.', 'SESSION_NOT_FOUND')
        return store.session(sid)

    def client_bucket(request, purpose):
        host = request.client.host if request.client else 'unknown'
        return purpose + ':' + host

    @app.get('/healthz')
    async def health():
        return {'status': 'ok'}

    @app.get('/api/client-update/manifest')
    async def client_update_manifest():
        package = snapshot_package()
        try:
            return package.manifest()
        finally:
            package.close()

    @app.get('/api/client-update/package')
    async def client_update_package():
        return package_response(snapshot_package())

    @app.get('/api/auth/session')
    async def auth_session(request: Request):
        p = request.state.principal
        if not p:
            return {'authenticated': False}
        result = {'authenticated': True, 'role': p['role']}
        if p['role'] == 'admin':
            result['username'] = p['username']
        else:
            result.update(device_id=p['id'], table=p['table'])
        return result

    @app.post('/api/auth/login')
    async def login(request: Request):
        if not auth.allow_attempt(client_bucket(request, 'login'), 10, 900):
            raise core.APIError(429, 'Muitas tentativas. Aguarde antes de tentar novamente.', 'RATE_LIMITED')
        data = await body(request)
        user, password = data.get('username', ''), data.get('password', '')
        if not isinstance(user, str) or not isinstance(password, str) or len(user) > 64 or len(password) > 1024:
            raise core.APIError(401, 'Usuário ou senha inválidos.', 'INVALID_CREDENTIALS')
        account = auth.authenticate_admin(user, password)
        if not account:
            raise core.APIError(401, 'Usuário ou senha inválidos.', 'INVALID_CREDENTIALS')
        old = request.cookies.get(COOKIE_NAME)
        if old:
            auth.logout(old)
        token = auth.create_login_session(account['id'])
        response = JSONResponse({'authenticated': True, 'role': 'admin', 'username': account['username']})
        response.set_cookie(COOKIE_NAME, token, max_age=8 * 3600, httponly=True,
                            secure=config['secure_cookie'], samesite='strict', path='/')
        return response

    @app.post('/api/auth/logout')
    async def logout(request: Request):
        auth.logout(request.cookies.get(COOKIE_NAME, ''))
        response = JSONResponse({'authenticated': False})
        response.delete_cookie(COOKIE_NAME, httponly=True, secure=config['secure_cookie'], samesite='strict', path='/')
        return response

    @app.get('/api/admin/devices')
    async def devices(request: Request):
        admin(request)
        return auth.devices()

    @app.post('/api/admin/pair-codes')
    async def pair_code(request: Request):
        admin(request)
        data = await body(request)
        return auth.create_pair_code(data.get('name', ''), data.get('table', ''))

    @app.post('/api/admin/devices/{device_id}/revoke')
    async def revoke(device_id: str, request: Request):
        admin(request)
        return auth.revoke_device(device_id)

    @app.post('/api/devices/pair')
    async def pair(request: Request):
        if not auth.allow_attempt(client_bucket(request, 'pair'), 10, 600):
            raise core.APIError(429, 'Muitas tentativas de pareamento. Aguarde.', 'RATE_LIMITED')
        data = await body(request)
        code = data.get('code', '')
        if not isinstance(code, str) or len(code) > 100:
            raise core.APIError(400, 'Código de pareamento inválido ou expirado.', 'PAIRING_INVALID')
        return auth.pair_device(code)

    @app.get('/api/bootstrap')
    async def bootstrap(request: Request):
        p = request.state.principal
        access = {'role': p['role']}
        if p['role'] == 'device':
            access.update(table=p['table'], device_id=p['id'])
        else:
            access['username'] = p['username']
        revision = os.getenv('BRASA_REVISION', '')
        return {'products': store.products(), 'settings': store.settings(),
                'revision': revision if re.fullmatch(r'[a-f0-9]{40}', revision) else '',
                'voice': {'configured': bool(os.getenv('OPENAI_API_KEY', '').strip()), 'model': os.getenv('OPENAI_REALTIME_MODEL', 'gpt-realtime')},
                'hardware': {'available': False, 'gpio_pin': None}, 'deployment': 'linux', 'access': access}

    @app.post('/api/sessions')
    async def new_session(request: Request):
        data = await body(request)
        p = request.state.principal
        table = core.table_identifier(data.get('table', p.get('table')))
        if p['role'] == 'device':
            if table != p['table']:
                raise core.APIError(403, 'A mesa deste dispositivo é fixa.', 'TABLE_FORBIDDEN')
            if not auth.allow_attempt('session:' + p['id'], 120, 3600):
                raise core.APIError(429, 'Limite de novos atendimentos atingido.', 'RATE_LIMITED')
            table = p['table']
        s = store.new_session(table)
        if p['role'] == 'device':
            auth.bind_session(p['id'], s['id'])
        return s

    @app.get('/api/sessions/{sid}')
    async def get_session(sid: str, request: Request):
        return session_access(request, sid)

    @app.post('/api/sessions/{sid}/activity')
    async def session_activity(sid: str, request: Request):
        session_access(request, sid)
        await body(request)
        return {'ok': True}

    @app.get('/api/sessions/{sid}/order-status')
    async def order_status(sid: str, request: Request, order_number: Optional[str] = None):
        session_access(request, sid)
        if order_number is not None and (len(order_number) > 10 or not re.fullmatch(r'[0-9]+', order_number)):
            raise core.APIError(400, 'Informe um número de pedido inteiro e positivo.', 'INVALID_ORDER_NUMBER')
        return store.order_status(sid, int(order_number) if order_number is not None else None)

    @app.post('/api/sessions/{sid}/action')
    async def action(sid: str, request: Request):
        session_access(request, sid)
        return store.action(sid, await body(request))

    @app.post('/api/sessions/{sid}/chat')
    async def chat(sid: str, request: Request):
        session_access(request, sid)
        data = await body(request)
        text = core.clean(data.get('text', ''), 2000)
        if not text:
            raise core.APIError(400, 'Digite uma mensagem.', 'EMPTY_MESSAGE')
        p = request.state.principal
        bucket = 'chat:' + p['role'] + ':' + p['id']
        if not auth.allow_attempt(bucket, 60, 60):
            raise core.APIError(429, 'Aguarde alguns instantes para continuar.', 'RATE_LIMITED')
        if data.get('mode') == 'openai':
            return await core.ai_chat(store, sid, text, data.get('request_id'))
        result = core.demo_chat(store, sid, text, data.get('request_id'))
        store.append_history(sid, text, result['message'])
        return result

    @app.get('/api/orders')
    async def orders(request: Request):
        admin(request)
        return store.records('orders')

    @app.patch('/api/orders/{record_id}')
    async def patch_order(record_id: str, request: Request):
        admin(request)
        return store.update_record('orders', record_id, (await body(request)).get('status'))

    @app.get('/api/calls')
    async def calls(request: Request):
        admin(request)
        return store.records('calls')

    @app.post('/api/calls')
    async def post_call(request: Request):
        admin(request)
        data = await body(request)
        return store.action(data.get('session_id', ''), {'action': 'call_waiter', 'reason': data.get('reason', ''), 'request_id': data.get('request_id')})['call']

    @app.patch('/api/calls/{record_id}')
    async def patch_call(record_id: str, request: Request):
        admin(request)
        return store.update_record('calls', record_id, (await body(request)).get('status'))

    @app.patch('/api/products/{product_id}')
    async def patch_product(product_id: str, request: Request):
        admin(request)
        return store.update_product(product_id, await body(request))

    @app.patch('/api/settings')
    async def patch_settings(request: Request):
        admin(request)
        return store.update_settings(await body(request))

    @app.post('/api/voice/token')
    async def voice_token(request: Request):
        data = await body(request)
        session = session_access(request, data.get('session_id', ''))
        key = os.getenv('OPENAI_API_KEY', '').strip()
        if not key:
            raise core.APIError(503, 'Configure a chave OpenAI somente no servidor para ativar a voz.', 'AI_NOT_CONFIGURED')
        p = request.state.principal
        if not auth.allow_attempt('voice:' + p['role'] + ':' + p['id'], 5, 60):
            raise core.APIError(429, 'Aguarde alguns instantes antes de reiniciar a voz.', 'RATE_LIMITED')
        profile = core.PERSONALITY.get('transcription', {})
        response = await core.openai_post('realtime/client_secrets', {
            'expires_after': {'anchor': 'created_at', 'seconds': 60},
            'session': {'type': 'realtime', 'model': os.getenv('OPENAI_REALTIME_MODEL', 'gpt-realtime'),
                'instructions': core.instructions(store, session), 'output_modalities': ['audio'],
                'audio': {'input': {'noise_reduction': {'type': profile.get('noise_reduction', 'near_field')},
                    'transcription': core.transcription_config(store.products(), store.settings()['assistant_name']),
                    'turn_detection': {'type': 'server_vad', 'threshold': profile.get('vad_threshold', 0.55),
                        'prefix_padding_ms': profile.get('prefix_padding_ms', 400),
                        'silence_duration_ms': profile.get('silence_duration_ms', 1000),
                        'create_response': True, 'interrupt_response': True}},
                    'output': {'voice': os.getenv('OPENAI_VOICE', 'marin')}},
                'tools': core.tool_definitions(realtime=True), 'tool_choice': 'auto', 'max_output_tokens': 800}}, key)
        value = response.get('value')
        if not isinstance(value, str) or not value:
            raise core.APIError(502, 'Não foi possível iniciar uma sessão de voz.', 'AI_UPSTREAM_ERROR')
        return {'value': value, 'expires_at': response.get('expires_at')}

    @app.get('/{path:path}')
    async def static(path: str):
        if path.startswith('api/'):
            raise core.APIError(404, 'Endpoint não encontrado.', 'NOT_FOUND')
        # Never serve dotfiles, source directories or the database as an SPA fallback.
        if any(part.startswith('.') for part in Path(path).parts):
            raise core.APIError(404, 'Arquivo não encontrado.', 'NOT_FOUND')
        target = (web / path).resolve()
        if target.is_relative_to(web) and target.is_file():
            return FileResponse(target)
        if not Path(path).suffix and (web / 'index.html').is_file():
            return FileResponse(web / 'index.html')
        raise core.APIError(404, 'Arquivo não encontrado.', 'NOT_FOUND')

    return app
