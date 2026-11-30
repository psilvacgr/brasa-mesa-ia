import copy
import json

import pytest
from fastapi.testclient import TestClient

from server import core, manage
from server.app import create_app
from server.restaurant import MAX_PROFILE_BYTES, read_profile, validate_profile


def menu():
    return {'settings': {'restaurant_name': 'Cantina de Teste', 'assistant_name': 'Sol'},
            'products': [
                {'id': 'rav', 'name': 'Ravióli de abóbora', 'aliases': ['ravióli'], 'category': 'Massas',
                 'price_cents': 3200, 'ingredients': ['Abóbora', 'Manjericão'],
                 'image': '/menu-images/ravioli.jpg'},
                {'id': 'cola', 'name': 'Chá do dia', 'category': 'Bebidas quentes', 'price_cents': 650,
                 'drink_options': [{'id': 'hortela', 'label': 'Hortelã'}, {'id': 'lemon', 'label': 'Raspas de limão'}]},
            ]}


def test_fresh_start_all_entrypoints_without_venue_or_sample(tmp_path, capsys):
    db = tmp_path / 'new.db'
    manage.main(['--db', str(db), 'status'])
    store = create_app(db, public_base_url='http://testserver', development=True).state.store
    assert store.settings()['restaurant_name'] == store.settings()['assistant_name'] == ''
    assert store.settings()['promotion_title'] == store.settings()['promotion_description'] == ''
    assert not store.products()
    assert not store.records('orders') and not store.records('calls')
    assert not core.create_app(tmp_path / 'legacy.db').state.store.products()
    session = store.new_session('19')
    for prompt in ('promoção do dia', 'qual sua sugestão?', 'menu'):
        assert core.demo_chat(store, session['id'], prompt)['session']['cart'] == []
    assert 'hamburgueria' not in core.instructions(store, session).lower()


def test_cli_validates_before_writing_and_reimports_atomically(tmp_path):
    db, file = tmp_path / 'state' / 'data.db', tmp_path / 'own.json'
    args = ['--db', str(db), 'restaurant']
    profile = menu()
    file.write_text(json.dumps(profile))
    manage.main([*args, 'validate', '--file', str(file)])
    assert not db.parent.exists()
    manage.main([*args, 'import', '--file', str(file)])
    store = core.Store(db)
    before = store.products()
    assert [p['category'] for p in before] == ['Massas', 'Bebidas quentes']
    manage.main([*args, 'import', '--file', str(file)])
    assert store.products() == before
    profile['settings']['restaurant_name'] = 'Novo nome'
    profile['products'][0]['price_cents'] = 3500
    profile['products'][1]['price_cents'] = -1
    file.write_text(json.dumps(profile))
    with pytest.raises(SystemExit):
        manage.main([*args, 'import', '--file', str(file)])
    assert store.products() == before and store.settings()['restaurant_name'] == 'Cantina de Teste'
    file.write_text(json.dumps({'settings': {'restaurant_name': 'Novo nome'}, 'products': profile['products'][:1]}))
    manage.main([*args, 'import', '--file', str(file)])
    assert store.settings()['assistant_name'] == 'Sol'
    assert store.products()[0]['price_cents'] == 3500
    assert store.products()[1] == before[1]


def test_cantina_menu_from_bootstrap_to_kitchen_and_reimport(tmp_path):
    app = create_app(tmp_path / 'app.db', public_base_url='http://testserver', development=True)
    store, profile = app.state.store, menu()
    store.import_restaurant(validate_profile(profile))
    app.state.auth.create_admin('test', 'test-only-password123!')
    with TestClient(app, headers={'Origin': 'http://testserver'}) as client:
        assert client.post('/api/auth/login', json={'username': 'test', 'password': 'test-only-password123!'}).status_code == 200
        boot = client.get('/api/bootstrap').json()
        assert boot['settings']['restaurant_name'] == 'Cantina de Teste'
        pasta, tea = boot['products']
        assert pasta['allow_ingredient_removal'] and pasta['image'].startswith('/menu-images/')
        assert [o['id'] for o in tea['drink_options']] == ['hortela', 'lemon']
        assert not tea.get('legacy_drink_options')
        sid = client.post('/api/sessions', json={'table': '19'}).json()['id']
        path = '/api/sessions/' + sid
        def chat(message):
            response = client.post(path + '/chat', json={'mode': 'demo', 'text': message})
            assert response.status_code == 200, response.text
            return response.json()
        assert 'product' not in chat('promoção do dia')
        category = chat('Quais são as massas?')
        assert [step['product_id'] for step in category['presentation']['steps']] == ['rav']
        assert not category['session']['cart']
        assert chat('quero ravióli sem manjericão')['session']['cart'][0]['removed_ingredients'] == ['Manjericão']
        assert chat('quero Chá do dia')['session']['cart'][1]['options_confirmed'] is False
        result = chat('Raspas de limão')
        assert result['session']['cart'][1]['options'] == ['lemon']  # This custom ID never adds a cup.
        assert result['session']['cart'][1]['option_labels'] == ['Raspas de limão']
        assert chat('revisar pedido')['session']['total_cents'] == 3850
        order = chat('sim')['order']
        assert order['items'][0]['removed_ingredients'] == ['Manjericão']
        assert client.get('/api/orders').json()[0]['id'] == order['id']
        profile['products'][0]['price_cents'] += 500
        store.import_restaurant(validate_profile(profile))
        assert client.get('/api/orders').json()[0] == order
        empty = client.post('/api/sessions', json={'table': '23'}).json()
        assert not client.get('/api/sessions/' + empty['id'] + '/order-status').json()['orders']


def test_custom_cafe_options_in_first_request_without_extra_questions(tmp_path):
    store = core.Store(tmp_path / 'db')
    store.import_restaurant(validate_profile(menu()))
    sid = store.new_session('CAFE')['id']
    first = core.demo_chat(store, sid, 'quero chá do dia com hortelã')['session']['cart'][0]
    assert first['options_confirmed'] and first['options'] == ['hortela']
    assert first['option_labels'] == ['Hortelã']
    second = core.demo_chat(store, sid, 'quero chá do dia sem extras')['session']['cart'][-1]
    assert second['options_confirmed'] and second['options'] == []



@pytest.mark.parametrize('changes', [
    {'id': '../x'}, {'name': ''}, {'category': ''}, {'price_cents': True},
    {'image': 'https://example.org/foto.jpg'}, {'image': '/menu-images/../db.jpg'}, {'image': '/menu-images/x.svg'},
    {'promo_price_cents': 4000}, {'drink_options': [{'id': 'x', 'label': 'A'}, {'id': 'x', 'label': 'B'}]},
    {'ingredients': ['a', 'a']}, {'aliases': 'ravióli'}, {'allow_ingredient_removal': 'yes'},
    {'unknown_option': True},
])
def test_bad_product_rejected(changes):
    profile = menu()
    profile['products'][0].update(changes)
    with pytest.raises(ValueError):
        validate_profile(profile)


def test_duplicate_and_oversized_profiles_are_rejected(tmp_path):
    profile = menu()
    profile['products'].append(copy.deepcopy(profile['products'][0]))
    with pytest.raises(ValueError):
        validate_profile(profile)
    file = tmp_path / 'oversized.json'
    file.write_bytes(b' ' * (MAX_PROFILE_BYTES + 1))
    with pytest.raises(ValueError):
        read_profile(file)


def test_catalog_changes_invalidate_obsolete_preparation_before_kitchen(tmp_path):
    store = core.Store(tmp_path / 'db')
    profile = menu()
    store.import_restaurant(validate_profile(profile))
    sid = store.new_session('1')['id']
    result = store.action(sid, {'action': 'add_item', 'product_id': 'cola', 'options': ['hortela'], 'options_confirmed': True})
    line = result['session']['cart'][0]
    assert store.update_product('cola', {'price_cents': 700})['drink_options']
    profile['products'][1]['drink_options'] = []
    store.import_restaurant(validate_profile(profile))
    with pytest.raises(core.APIError, match='preparo') as exc:
        store.action(sid, {'action': 'review_order'})
    assert exc.value.code == 'PREPARATION_CHANGED'
    assert store.action(sid, {'action': 'remove_item', 'line_id': line['id']})['session']['cart'] == []
    assert not store.records('orders')


@pytest.mark.parametrize('table,want', [('Balcao A', 'Balcao A'), ('P1', 'P1'), ('7', '07'), (9, '09'), ('125', '125')])
def test_pairing_and_kitchen_use_operator_station(tmp_path, table, want):
    app = create_app(tmp_path / 'app.db', public_base_url='http://testserver', development=True)
    app.state.store.import_restaurant(validate_profile(menu()))
    auth = app.state.auth
    auth.create_admin('user', 'test-only-password123!')
    with TestClient(app, headers={'Origin': 'http://testserver'}) as admin:
        assert admin.post('/api/auth/login', json={'username': 'user', 'password': 'test-only-password123!'}).status_code == 200
        assert admin.post('/api/sessions', json={}).status_code == 400
        code = admin.post('/api/admin/pair-codes', json={'name': 'Terminal de teste', 'table': table}).json()['code']
        creds = admin.post('/api/devices/pair', json={'code': code}).json()
    assert creds['table'] == want
    with TestClient(app, headers={'Authorization': 'Bearer ' + creds['device_token']}) as device:
        assert device.post('/api/sessions', json={'table': 'Outro'}).status_code == 403
        sid = device.post('/api/sessions', json={}).json()['id']
        action = '/api/sessions/' + sid + '/action'
        result = device.post(action, json={'action': 'add_item', 'product_id': 'rav'}).json()
        assert result['session']['table'] == want
        rev = device.post(action, json={'action': 'review_order'}).json()['session']['revision']
        assert device.post(action, json={'action': 'confirm_order', 'revision': rev, 'confirmed': True}).json()['order']['table'] == want


@pytest.mark.parametrize('bad', [None, True, '', ' ', '0', '000', '1000', '0/1', '#A', 'Balcao externo', '0007'])
def test_invalid_station_rejected(bad):
    with pytest.raises(core.APIError) as exc:
        core.table_identifier(bad)
    assert exc.value.code == 'INVALID_TABLE'


def test_distributed_cafe_profile_uses_generic_preparation_options(tmp_path):
    from pathlib import Path
    example = Path(__file__).resolve().parents[2] / 'examples/cafeteria.json'
    profile = read_profile(example)
    store = core.Store(tmp_path / 'cafe.db')
    store.import_restaurant(profile)
    espresso = next(p for p in store.products() if p['id'] == 'espresso')
    assert espresso['drink_options'] == [{'id': 'descafeinado', 'label': 'Descafeinado'}]
    raw = menu()
    raw['products'][1]['preparation_options'] = []
    with pytest.raises(ValueError, match='um campo'):
        validate_profile(raw)


def test_guided_preparation_uses_whole_labels_including_negatives_and_conjunctions(tmp_path):
    store = core.Store(tmp_path / 'cafe.db')
    profile = menu()
    tea = profile['products'][1]
    tea.update(ingredients=['Açúcar'], drink_options=[
        {'id': 'unsweetened', 'label': 'Sem açúcar'},
        {'id': 'spices', 'label': 'Mel e canela'},
        {'id': 'milk', 'label': 'Com leite'},
    ])
    store.import_restaurant(validate_profile(profile))
    sid = store.new_session('B1')['id']
    core.demo_chat(store, sid, 'Chá do dia')
    followup = core.demo_chat(store, sid, 'Sem açúcar')['session']['cart'][0]
    assert followup['options_confirmed'] and followup['options'] == ['unsweetened']
    assert not followup['removed_ingredients']
    inline = core.demo_chat(store, sid, 'Chá do dia com leite e mel e canela e sem açúcar')['session']['cart'][1]
    assert inline['options_confirmed'] and inline['options'] == ['unsweetened', 'spices', 'milk']
    assert not inline['removed_ingredients']
    core.demo_chat(store, sid, 'revisar pedido')
    kitchen = core.demo_chat(store, sid, 'sim')['order']['items']
    assert [line['option_labels'] for line in kitchen] == [
        ['Sem açúcar'], ['Sem açúcar', 'Mel e canela', 'Com leite']]


@pytest.mark.parametrize('text,quantity', [
    ('tapioca de queijo e tomate sem tomate e café espresso', 1),
    ('quero tapioca de queijo e tomate sem tomate e dois expressos', 2),
    ('tapioca de queijo e tomate sem tomate, café espresso', 1),
])
def test_cafeteria_combined_order_scopes_removal_and_preparation(tmp_path, text, quantity):
    from pathlib import Path
    profile = read_profile(Path(__file__).resolve().parents[2] / 'examples/cafeteria.json')
    profile['products'][0]['aliases'].append('expressos')
    store = core.Store(tmp_path / 'db')
    store.import_restaurant(profile)
    sid = store.new_session('B1')['id']
    entered = core.demo_chat(store, sid, text)['session']['cart']
    assert [line['product_id'] for line in entered] == ['tapioca', 'espresso']
    assert entered[0]['removed_ingredients'] == ['Tomate']
    assert entered[1]['quantity'] == quantity and not entered[1]['removed_ingredients']
    assert not entered[1]['options_confirmed']
    core.demo_chat(store, sid, 'Descafeinado')
    core.demo_chat(store, sid, 'revisar pedido')
    order = core.demo_chat(store, sid, 'sim')['order']
    assert order['items'][1]['option_labels'] == ['Descafeinado']
    assert order['total_cents'] == 1800 + 800 * quantity


def test_ambiguous_exclusion_does_not_create_partial_order(tmp_path):
    profile = menu()
    profile['products'][1]['aliases'] = ['Abóbora']
    store = core.Store(tmp_path / 'db')
    store.import_restaurant(validate_profile(profile))
    session = store.new_session('B1')
    result = core.demo_chat(store, session['id'], 'Ravióli sem manjericão e abóbora')
    assert 'ingrediente ou pedir outro produto' in result['message']
    assert store.session(session['id']) == session


def test_invalid_last_item_leaves_the_entire_draft_unchanged(tmp_path):
    profile = menu()
    profile['products'][1]['available'] = False
    store = core.Store(tmp_path / 'db')
    store.import_restaurant(validate_profile(profile))
    session = store.new_session('B1')
    with pytest.raises(core.APIError, match='esgotado'):
        core.demo_chat(store, session['id'], 'Ravióli sem manjericão e Chá do dia')
    assert store.session(session['id']) == session


@pytest.mark.parametrize('reply,option,removed', [
    ('sem tomate e bem passado', 'well-done', 'Tomate'),
    ('bem passado e sem tomate', 'well-done', 'Tomate'),
    ('sem açúcar e sem canela', 'unsweetened', 'Canela'),
])
@pytest.mark.parametrize('inline', [True, False])
def test_guided_preparation_and_removal_reach_the_same_kitchen_line(tmp_path, reply, option, removed, inline):
    store = core.Store(tmp_path / 'db')
    profile = menu()
    dish = profile['products'][0]
    dish.update(ingredients=['Tomate', 'Canela', 'Açúcar'], preparation_options=[
        {'id': 'well-done', 'label': 'Bem passado'}, {'id': 'unsweetened', 'label': 'Sem açúcar'}])
    store.import_restaurant(validate_profile(profile))
    sid = store.new_session('B1')['id']
    if inline:
        core.demo_chat(store, sid, 'Ravióli ' + reply)
    else:
        core.demo_chat(store, sid, 'Ravióli')
        core.demo_chat(store, sid, reply)
    core.demo_chat(store, sid, 'revisar pedido')
    line, = core.demo_chat(store, sid, 'sim')['order']['items']
    assert line['removed_ingredients'] == [removed] and line['options'] == [option]


@pytest.mark.parametrize('phrase', ['pode ser com hortelã', 'quero com hortelã'])
def test_guided_positive_choice_preserves_common_phrasing(tmp_path, phrase):
    store = core.Store(tmp_path / 'db')
    store.import_restaurant(validate_profile(menu()))
    sid = store.new_session('B1')['id']
    core.demo_chat(store, sid, 'Chá do dia')
    declined = core.demo_chat(store, sid, 'não quero com hortelã')['session']['cart'][0]
    assert not declined['options_confirmed'] and not declined['options']
    line = core.demo_chat(store, sid, phrase)['session']['cart'][0]
    assert line['options_confirmed'] and line['options'] == ['hortela']
