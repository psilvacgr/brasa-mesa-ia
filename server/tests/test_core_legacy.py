import asyncio
import importlib.util
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('mesa_server', ROOT / 'core.py')
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)


@pytest.fixture
def app(tmp_path, monkeypatch):
    for name in ('OPENAI_API_KEY', 'GPIO_PIN', 'ADMIN_TOKEN'):
        monkeypatch.delenv(name, raising=False)
    web = tmp_path / 'web'
    web.mkdir()
    (web / 'index.html').write_text('<h1>Brasa</h1>')
    application = server.create_app(tmp_path / 'mesa.sqlite3', ROOT / 'catalog.json', web)
    application.state.store.update_settings({'restaurant_name': 'Restaurante de teste', 'assistant_name': 'Bia'})
    return application


@pytest.fixture
def client(app):
    with TestClient(app) as value:
        yield value


def session(client):
    response = client.post('/api/sessions', json={'table': '07'})
    assert response.status_code == 200
    return response.json()


def action(client, sid, action_name, **params):
    return client.post('/api/sessions/' + sid + '/action', json={'action': action_name, **params})


def add_and_review(client, sid):
    result = action(client, sid, 'add_item', product_id='classic', quantity=2, notes='Sem cebola').json()
    return action(client, sid, 'review_order').json()['session']['revision']


def test_catalog_cart_server_prices_and_persistence(client, app):
    bootstrap = client.get('/api/bootstrap').json()
    assert len(bootstrap['products']) == 10
    assert sum(p['category'] == 'burger' for p in bootstrap['products']) == 4
    assert bootstrap['voice']['configured'] is False
    assert bootstrap['deployment'] == 'raspberry'
    s = session(client)
    action(client, s['id'], 'set_name', name='Paulo')
    result = action(client, s['id'], 'add_item', product_id='classic', quantity=2, notes='Sem cebola', unit_price_cents=1).json()
    assert result['session']['total_cents'] == 4980
    assert result['session']['customer_name'] == 'Paulo'
    reloaded = server.Store(app.state.store.path, ROOT / 'catalog.json')
    assert reloaded.session(s['id'])['cart'][0]['notes'] == 'Sem cebola'


def test_confirm_needs_review_and_explicit_approval(client):
    s = session(client)
    added = action(client, s['id'], 'add_item', product_id='bacon', quantity=1).json()['session']
    assert action(client, s['id'], 'confirm_order', revision=added['revision'], confirmed=True).status_code == 409
    rev = action(client, s['id'], 'review_order').json()['session']['revision']
    assert action(client, s['id'], 'confirm_order', revision=rev, confirmed=False).status_code == 400
    assert action(client, s['id'], 'confirm_order', revision=rev, confirmed=True, source='voice', confirmation_text='não, pode esperar').status_code == 400
    assert action(client, s['id'], 'confirm_order', revision=rev, confirmed=True, source='voice', confirmation_text='ainda estou pensando').status_code == 400
    assert client.get('/api/orders').json() == []
    response = action(client, s['id'], 'confirm_order', revision=rev, confirmed=True, source='voice', confirmation_text='sim, pode enviar').json()
    assert response['order']['status'] == 'received'
    assert response['session']['cart'] == []
    assert response['session']['revision'] > rev


def test_concurrent_confirmation_is_idempotent(client):
    s = session(client)
    rev = add_and_review(client, s['id'])
    def send(_):
        response = action(client, s['id'], 'confirm_order', revision=rev, confirmed=True)
        assert response.status_code == 200
        return response.json()['order']['id']
    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = list(pool.map(send, range(2)))
    assert ids[0] == ids[1]
    assert len(client.get('/api/orders').json()) == 1


def test_cart_changes_invalidate_review(client):
    s = session(client)
    rev = add_and_review(client, s['id'])
    action(client, s['id'], 'add_item', product_id='cola', quantity=1)
    response = action(client, s['id'], 'confirm_order', revision=rev, confirmed=True)
    assert response.status_code == 409
    assert response.json()['code'] == 'REVIEW_REQUIRED'


def test_availability_and_price_rechecked_before_order(client):
    s = session(client)
    rev = add_and_review(client, s['id'])
    assert client.patch('/api/products/classic', json={'promo_price_cents': 2590}).status_code == 200
    assert action(client, s['id'], 'confirm_order', revision=rev, confirmed=True).status_code == 409
    current = action(client, s['id'], 'review_order').json()['session']
    assert current['revision'] > rev
    assert current['total_cents'] == 5180
    client.patch('/api/products/classic', json={'available': False})
    assert action(client, s['id'], 'confirm_order', revision=current['revision'], confirmed=True).status_code == 409
    assert action(client, s['id'], 'add_item', product_id='classic', quantity=1).status_code == 409
    assert client.get('/api/orders').json() == []


def test_calls_deduplicate_and_advance(client):
    s = session(client)
    one = action(client, s['id'], 'call_waiter', reason='Preciso de ajuda').json()['call']
    two = client.post('/api/calls', json={'session_id': s['id'], 'reason': 'De novo'}).json()
    assert one['id'] == two['id']
    assert client.patch('/api/calls/' + one['id'], json={'status': 'done'}).status_code == 409
    assert client.patch('/api/calls/' + one['id'], json={'status': 'attending'}).status_code == 200
    assert client.patch('/api/calls/' + one['id'], json={'status': 'done'}).status_code == 200
    three = client.post('/api/calls', json={'session_id': s['id']}).json()
    assert three['id'] != one['id']


def test_order_status_only_one_stage(client):
    s = session(client)
    rev = add_and_review(client, s['id'])
    order = action(client, s['id'], 'confirm_order', revision=rev, confirmed=True).json()['order']
    path = '/api/orders/' + order['id']
    assert client.patch(path, json={'status': 'delivered'}).status_code == 409
    for state in ['preparing', 'ready', 'delivered']:
        assert client.patch(path, json={'status': state}).json()['status'] == state


def test_validation_settings_and_invalid_origins(client):
    s = session(client)
    for qty in [True, 0, -1, 21, 1.5, '2']:
        assert action(client, s['id'], 'add_item', product_id='classic', quantity=qty).status_code == 400
    assert client.patch('/api/settings', json={'idle_timeout_seconds': 20, 'warn_after_seconds': 30}).status_code == 400
    assert client.patch('/api/settings', json={'assistant_name': 'Lia', 'idle_timeout_seconds': 60, 'warn_after_seconds': 40}).status_code == 200
    assert client.get('/api/bootstrap').json()['settings']['assistant_name'] == 'Lia'
    assert client.post('/api/sessions', json={'table': '07'}, headers={'Origin': 'https://evil.example'}).status_code == 403
    assert client.get('/api/bootstrap', headers={'Host': 'evil.example'}).status_code == 403


def test_demo_conversation_and_photo(client):
    s = session(client)
    path = '/api/sessions/' + s['id'] + '/chat'
    assert 'chama' in client.post(path, json={'text': 'oi', 'mode': 'demo'}).json()['message']
    assert client.post(path, json={'text': 'Paulo', 'mode': 'demo'}).json()['session']['customer_name'] == 'Paulo'
    photo = client.post(path, json={'text': 'mostra o bacon', 'mode': 'demo'}).json()
    assert photo['product']['id'] == 'bacon'
    assert photo['session']['cart'] == []
    added = client.post(path, json={'text': 'quero um bacon e uma cola', 'mode': 'demo'}).json()
    assert len(added['session']['cart']) == 2
    pending = client.post(path, json={'text': 'revisar pedido', 'mode': 'demo'})
    assert pending.status_code == 409 and pending.json()['code'] == 'DRINK_OPTIONS_PENDING'
    client.post(path, json={'text': 'sem complementos', 'mode': 'demo'})
    reviewed = client.post(path, json={'text': 'revisar pedido', 'mode': 'demo'}).json()
    assert reviewed['review_required'] is True
    assert client.get('/api/orders').json() == []
    ordered = client.post(path, json={'text': 'sim, pode enviar', 'mode': 'demo'}).json()
    assert ordered['order']['table'] == '07'
    assert len(client.get('/api/orders').json()) == 1


def test_missing_key_does_not_fake_voice_or_chat(client):
    s = session(client)
    response = client.post('/api/voice/token', json={'session_id': s['id']})
    assert response.status_code == 503
    assert response.json()['code'] == 'AI_NOT_CONFIGURED'
    response = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': 'oi', 'mode': 'openai'})
    assert response.status_code == 503


def test_voice_returns_only_ephemeral_secret(client, monkeypatch):
    s = session(client)
    monkeypatch.setenv('OPENAI_API_KEY', 'test-not-a-real-key')
    calls = []
    async def mock_openai(path, payload, key):
        calls.append((path, payload))
        return {'value': 'ek_example', 'expires_at': 1234, 'session': {'instructions': 'not returned'}}
    monkeypatch.setattr(server, 'openai_post', mock_openai)
    response = client.post('/api/voice/token', json={'session_id': s['id']})
    assert response.status_code == 200
    assert response.json() == {'value': 'ek_example', 'expires_at': 1234}
    assert calls[0][0] == 'realtime/client_secrets'
    config = calls[0][1]['session']
    assert config['type'] == 'realtime'
    assert config['audio']['input']['transcription']['language'] == 'pt'
    assert config['audio']['output']['voice'] == 'marin'
    assert len(config['tools']) == 13
    assert {'present_products', 'set_removed_ingredients'} <= {tool['name'] for tool in config['tools']}
    assert any(tool['name'] == 'get_order_status' for tool in config['tools'])
    assert any(tool['name'] == 'set_drink_options' for tool in config['tools'])


def test_openai_tool_result_is_executed_server_side(client, monkeypatch):
    s = session(client)
    monkeypatch.setenv('OPENAI_API_KEY', 'test-not-a-real-key')
    count = 0
    async def mock_openai(path, payload, key):
        nonlocal count
        count += 1
        if count == 1:
            return {'output': [{'type': 'function_call', 'name': 'add_item', 'call_id': 'call_demo', 'arguments': json.dumps({'product_id': 'classic', 'quantity': 1, 'notes': ''})}]}
        assert payload['input'][-1]['type'] == 'function_call_output'
        return {'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': 'Adicionei um Clássico. Quer uma bebida?'}]}]}
    monkeypatch.setattr(server, 'openai_post', mock_openai)
    result = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': 'Quero um clássico', 'mode': 'openai'}).json()
    assert count == 2
    assert result['session']['cart'][0]['product_id'] == 'classic'
    assert result['message'].startswith('Adicionei')


def test_lan_requires_token_but_serves_frontend(app, monkeypatch):
    monkeypatch.setenv('ADMIN_TOKEN', 'test-admin-access-only')
    async def run():
        transport = httpx.ASGITransport(app=app, client=('192.168.1.20', 1234))
        async with httpx.AsyncClient(transport=transport, base_url='http://192.168.1.10:8080') as remote:
            assert (await remote.get('/')).status_code == 200
            assert (await remote.get('/api/bootstrap')).status_code == 401
            assert (await remote.get('/api/bootstrap', headers={'Authorization': 'Bearer test-admin-access-only'})).status_code == 200
            login = await remote.post('/api/auth', json={'token': 'test-admin-access-only'})
            assert login.status_code == 200
            assert 'HttpOnly' in login.headers['set-cookie']
            assert (await remote.get('/api/bootstrap')).status_code == 200
    asyncio.run(run())


def test_hardware_bridge_broadcasts_one_press(client, app):
    with client.websocket_connect('/api/hardware/events', headers={'origin': 'http://localhost:8080'}) as socket:
        app.state.hardware._pressed()
        assert socket.receive_json() == {'type': 'button_pressed'}


@pytest.mark.parametrize('text', ['sim, quero mais uma cola', 'não quero bacon', 'não quero garçom', 'pode enviar?'])
def test_demo_never_confirms_changes_negations_or_questions(client, text):
    s = session(client)
    add_and_review(client, s['id'])
    response = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': text, 'mode': 'demo'})
    assert response.status_code == 200
    assert client.get('/api/orders').json() == []
    assert client.get('/api/calls').json() == []
    cart = response.json()['session']['cart']
    assert len([x for x in cart if x['product_id'] == 'classic']) == 1
    if text == 'sim, quero mais uma cola':
        assert any(x['product_id'] == 'cola' for x in cart)
    if text.startswith('não'):
        assert len(cart) == 1


def test_demo_promotion_uses_current_catalog(client):
    s = session(client)
    client.patch('/api/products/classic', json={'promo_price_cents': 2590})
    response = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': 'promoção do dia', 'mode': 'demo'}).json()
    assert '25,90' in response['message']
    assert '24,90' not in response['message']
    client.patch('/api/products/classic', json={'available': False})
    response = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': 'promoção', 'mode': 'demo'}).json()
    assert 'esgotado' in response['message']


def test_human_request_overrides_refusal_to_talk_to_ai(client):
    s = session(client)
    response = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': 'não quero falar com IA, chama um garçom', 'mode': 'demo'}).json()
    assert response['call']['status'] == 'pending'
    assert len(client.get('/api/calls').json()) == 1


def test_stale_cart_revision_does_not_overwrite_other_screen(client):
    s = session(client)
    first = action(client, s['id'], 'add_item', product_id='classic', quantity=1, expected_revision=0)
    assert first.status_code == 200
    stale = action(client, s['id'], 'add_item', product_id='cola', quantity=1, expected_revision=0)
    assert stale.status_code == 409
    assert stale.json()['code'] == 'CART_CHANGED'
    assert len(client.get('/api/sessions/' + s['id']).json()['cart']) == 1


def test_demo_respects_assistant_settings_and_available_recommendations(client):
    s = session(client)
    client.patch('/api/settings', json={'assistant_name': 'Lia', 'restaurant_name': 'Minha Hamburgueria'})
    greeting = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': 'oi', 'mode': 'demo'}).json()
    assert 'Lia' in greeting['message'] and 'Minha Hamburgueria' in greeting['message']
    client.patch('/api/products/bacon', json={'available': False})
    recommended = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': 'qual sua sugestão?', 'mode': 'demo'}).json()
    assert recommended['product']['id'] != 'bacon'
    assert recommended['product']['available'] is True


def test_drink_metadata_decorated_without_resetting_existing_catalog_prices(client, app):
    client.patch('/api/products/cola', json={'price_cents': 899, 'available': False})
    reloaded = server.Store(app.state.store.path, ROOT / 'catalog.json')
    cola = next(p for p in reloaded.products() if p['id'] == 'cola')
    assert cola['price_cents'] == 899 and cola['available'] is False
    assert [o['id'] for o in cola['drink_options']] == ['cup', 'ice', 'lemon']
    assert 'limão' in cola['drink_options_prompt']
    with reloaded.connect() as c:
        stored = json.loads(c.execute("SELECT data FROM products WHERE id='cola'").fetchone()['data'])
    assert 'drink_options' not in stored
    assert all('drink_options' not in p for p in reloaded.products() if p['id'] in ('classic', 'orange', 'passion'))


def test_pending_drink_blocks_review_until_choice_and_closes_with_button_instruction(client):
    s = session(client)
    result = action(client, s['id'], 'add_item', product_id='water', quantity=1).json()
    line = result['session']['cart'][0]
    assert line['options'] == [] and line['option_labels'] == [] and line['options_confirmed'] is False
    assert result['pending_line_id'] == line['id']
    response = action(client, s['id'], 'review_order')
    assert response.status_code == 409
    error = response.json()
    assert error['code'] == 'DRINK_OPTIONS_PENDING'
    assert error['pending_line_id'] == line['id'] and error['pending_product_id'] == 'water'
    assert any(o['id'] == 'squeezed_lemon' for o in error['drink_options'])
    chosen = action(client, s['id'], 'set_drink_options', line_id=line['id'], options=[]).json()
    assert chosen['session']['cart'][0]['options_confirmed'] is True
    reviewed = action(client, s['id'], 'review_order').json()['session']
    ordered = action(client, s['id'], 'confirm_order', revision=reviewed['revision'], confirmed=True).json()
    assert ordered['order']['items'][0]['options'] == []
    assert 'aperte o botão' in ordered['message'] and 'Bia' in ordered['message']
    retried = action(client, s['id'], 'confirm_order', revision=reviewed['revision'], confirmed=True).json()
    assert retried['order']['id'] == ordered['order']['id']
    assert 'aperte o botão' in retried['message']


@pytest.mark.parametrize('product_id,selected,expected', [
    ('cola', ['ice'], ['cup', 'ice']),
    ('guarana', ['lemon'], ['cup', 'lemon']),
    ('guarana', ['orange', 'ice'], ['cup', 'ice', 'orange']),
    ('water', ['squeezed_lemon'], ['cup', 'lemon', 'squeezed_lemon']),
    ('sparkling', ['ice', 'lemon', 'ice'], ['cup', 'ice', 'lemon']),
])
def test_drink_options_normalize_dependencies_without_adding_other_extras(client, product_id, selected, expected):
    s = session(client)
    result = action(client, s['id'], 'add_item', product_id=product_id, quantity=1, options=selected, options_confirmed=True).json()
    line = result['session']['cart'][0]
    assert line['options'] == expected
    assert line['option_labels'] == [server.DRINK_CONFIG['labels'][option] for option in expected]
    assert line['options_confirmed'] is True
    assert action(client, s['id'], 'review_order').status_code == 200


@pytest.mark.parametrize('product_id,selected', [
    ('cola', ['orange']), ('water', ['orange']), ('guarana', ['orange', 'lemon']),
    ('water', ['mint']), ('orange', ['ice']), ('cola', 'ice'), ('cola', [True]),
])
def test_invalid_drink_options_are_rejected_before_cart_mutation(client, product_id, selected):
    s = session(client)
    response = action(client, s['id'], 'add_item', product_id=product_id, quantity=1, options=selected, options_confirmed=True)
    assert response.status_code == 400
    assert response.json()['code'] == 'INVALID_DRINK_OPTIONS'
    assert client.get('/api/sessions/' + s['id']).json()['cart'] == []


def test_quantity_and_preparation_updates_preserve_notes_and_kitchen_labels(client):
    s = session(client)
    result = action(client, s['id'], 'add_item', product_id='sparkling', quantity=1, notes='Servir bem gelada', options=['ice', 'lemon'], options_confirmed=True).json()
    line = result['session']['cart'][0]
    unit_price = line['unit_price_cents']
    updated = action(client, s['id'], 'update_item', line_id=line['id'], quantity=2).json()['session']['cart'][0]
    assert updated['options'] == ['cup', 'ice', 'lemon'] and updated['notes'] == line['notes']
    assert updated['options_confirmed'] is True
    choice = action(client, s['id'], 'set_drink_options', line_id=line['id'], options=['squeezed_lemon']).json()['session']
    assert choice['cart'][0]['quantity'] == 2 and choice['cart'][0]['notes'] == 'Servir bem gelada'
    assert choice['cart'][0]['options'] == ['cup', 'lemon', 'squeezed_lemon']
    same = action(client, s['id'], 'set_drink_options', line_id=line['id'], options=['squeezed_lemon']).json()['session']
    assert same['revision'] == choice['revision']
    reviewed = action(client, s['id'], 'review_order').json()
    assert 'espremido' in reviewed['message'] and 'Servir bem gelada' in reviewed['message']
    ordered = action(client, s['id'], 'confirm_order', revision=reviewed['session']['revision'], confirmed=True).json()['order']
    assert ordered['total_cents'] == unit_price * 2
    kitchen = client.get('/api/orders').json()[0]
    assert kitchen['items'][0]['option_labels'] == choice['cart'][0]['option_labels']
    assert kitchen['items'][0]['notes'] == 'Servir bem gelada'


def test_drinks_merge_only_when_preparation_and_confirmation_match(client):
    s = session(client)
    action(client, s['id'], 'add_item', product_id='guarana', quantity=1, options=['orange'], options_confirmed=True)
    action(client, s['id'], 'add_item', product_id='guarana', quantity=1, options=['lemon'], options_confirmed=True)
    action(client, s['id'], 'add_item', product_id='guarana', quantity=1, options=['orange'], options_confirmed=True)
    action(client, s['id'], 'add_item', product_id='guarana', quantity=1, options=[], options_confirmed=True)
    action(client, s['id'], 'add_item', product_id='guarana', quantity=1)
    cart = client.get('/api/sessions/' + s['id']).json()['cart']
    assert len(cart) == 4
    assert cart[0]['quantity'] == 2 and cart[0]['options'] == ['cup', 'orange']
    assert cart[2]['options'] == cart[3]['options'] == []
    assert cart[2]['options_confirmed'] is True and cart[3]['options_confirmed'] is False


def test_legacy_drink_without_flag_is_not_asked_again_after_quantity_edit(client, app):
    s = session(client)
    result = action(client, s['id'], 'add_item', product_id='cola', quantity=1, notes='Sem gelo', options=[], options_confirmed=True).json()
    line = result['session']['cart'][0]
    for field in ('options', 'option_labels', 'options_confirmed'):
        line.pop(field)
    with app.state.store.connect() as c:
        c.execute('UPDATE sessions SET cart=? WHERE id=?', (json.dumps([line]), s['id']))
    edited = action(client, s['id'], 'update_item', line_id=line['id'], quantity=2).json()['session']['cart'][0]
    assert 'options_confirmed' not in edited
    assert edited['notes'] == 'Sem gelo'
    assert action(client, s['id'], 'review_order').status_code == 200


def test_demo_guarana_orange_is_a_garnish_not_an_extra_juice(client):
    s = session(client)
    response = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': 'quero um guaraná com laranja e gelo', 'mode': 'demo'}).json()
    assert len(response['session']['cart']) == 1
    line = response['session']['cart'][0]
    assert line['product_id'] == 'guarana' and line['options'] == ['cup', 'ice', 'orange']
    assert line['options_confirmed'] is True
    assert action(client, s['id'], 'review_order').status_code == 200


def test_demo_accepting_drink_preparation_never_confirms_entire_order(client):
    s = session(client)
    path = '/api/sessions/' + s['id'] + '/chat'
    client.post(path, json={'text': 'quero uma água com gás', 'mode': 'demo'})
    reply = client.post(path, json={'text': 'sim, com limão espremido e sem gelo', 'mode': 'demo'}).json()
    line = reply['session']['cart'][0]
    assert line['options'] == ['cup', 'lemon', 'squeezed_lemon'] and line['options_confirmed'] is True
    assert 'Sem gelo' in line['notes']
    assert client.get('/api/orders').json() == []
    client.post(path, json={'text': 'sim', 'mode': 'demo'})
    assert client.get('/api/orders').json() == []
    reviewed = client.post(path, json={'text': 'revisar pedido', 'mode': 'demo'}).json()
    assert reviewed['review_required'] is True and 'espremido' in reviewed['message']
    sent = client.post(path, json={'text': 'sim, pode enviar', 'mode': 'demo'}).json()
    assert sent['order']['items'][0]['options'] == ['cup', 'lemon', 'squeezed_lemon']


def test_demo_refusal_completes_preparation_without_extra_questionnaire(client):
    s = session(client)
    path = '/api/sessions/' + s['id'] + '/chat'
    client.post(path, json={'text': 'quero uma cola', 'mode': 'demo'})
    reply = client.post(path, json={'text': 'não precisa', 'mode': 'demo'}).json()
    assert reply['session']['cart'][0]['options'] == []
    assert reply['session']['cart'][0]['options_confirmed'] is True
    assert action(client, s['id'], 'review_order').status_code == 200


@pytest.mark.parametrize('reply', ['não', 'não precisa', 'sem espremer', 'não esprema', 'limão não espremido', 'não quero que esprema', 'não preciso espremer'])
def test_water_lemon_followup_refusal_keeps_other_accepted_choices(client, reply):
    s = session(client)
    path = '/api/sessions/' + s['id'] + '/chat'
    added = client.post(path, json={'text': 'quero uma água com gás, gelo e limão', 'mode': 'demo'}).json()
    line = added['session']['cart'][0]
    assert line['options'] == ['cup', 'ice', 'lemon'] and line['options_confirmed'] is False
    assert 'esprema' in added['message']
    responded = client.post(path, json={'text': reply, 'mode': 'demo'}).json()
    updated = responded['session']['cart'][0]
    assert updated['options'] == ['cup', 'ice', 'lemon']
    assert updated['options_confirmed'] is True
    assert client.get('/api/orders').json() == []
    assert action(client, s['id'], 'review_order').status_code == 200


def test_water_lemon_followup_yes_changes_only_preparation_not_order(client):
    s = session(client)
    path = '/api/sessions/' + s['id'] + '/chat'
    client.post(path, json={'text': 'quero uma água com limão', 'mode': 'demo'})
    result = client.post(path, json={'text': 'sim', 'mode': 'demo'}).json()
    assert result['session']['cart'][0]['options'] == ['cup', 'lemon', 'squeezed_lemon']
    assert result['session']['cart'][0]['options_confirmed'] is True
    assert client.get('/api/orders').json() == []


@pytest.mark.parametrize('reply,expected', [
    ('só gelo', ['cup', 'ice']), ('apenas limão', ['cup', 'lemon']),
    ('somente gelo', ['cup', 'ice']), ('natural', []), ('sem nada', []),
    ('pode servir como está', ['cup', 'ice', 'lemon']),
    ('seguir como está', ['cup', 'ice', 'lemon']),
])
def test_explicit_new_drink_choice_replaces_or_preserves_as_requested(client, reply, expected):
    s = session(client)
    action(client, s['id'], 'add_item', product_id='cola', quantity=1, options=['ice', 'lemon'], options_confirmed=True)
    result = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': reply, 'mode': 'demo'}).json()
    assert result['session']['cart'][0]['options'] == expected
    assert result['session']['cart'][0]['options_confirmed'] is True
    assert client.get('/api/orders').json() == []


def test_refusing_ice_after_final_water_choice_does_not_repeat_squeeze_question(client):
    s = session(client)
    action(client, s['id'], 'add_item', product_id='water', quantity=1, options=['ice', 'lemon'], options_confirmed=True)
    result = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': 'sem gelo', 'mode': 'demo'}).json()
    assert result['session']['cart'][0]['options'] == ['cup', 'lemon']
    assert result['session']['cart'][0]['options_confirmed'] is True
    assert 'esprema' not in result['message']


def test_demo_changed_preference_removes_only_contradicting_standard_notes(client):
    s = session(client)
    path = '/api/sessions/' + s['id'] + '/chat'
    result = action(client, s['id'], 'add_item', product_id='cola', quantity=1, notes='Trazer guardanapo', options=[], options_confirmed=True).json()
    no_ice = client.post(path, json={'text': 'sem gelo, com limão', 'mode': 'demo'}).json()['session']['cart'][0]
    assert no_ice['notes'] == 'Trazer guardanapo; Sem gelo'
    with_ice = client.post(path, json={'text': 'com gelo', 'mode': 'demo'}).json()['session']['cart'][0]
    assert with_ice['options'] == ['cup', 'ice', 'lemon']
    assert with_ice['notes'] == 'Trazer guardanapo'


def test_demo_changed_squeezing_preference_preserves_other_free_notes(client):
    s = session(client)
    path = '/api/sessions/' + s['id'] + '/chat'
    action(client, s['id'], 'add_item', product_id='water', quantity=1, notes='Copo do lado', options=['lemon'], options_confirmed=False)
    refused = client.post(path, json={'text': 'não esprema', 'mode': 'demo'}).json()['session']['cart'][0]
    assert refused['notes'] == 'Copo do lado; Não espremer o limão'
    accepted = client.post(path, json={'text': 'quero espremido', 'mode': 'demo'}).json()['session']['cart'][0]
    assert accepted['options'] == ['cup', 'lemon', 'squeezed_lemon']
    assert accepted['notes'] == 'Copo do lado'


def create_order(client, sid, product_id='classic'):
    action(client, sid, 'add_item', product_id=product_id, quantity=1)
    reviewed = action(client, sid, 'review_order').json()['session']
    return action(client, sid, 'confirm_order', revision=reviewed['revision'], confirmed=True).json()['order']


def test_order_status_is_current_session_only_read_only_and_newest_first(client):
    own = session(client)
    old_order = create_order(client, own['id'])
    newest = create_order(client, own['id'], 'bacon')
    other = session(client)  # Outra sessão até na mesma mesa não tem acesso.
    foreign = create_order(client, other['id'])
    action(client, own['id'], 'add_item', product_id='veggie', quantity=2)
    action(client, own['id'], 'review_order')
    before = client.get('/api/sessions/' + own['id']).json()
    result = action(client, own['id'], 'get_order_status').json()
    assert [order['id'] for order in result['order_status']['orders']] == [newest['id'], old_order['id']]
    assert 'checked_at' in result['order_status']
    assert result['session'] == before
    assert 'order' not in result
    assert client.get('/api/sessions/' + own['id']).json() == before
    assert client.get('/api/calls').json() == []
    leaked = action(client, own['id'], 'get_order_status', order_number=foreign['number'], table=other['table'], session_id=other['id']).json()
    assert leaked['order_status']['orders'] == []
    nonexistent = action(client, own['id'], 'get_order_status', order_number=2147483647).json()
    assert nonexistent['order_status']['orders'] == []
    assert leaked['message'] == nonexistent['message']
    polled = client.get('/api/sessions/' + own['id'] + '/order-status').json()
    assert [order['id'] for order in polled['orders']] == [newest['id'], old_order['id']]
    assert client.get('/api/sessions/' + own['id']).json() == before
    scoped = client.get('/api/sessions/' + own['id'] + '/order-status?order_number=' + str(old_order['number'])).json()
    assert [order['id'] for order in scoped['orders']] == [old_order['id']]
    assert client.get('/api/sessions/' + own['id'] + '/order-status?order_number=' + str(foreign['number'])).json()['orders'] == []


@pytest.mark.parametrize('status,label', [('received', 'recebido'), ('preparing', 'em preparo'), ('ready', 'pronto'), ('delivered', 'entregue')])
def test_status_reports_only_registered_fact_without_eta(client, status, label):
    s = session(client)
    order = create_order(client, s['id'])
    for state in server.ORDER_STATES[1:server.ORDER_STATES.index(status) + 1]:
        client.patch('/api/orders/' + order['id'], json={'status': state})
    response = action(client, s['id'], 'get_order_status', order_number=order['number']).json()
    assert response['order_status']['orders'][0]['status'] == status
    assert label in response['message']
    assert not any(word in response['message'] for word in ('minuto', 'previsão', 'daqui a', 'ETA'))
    assert client.get('/api/calls').json() == []


@pytest.mark.parametrize('number', [True, '1', 0, -1, 1.5, 2147483648])
def test_status_invalid_order_number_rejected_without_mutation(client, number):
    s = session(client)
    before = client.get('/api/sessions/' + s['id']).json()
    response = action(client, s['id'], 'get_order_status', order_number=number)
    assert response.status_code == 400 and response.json()['code'] == 'INVALID_ORDER_NUMBER'
    assert client.get('/api/sessions/' + s['id']).json() == before


@pytest.mark.parametrize('number', ['', 'abc', '-1', '1.5', 'true'])
def test_status_get_rejects_malformed_filter(client, number):
    s = session(client)
    assert client.get('/api/sessions/' + s['id'] + '/order-status?order_number=' + number).status_code == 400


@pytest.mark.parametrize('text', [
    'Como está meu pedido?', 'Meu pedido já está pronto?', 'Cadê meu lanche?',
    'O pedido está demorando', 'Meu pedido não chegou', 'Quanto tempo falta?',
    'Já tá pronto?', 'Ainda não ficou pronto?', 'Quero saber do meu pedido',
])
def test_portuguese_status_inquiries_do_not_add_items_or_call_waiter(client, text):
    s = session(client)
    order = create_order(client, s['id'])
    before = client.get('/api/sessions/' + s['id']).json()
    result = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': text, 'mode': 'demo'}).json()
    assert [item['id'] for item in result['order_status']['orders']] == [order['id']]
    assert result['session'] == before
    assert client.get('/api/calls').json() == []
    assert len(client.get('/api/orders').json()) == 1


def test_spoken_order_number_filters_only_owned_order(client):
    s = session(client)
    first = create_order(client, s['id'])
    second = create_order(client, s['id'])
    result = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': 'O pedido número dois já está pronto?', 'mode': 'demo'}).json()
    assert [item['id'] for item in result['order_status']['orders']] == [second['id']]
    assert first['id'] != second['id']
    foreign = session(client)
    result = client.post('/api/sessions/' + foreign['id'] + '/chat', json={'text': 'Qual o status do pedido #2?', 'mode': 'demo'}).json()
    assert result['order_status']['orders'] == []


def test_status_query_before_first_order_does_not_register_customer_name(client):
    s = session(client)
    result = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': 'meu pedido?', 'mode': 'demo'}).json()
    assert result['session']['customer_name'] == ''
    assert result['session']['cart'] == []
    assert result['order_status']['orders'] == []
    assert client.get('/api/calls').json() == []


def test_call_reinforcement_preserves_origin_customer_and_counts_intent(client, monkeypatch):
    s = session(client)
    action(client, s['id'], 'set_name', name='Paulo')
    clock = ['2026-10-30T00:00:00Z']
    monkeypatch.setattr(server, 'now', lambda: clock[0])
    initial = action(client, s['id'], 'call_waiter', reason='Trazer guardanapo', request_id='intent-a').json()['call']
    assert initial['request_count'] == 1
    assert initial['last_requested_at'] == initial['created_at'] == clock[0]
    client.patch('/api/calls/' + initial['id'], json={'status': 'attending'})
    action(client, s['id'], 'set_name', name='Outro nome')
    clock[0] = '2026-10-30T00:03:00Z'
    repeat = action(client, s['id'], 'call_waiter', reason='Já chamei e ninguém veio', request_id='intent-b').json()['call']
    assert repeat['id'] == initial['id'] and repeat['status'] == 'attending'
    assert repeat['request_count'] == 2
    assert repeat['created_at'] == initial['created_at']
    assert repeat['customer_name'] == 'Paulo'
    assert repeat['last_requested_at'] == repeat['updated_at'] == clock[0]
    assert repeat['reason'] == 'Já chamei e ninguém veio'
    clock[0] = '2026-10-30T00:04:00Z'
    retried = action(client, s['id'], 'call_waiter', reason='Retry', request_id='intent-b').json()['call']
    assert retried == repeat
    client.patch('/api/calls/' + initial['id'], json={'status': 'done'})
    retried_done = action(client, s['id'], 'call_waiter', reason='Retry tardio', request_id='intent-a').json()['call']
    assert retried_done['id'] == initial['id'] and retried_done['status'] == 'done' and retried_done['request_count'] == 2
    new = action(client, s['id'], 'call_waiter', reason='Preciso de ajuda novamente', request_id='intent-c').json()['call']
    assert new['id'] != initial['id'] and new['status'] == 'pending' and new['request_count'] == 1
    assert new['created_at'] == clock[0] and new['customer_name'] == 'Outro nome'


@pytest.mark.parametrize('text', [
    'Já chamei e ninguém veio', 'Já chamei, mas ninguém apareceu', 'Ninguém me atendeu',
    'O garçom ainda não veio', 'Não veio nenhum garçom', 'Continuo aguardando o garçom',
])
def test_reinforcement_phrases_increment_active_call_without_duplicates(client, text):
    s = session(client)
    initial = action(client, s['id'], 'call_waiter', request_id='initial').json()['call']
    result = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': text, 'mode': 'demo', 'request_id': 'reinforce'}).json()
    assert result['call']['id'] == initial['id'] and result['call']['request_count'] == 2
    assert 'Reforcei' in result['message']
    assert len(client.get('/api/calls').json()) == 1
    again = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': text, 'mode': 'demo', 'request_id': 'reinforce'}).json()
    assert again['call']['request_count'] == 2


@pytest.mark.parametrize('text', [
    'Não quero garçom', 'Não precisa chamar um garçom', 'Não pode chamar um garçom',
    'Não chame o garçom', 'Ninguém veio, mas não quero garçom',
    'Já chamei e ninguém veio, mas não precisa chamar ninguém',
])
def test_negative_waiter_requests_never_raise_false_urgency(client, text):
    s = session(client)
    initial = action(client, s['id'], 'call_waiter', request_id='initial').json()['call']
    result = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': text, 'mode': 'demo'}).json()
    assert 'call' not in result
    calls = client.get('/api/calls').json()
    assert len(calls) == 1 and calls[0]['id'] == initial['id'] and calls[0]['request_count'] == 1


def test_existing_v11_calls_migrate_without_changing_history_or_prices(client, app):
    s = session(client)
    action(client, s['id'], 'set_name', name='Paulo')
    call = action(client, s['id'], 'call_waiter', reason='Ajuda na mesa').json()['call']
    call.pop('request_count')
    call.pop('last_requested_at')
    call.update(created_at='2026-01-01T12:00:00Z', updated_at='2026-01-01T12:05:00Z', status='attending')
    client.patch('/api/products/cola', json={'price_cents': 999})
    with app.state.store.connect() as c:
        c.execute('DROP TABLE call_requests')
        c.execute('UPDATE calls SET data=? WHERE id=?', (json.dumps(call), call['id']))
    migrated = server.Store(app.state.store.path, ROOT / 'catalog.json')
    stored = migrated.records('calls')[0]
    assert stored['request_count'] == 1 and stored['last_requested_at'] == call['created_at']
    assert all(stored[key] == value for key, value in call.items())
    assert next(p for p in migrated.products() if p['id'] == 'cola')['price_cents'] == 999
    repeated = migrated.action(s['id'], {'action': 'call_waiter', 'reason': 'Reforço', 'request_id': 'after-migration'})['call']
    assert repeated['request_count'] == 2 and repeated['created_at'] == call['created_at']
    twice = server.Store(app.state.store.path, ROOT / 'catalog.json')
    assert twice.records('calls')[0]['request_count'] == 2
    assert twice.action(s['id'], {'action': 'call_waiter', 'request_id': 'after-migration'})['call']['request_count'] == 2


def test_concurrent_calls_are_atomic_across_connections_and_retries(client, app):
    s = session(client)
    stores = [app.state.store, server.Store(app.state.store.path, ROOT / 'catalog.json')]
    def repeat(index):
        return stores[index % 2].action(s['id'], {'action': 'call_waiter', 'request_id': 'same-intent'})['call']
    with ThreadPoolExecutor(max_workers=8) as pool:
        identical = list(pool.map(repeat, range(8)))
    assert len({call['id'] for call in identical}) == 1
    assert all(call['request_count'] == 1 for call in identical)
    def new_intent(index):
        return stores[index % 2].action(s['id'], {'action': 'call_waiter', 'request_id': 'new-' + str(index)})['call']
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(new_intent, range(8)))
    assert len(app.state.store.records('calls')) == 1
    assert app.state.store.records('calls')[0]['request_count'] == 9


def test_call_request_id_is_scoped_to_session_and_shared_with_post_calls(client):
    first, second = session(client), session(client)
    initial = client.post('/api/calls', json={'session_id': first['id'], 'reason': 'Ajuda', 'request_id': 'one-id'}).json()
    retry = action(client, first['id'], 'call_waiter', request_id='one-id').json()['call']
    assert retry['id'] == initial['id'] and retry['request_count'] == 1
    separate = action(client, second['id'], 'call_waiter', request_id='one-id').json()['call']
    assert separate['id'] != initial['id'] and separate['request_count'] == 1


def test_calls_sort_repeated_active_first_then_oldest_without_resetting_wait(client, monkeypatch):
    clock = ['2026-10-30T00:00:00Z']
    monkeypatch.setattr(server, 'now', lambda: clock[0])
    normal_s, urgent_old_s, urgent_new_s, done_s = [session(client) for _ in range(4)]
    normal = action(client, normal_s['id'], 'call_waiter').json()['call']
    clock[0] = '2026-10-30T00:01:00Z'
    urgent_old = action(client, urgent_old_s['id'], 'call_waiter').json()['call']
    clock[0] = '2026-10-30T00:02:00Z'
    urgent_new = action(client, urgent_new_s['id'], 'call_waiter').json()['call']
    done = action(client, done_s['id'], 'call_waiter').json()['call']
    client.patch('/api/calls/' + done['id'], json={'status': 'attending'})
    client.patch('/api/calls/' + done['id'], json={'status': 'done'})
    clock[0] = '2026-10-30T00:10:00Z'
    action(client, urgent_new_s['id'], 'call_waiter')
    action(client, urgent_old_s['id'], 'call_waiter')
    calls = client.get('/api/calls').json()
    assert [call['id'] for call in calls] == [urgent_old['id'], urgent_new['id'], normal['id'], done['id']]
    assert calls[0]['created_at'] == urgent_old['created_at']
    assert calls[0]['last_requested_at'] == clock[0]


def test_multiple_ai_call_tools_in_same_turn_count_once(client, monkeypatch):
    s = session(client)
    action(client, s['id'], 'call_waiter', request_id='initial')
    monkeypatch.setenv('OPENAI_API_KEY', 'test-not-a-real-key')
    count = 0
    async def mock_openai(path, payload, key):
        nonlocal count
        count += 1
        if count == 1:
            return {'output': [{'type': 'function_call', 'name': 'call_waiter', 'call_id': 'repeat1', 'arguments': json.dumps({'reason': 'Reforço'})}, {'type': 'function_call', 'name': 'call_waiter', 'call_id': 'repeat2', 'arguments': json.dumps({'reason': 'Reforço'})}]}
        return {'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': 'Reforcei seu chamado.'}]}]}
    monkeypatch.setattr(server, 'openai_post', mock_openai)
    result = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': 'Já chamei e ninguém veio', 'mode': 'openai', 'request_id': 'user-turn-one'}).json()
    assert result['call']['request_count'] == 2
    assert client.get('/api/calls').json()[0]['request_count'] == 2


def test_asr_uses_canonical_profile_catalog_and_environment_override(client, monkeypatch):
    s = session(client)
    monkeypatch.setenv('OPENAI_API_KEY', 'test-not-a-real-key')
    monkeypatch.setenv('OPENAI_TRANSCRIBE_MODEL', 'custom-transcription-model')
    profile = {**server.PERSONALITY, 'transcription': {'model': 'profile-model', 'language': 'pt', 'prompt': 'Transcreva fielmente em português.', 'noise_reduction': 'near_field', 'vad_threshold': 0.55, 'prefix_padding_ms': 400, 'silence_duration_ms': 1000}}
    monkeypatch.setattr(server, 'PERSONALITY', profile)
    captured = []
    async def mock_openai(path, payload, key):
        captured.append(payload)
        return {'value': 'ek_example', 'expires_at': 1234}
    monkeypatch.setattr(server, 'openai_post', mock_openai)
    assert client.post('/api/voice/token', json={'session_id': s['id']}).status_code == 200
    audio = captured[0]['session']['audio']['input']
    assert audio['transcription']['model'] == 'custom-transcription-model'
    assert audio['transcription']['language'] == 'pt'
    assert audio['transcription']['prompt'].startswith('Transcreva fielmente em português.')
    assert 'Duplo Cheddar' in audio['transcription']['prompt']
    assert len(audio['transcription']['prompt']) <= 900
    assert audio['noise_reduction']['type'] == 'near_field'
    assert audio['turn_detection']['threshold'] == 0.55
    assert audio['turn_detection']['prefix_padding_ms'] == 400
    assert audio['turn_detection']['silence_duration_ms'] == 1000


@pytest.mark.parametrize('spoken,expected', [('vinte e um',21),('trinta e cinco',35),('noventa e nove',99)])
def test_spoken_compound_order_number_is_not_truncated(spoken, expected):
    assert server.status_order_number('Como está o pedido número ' + spoken + '?') == expected


@pytest.mark.parametrize('text', ['como chamar um garçom?', 'se eu chamar um garçom, o que acontece?', 'o que acontece se eu chamar um garçom?', 'quero saber como chamar um garçom'])
def test_waiter_how_to_questions_do_not_create_or_escalate_calls(client, text):
    s = session(client)
    initial = action(client, s['id'], 'call_waiter', request_id='initial').json()['call']
    result = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': text, 'mode': 'demo'}).json()
    assert 'call' not in result
    assert client.get('/api/calls').json()[0]['request_count'] == 1


@pytest.mark.parametrize('text', ['cadê o garçom', 'reforça meu chamado', 'reforce o chamado', 'pode chamar um garçom?'])
def test_explicit_waiter_reminder_and_polite_question_are_requests(client, text):
    s = session(client)
    initial = action(client, s['id'], 'call_waiter', request_id='initial').json()['call']
    result = client.post('/api/sessions/' + s['id'] + '/chat', json={'text': text, 'mode': 'demo'}).json()
    assert result['call']['id'] == initial['id'] and result['call']['request_count'] == 2


@pytest.mark.parametrize('rid', ['', True, 123, 'tem espaço', 'acentuação', 'x' * 161, 'bad\nvalue'])
def test_call_request_ids_reject_invalid_values_without_counting(client, rid):
    s = session(client)
    response = action(client, s['id'], 'call_waiter', request_id=rid)
    assert response.status_code == 400 and response.json()['code'] == 'INVALID_REQUEST_ID'
    assert client.get('/api/calls').json() == []


def test_call_request_id_accepts_contract_limit_and_absent_gets_persisted(client, app):
    s = session(client)
    valid = action(client, s['id'], 'call_waiter', request_id='a._:-' + 'b' * 155)
    assert valid.status_code == 200
    action(client, s['id'], 'call_waiter')
    with app.state.store.connect() as c:
        mappings = c.execute('SELECT request_id FROM call_requests WHERE session_id=?', (s['id'],)).fetchall()
    assert len(mappings) == 2 and all(mapping['request_id'] for mapping in mappings)


def test_asr_large_decorated_catalog_stays_below_safe_limit_at_word_boundary(monkeypatch):
    profile = {**server.PERSONALITY, 'transcription': {'model': 'profile-model', 'language': 'pt', 'prompt': 'Transcreva fielmente em português brasileiro.'}}
    monkeypatch.setattr(server, 'PERSONALITY', profile)
    monkeypatch.setenv('OPENAI_TRANSCRIBE_MODEL', 'configured-transcription-model')
    products = [{'name': 'Burger%03d' % number, 'ingredients': ['Ingrediente%03dA' % number, 'Ingrediente%03dB' % number], 'drink_options': [{'id': 'cup', 'label': 'Copo à parte'}, {'id': 'ice', 'label': 'Gelo no copo'}]} for number in range(100)]
    config = server.transcription_config(products, 'Bia')
    prompt = config['prompt']
    vocabulary = []
    for product in products:
        vocabulary.extend([product['name'], *product['ingredients'], *[option['label'] for option in product['drink_options']]])
    vocabulary = list(dict.fromkeys(vocabulary))
    full = profile['transcription']['prompt'] + '\nAssistente: Bia. Vocabulário do cardápio para reconhecer sem inventar: ' + ', '.join(vocabulary)
    assert len(full) > 3500
    assert 700 < len(prompt) <= 900
    assert full.startswith(prompt)
    assert full[len(prompt)] in ' ,;\n\t'
    assert prompt.count('Copo à parte') == 1
    assert config['model'] == 'configured-transcription-model' and config['language'] == 'pt'
