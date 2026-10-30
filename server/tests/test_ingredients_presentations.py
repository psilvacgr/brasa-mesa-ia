import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import core


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def store(tmp_path):
    return core.Store(tmp_path / 'mesa.sqlite3', ROOT / 'catalog.json')


@pytest.fixture
def sid(store):
    return store.new_session('7')['id']


def action(store, sid, name, **args):
    return store.action(sid, {'action': name, **args})


def add(store, sid, product_id='classic', **args):
    return action(store, sid, 'add_item', product_id=product_id, quantity=1, **args)['session']['cart'][-1]


def test_removals_are_canonical_separate_lines_and_keep_server_price(store, sid):
    plain = add(store, sid)
    custom = add(store, sid, removed_ingredients=['Cebola', 'Tomate', 'Cebola'], unit_price_cents=1)
    assert plain['id'] != custom['id']
    assert custom['removed_ingredients'] == ['Tomate', 'Cebola']
    assert custom['unit_price_cents'] == 2490
    merged = add(store, sid, removed_ingredients=['Tomate', 'Cebola'])
    assert merged['id'] == custom['id'] and merged['quantity'] == 2
    assert len(store.session(sid)['cart']) == 2
    reloaded = core.Store(store.path, store.catalog_path).session(sid)
    assert reloaded['cart'][1]['removed_ingredients'] == ['Tomate', 'Cebola']
    assert reloaded['total_cents'] == 7470


@pytest.mark.parametrize('product_id,removed', [
    ('classic', ['cebola']), ('classic', ['Cebola caramelizada']),
    ('classic', ['Ingrediente inventado']), ('classic', 'Cebola'),
    ('classic', [False]), ('classic', [{}]), ('cola', ['Refrigerante tipo cola']),
])
def test_invalid_removals_do_not_mutate_cart(store, sid, product_id, removed):
    before = store.session(sid)
    with pytest.raises(core.APIError) as exc:
        add(store, sid, product_id, removed_ingredients=removed)
    assert exc.value.code == 'INVALID_REMOVED_INGREDIENTS'
    assert store.session(sid) == before


def test_update_and_dedicated_removals_preserve_notes_drinks_and_confirmation(store, sid):
    burger = add(store, sid, notes='Cortar ao meio', removed_ingredients=['Cebola'])
    drink = add(store, sid, 'cola', notes='Bem gelada', options=['ice'], options_confirmed=True)
    reviewed = action(store, sid, 'review_order')['session']
    result = action(store, sid, 'set_removed_ingredients', line_id=burger['id'], removed_ingredients=['Cebola', 'Tomate'], expected_revision=reviewed['revision'])
    state = result['session']
    assert state['reviewed_revision'] is None
    assert state['revision'] == reviewed['revision'] + 1
    assert state['cart'][0]['notes'] == 'Cortar ao meio'
    assert state['cart'][0]['quantity'] == 1 and state['cart'][0]['unit_price_cents'] == 2490
    assert state['cart'][1] == drink
    with pytest.raises(core.APIError) as exc:
        action(store, sid, 'confirm_order', revision=reviewed['revision'], confirmed=True)
    assert exc.value.code == 'REVIEW_REQUIRED'
    for args in ({'quantity': 2}, {'removed_ingredients': None}):
        updated = action(store, sid, 'update_item', line_id=burger['id'], **args)['session']['cart'][0]
        assert updated['removed_ingredients'] == ['Tomate', 'Cebola']
        assert updated['notes'] == 'Cortar ao meio'
    restored = action(store, sid, 'update_item', line_id=burger['id'], removed_ingredients=[])['session']['cart'][0]
    assert restored['removed_ingredients'] == [] and restored['quantity'] == 2
    action(store, sid, 'set_removed_ingredients', line_id=burger['id'], removed_ingredients=['Cebola'])
    restored = action(store, sid, 'set_removed_ingredients', line_id=burger['id'], removed_ingredients=[])['session']['cart'][0]
    assert restored['removed_ingredients'] == []


def test_full_list_idempotence_validation_and_stale_revision(store, sid):
    burger = add(store, sid, removed_ingredients=['Tomate', 'Cebola'])
    reviewed = action(store, sid, 'review_order')['session']
    same = action(store, sid, 'set_removed_ingredients', line_id=burger['id'], removed_ingredients=['Cebola', 'Tomate'])['session']
    assert same['revision'] == reviewed['revision']
    assert same['reviewed_revision'] == reviewed['revision']
    state = action(store, sid, 'set_removed_ingredients', line_id=burger['id'], removed_ingredients=['Cebola'])['session']
    assert state['cart'][0]['removed_ingredients'] == ['Cebola']
    with pytest.raises(core.APIError) as exc:
        action(store, sid, 'set_removed_ingredients', line_id=burger['id'], removed_ingredients=[], expected_revision=reviewed['revision'])
    assert exc.value.code == 'CART_CHANGED'
    for args in ({}, {'removed_ingredients': None}, {'removed_ingredients': ['cebola']}):
        with pytest.raises(core.APIError):
            action(store, sid, 'set_removed_ingredients', line_id=burger['id'], **args)
    assert store.session(sid) == state
    drink = add(store, sid, 'cola')
    with pytest.raises(core.APIError):
        action(store, sid, 'set_removed_ingredients', line_id=drink['id'], removed_ingredients=[])


def test_review_final_order_scope_and_sent_order_immutability(store, sid):
    burger = add(store, sid, notes='Cortar ao meio', removed_ingredients=['Cebola'])
    review = action(store, sid, 'review_order')
    assert 'sem Cebola' in review['message'] and 'Cortar ao meio' in review['message']
    other_sid = store.new_session('8')['id']
    with pytest.raises(core.APIError) as exc:
        action(store, other_sid, 'set_removed_ingredients', line_id=burger['id'], removed_ingredients=[])
    assert exc.value.code == 'LINE_NOT_FOUND'
    sent = action(store, sid, 'confirm_order', revision=review['session']['revision'], confirmed=True)['order']
    assert sent['items'][0]['removed_ingredients'] == ['Cebola']
    assert store.records('orders')[0] == sent
    assert store.order_status(sid)['orders'][0] == sent
    for name in ('set_removed_ingredients', 'update_item', 'remove_item'):
        with pytest.raises(core.APIError) as exc:
            action(store, sid, name, line_id=burger['id'], removed_ingredients=[])
        assert exc.value.code == 'LINE_NOT_FOUND'
    assert store.records('orders')[0] == sent


def test_legacy_cart_and_order_default_to_empty_removals(store, sid):
    burger = add(store, sid)
    with store.connect() as conn:
        burger.pop('removed_ingredients')
        conn.execute('UPDATE sessions SET cart=? WHERE id=?', (json.dumps([burger]), sid))
    assert store.session(sid)['cart'][0]['removed_ingredients'] == []
    review = action(store, sid, 'review_order')
    order = action(store, sid, 'confirm_order', revision=review['session']['revision'], confirmed=True)['order']
    with store.connect() as conn:
        order['items'][0].pop('removed_ingredients')
        conn.execute('UPDATE orders SET data=? WHERE id=?', (json.dumps(order), order['id']))
    assert store.order_status(sid)['orders'][0]['items'][0]['removed_ingredients'] == []
    assert store.records('orders')[0]['items'][0]['removed_ingredients'] == []


def test_presentations_are_ordered_catalog_authoritative_and_read_only(store, sid):
    add(store, sid, removed_ingredients=['Cebola'])
    before = action(store, sid, 'review_order')['session']
    store.update_product('bacon', {'price_cents': 4190, 'available': False})
    photo = action(store, sid, 'present_products', product_ids=['bacon', 'classic'], mode='photo')
    steps = photo['presentation']['steps']
    assert len(steps) == 2
    assert [step['product_id'] for step in steps] == ['bacon', 'classic']
    assert all(step['view'] == 'photo' and step['ingredient_index'] is None for step in steps)
    assert 'R$ 41,90' in steps[0]['narration'] and 'esgotado' in steps[0]['narration']
    assert 'R$ 24,90' in steps[1]['narration']
    for step in steps:
        product = next(product for product in store.products() if product['id'] == step['product_id'])
        assert product['name'] in step['narration'] and product['description'] in step['narration']
        assert set(step) == {'product_id', 'view', 'ingredient_index', 'narration'}
    layers = action(store, sid, 'present_products', product_ids=['classic', 'veggie'], mode='ingredients')
    assert layers['presentation']['id'] != photo['presentation']['id']
    for product_id in ['classic', 'veggie']:
        product = next(product for product in store.products() if product['id'] == product_id)
        product_steps = [step for step in layers['presentation']['steps'] if step['product_id'] == product_id]
        assert product_steps[0]['view'] == 'photo' and product_steps[0]['ingredient_index'] is None
        assert product['name'] in product_steps[0]['narration']
        assert [step['ingredient_index'] for step in product_steps[1:]] == list(range(len(product['ingredients'])))
        assert [step['narration'] for step in product_steps[1:]] == [ingredient + '.' for ingredient in product['ingredients']]
        assert all(step['view'] == 'layers' for step in product_steps[1:])
    assert store.session(sid) == before
    assert store.records('orders') == [] and store.records('calls') == []


@pytest.mark.parametrize('ids,mode', [
    ([], 'photo'), (['classic'] * 11, 'photo'), (['classic', 'classic'], 'photo'),
    ('classic', 'photo'), ([1], 'photo'), ([{}], 'photo'), (['fake'], 'photo'),
    (['classic'], 'video'), (None, 'photo'),
])
def test_invalid_presentations_do_not_mutate(store, sid, ids, mode):
    before = store.session(sid)
    with pytest.raises(core.APIError):
        action(store, sid, 'present_products', product_ids=ids, mode=mode)
    assert store.session(sid) == before


def test_demo_removals_do_not_delete_lunch_or_other_preferences(store, sid):
    added = core.demo_chat(store, sid, 'quero um bacon sem cebola e uma cola')
    burger, drink = added['session']['cart']
    assert burger['removed_ingredients'] == ['Cebola']
    assert drink['product_id'] == 'cola'
    core.demo_chat(store, sid, 'sem complementos')
    result = core.demo_chat(store, sid, 'tira o queijo prato do bacon')
    assert len(result['session']['cart']) == 2
    assert result['session']['cart'][0]['id'] == burger['id']
    assert result['session']['cart'][0]['removed_ingredients'] == ['Queijo prato', 'Cebola']
    assert result['session']['cart'][1]['options_confirmed'] is True
    assert 'sem Queijo prato, Cebola' in action(store, sid, 'review_order')['message']


def test_demo_ambiguous_or_absent_ingredients_require_clarification(store, sid):
    add(store, sid)
    add(store, sid, 'bacon')
    before = store.session(sid)
    result = core.demo_chat(store, sid, 'tira cebola')
    assert result['session'] == before and 'qual lanche' in result['message']
    result = core.demo_chat(store, sid, 'tira abacaxi do bacon')
    assert result['session'] == before and 'Qual ingrediente' in result['message']
    result = core.demo_chat(store, sid, 'quero um bacon sem tomate')
    assert result['session'] == before and 'Qual ingrediente' in result['message']
    targeted = core.demo_chat(store, sid, 'tira cebola do bacon')['session']
    assert targeted['cart'][0]['removed_ingredients'] == []
    assert targeted['cart'][1]['removed_ingredients'] == ['Cebola']


def test_demo_same_product_different_lines_needs_target_and_no_invented_burger(store, sid):
    add(store, sid, removed_ingredients=['Cebola'])
    add(store, sid)
    before = store.session(sid)
    result = core.demo_chat(store, sid, 'tira tomate do clássico')
    assert result['session'] == before and 'qual lanche' in result['message']
    result = core.demo_chat(store, sid, 'quero um clássico sem bacon')
    assert result['session'] == before and 'Qual ingrediente' in result['message']


def test_demo_presentation_sequence_and_legacy_show_product(store, sid):
    result = core.demo_chat(store, sid, 'mostra os ingredientes do clássico e do bacon')
    assert result['product']['id'] == 'classic'
    photos = [step for step in result['presentation']['steps'] if step['view'] == 'photo']
    assert [step['product_id'] for step in photos] == ['classic', 'bacon']
    assert action(store, sid, 'show_product', product_id='classic')['product']['id'] == 'classic'
    menu = core.demo_chat(store, sid, 'mostra o cardápio')
    assert len(menu['presentation']['steps']) == len(store.products())
    assert menu['session']['cart'] == []


@pytest.mark.parametrize('text', [
    'Quero conhecer os ingredientes do Brasa Clássico',
    'Quero ver os ingredientes do Bacon',
    'Quero saber os ingredientes do Duplo Cheddar',
    'Me mostra os ingredientes do Brasa Clássico',
])
def test_demo_exploring_products_is_read_only(store, sid, text):
    before = store.session(sid)
    result = core.demo_chat(store, sid, text)
    assert result['session'] == before
    assert result['presentation']['steps'][0]['view'] == 'photo'
    assert result['presentation']['steps'][1]['view'] == 'layers'


def test_ai_chat_preserves_presentation_until_final_response(store, sid, monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'test-not-a-real-key')
    responses = iter([
        {'output': [{'type': 'function_call', 'name': 'present_products', 'call_id': 'show-1',
                     'arguments': json.dumps({'product_ids': ['classic', 'bacon'], 'mode': 'ingredients'})}]},
        {'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': 'Aqui estão os ingredientes.'}]}]},
    ])
    async def fake_openai(path, payload, key):
        return next(responses)
    monkeypatch.setattr(core, 'openai_post', fake_openai)
    result = asyncio.run(core.ai_chat(store, sid, 'mostra os ingredientes do clássico e do bacon'))
    assert result['presentation']['steps'][0]['product_id'] == 'classic'
    assert result['presentation']['steps'][-1]['product_id'] == 'bacon'
    assert result['session']['cart'] == []


def test_tool_schemas_and_personality_are_in_sync():
    definitions = {tool['name']: tool for tool in core.tool_definitions()}
    for name in ['add_item', 'update_item']:
        params = definitions[name]['parameters']
        assert params['properties']['removed_ingredients']['type'] == ['array', 'null']
        assert set(params['required']) == set(params['properties'])
    assert definitions['present_products']['parameters']['properties']['mode']['enum'] == ['photo', 'ingredients']
    assert (ROOT / 'personality.json').read_bytes() == (ROOT.parent / 'lib/mesa/personality.json').read_bytes()


def test_http_exposes_presentation_and_removed_ingredients(tmp_path, monkeypatch):
    monkeypatch.delenv('ADMIN_TOKEN', raising=False)
    app = core.create_app(tmp_path / 'http.sqlite3', ROOT / 'catalog.json', tmp_path)
    with TestClient(app) as client:
        sid = client.post('/api/sessions', json={'table': '7'}).json()['id']
        path = '/api/sessions/' + sid + '/action'
        added = client.post(path, json={'action': 'add_item', 'product_id': 'bacon', 'removed_ingredients': ['Cebola']})
        assert added.status_code == 200
        assert added.json()['session']['cart'][0]['removed_ingredients'] == ['Cebola']
        shown = client.post(path, json={'action': 'present_products', 'product_ids': ['bacon'], 'mode': 'ingredients'})
        assert shown.status_code == 200 and shown.json()['presentation']['steps'][1]['view'] == 'layers'
