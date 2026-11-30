"""Mesa IA local: FastAPI, SQLite, OpenAI e ponte GPIO. Python >= 3.9."""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import ipaddress
import json
import os
import re
import sqlite3
import socket
import threading
import time
import unicodedata
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple, Optional

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

ROOT = Path(__file__).resolve().parent
DRINK_CONFIG = json.loads((ROOT / 'drink_options.json').read_text(encoding='utf-8'))
PERSONALITY = json.loads((ROOT / 'personality.json').read_text(encoding='utf-8'))
load_dotenv(ROOT / '.env', override=False)
DEFAULT_SETTINGS = {
    'restaurant_name': '', 'assistant_name': '',
    'promotion_title': '',
    'promotion_description': '',
    'idle_timeout_seconds': 45, 'warn_after_seconds': 30,
}
ORDER_STATES = ['received', 'preparing', 'ready', 'delivered']
CALL_STATES = ['pending', 'attending', 'done']
ACTIONS = {
    'set_name': ('Salva o nome informado pelo cliente.', {'name': {'type': 'string'}}, ['name']),
    'show_product': ('Mostra foto e detalhes de um produto na tela.', {'product_id': {'type': 'string'}}, ['product_id']),
    'present_products': ('Apresenta produtos em sequência sem alterar o pedido. Use de 1 a 10 IDs diferentes. photo mostra foto, descrição e preço; ingredients mostra a foto e depois cada ingrediente na ordem do catálogo. O cliente de voz controla a narração de cada passo.', {'product_ids': {'type': 'array', 'items': {'type': 'string'}, 'minItems': 1, 'maxItems': 10}, 'mode': {'type': 'string', 'enum': ['photo', 'ingredients']}}, ['product_ids', 'mode']),
    'add_item': ('Adiciona um item solicitado ao rascunho, sem enviar à cozinha.', {'product_id': {'type': 'string'}, 'quantity': {'type': 'integer'}, 'notes': {'type': 'string'}}, ['product_id', 'quantity', 'notes']),
    'update_item': ('Altera quantidade e observações de uma linha do rascunho.', {'line_id': {'type': 'string'}, 'quantity': {'type': 'integer'}, 'notes': {'type': 'string'}}, ['line_id', 'quantity', 'notes']),
    'set_drink_options': ('Registra somente os complementos de preparo aceitos para uma linha existente; [] confirma sem complementos. Preserva quantidade e observações.', {'line_id': {'type': 'string'}, 'options': {'type': 'array', 'items': {'type': 'string'}}}, ['line_id', 'options']),
    'set_removed_ingredients': ('Define a lista COMPLETA de ingredientes retirados de um item que permite essa alteração. Use os nomes EXATOS do catálogo; [] restaura todos. Preserva quantidade, preço e observações. Não exclui o item.', {'line_id': {'type': 'string'}, 'removed_ingredients': {'type': 'array', 'items': {'type': 'string'}}}, ['line_id', 'removed_ingredients']),
    'remove_item': ('Remove uma linha do rascunho.', {'line_id': {'type': 'string'}}, ['line_id']),
    'clear_cart': ('Limpa somente o rascunho não enviado.', {}, []),
    'review_order': ('Prepara o resumo atualizado para pedir confirmação ao cliente.', {}, []),
    'confirm_order': ('Envia um pedido já revisado somente depois de o cliente confirmar explicitamente em uma fala posterior.', {'revision': {'type': 'integer'}, 'confirmed': {'type': 'boolean'}}, ['revision', 'confirmed']),
    'get_order_status': ('Consulta somente pedidos enviados neste atendimento, com status atual registrado e sem estimar prazo. order_number pode ser null para todos os pedidos deste atendimento.', {'order_number': {'type': ['integer', 'null']}}, ['order_number']),
    'call_waiter': ('Aciona imediatamente um garçom humano para a mesa.', {'reason': {'type': 'string'}}, ['reason']),
}

for _action_name in ('add_item', 'update_item'):
    _description, _properties, _required = ACTIONS[_action_name]
    _properties['options'] = {'type': ['array', 'null'], 'items': {'type': 'string'}}
    _properties['options_confirmed'] = {'type': ['boolean', 'null']}
    _properties['removed_ingredients'] = {'type': ['array', 'null'], 'items': {'type': 'string'}, 'description': 'Lista completa de nomes EXATOS dos ingredientes retirados do produto. [] restaura; null preserva no update_item.'}
    _required.extend(['options', 'options_confirmed', 'removed_ingredients'])


class APIError(Exception):
    def __init__(self, status: int, message: str, code: str = 'INVALID_REQUEST', **details):
        self.status, self.message, self.code, self.details = status, message, code, details


def now() -> str:
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


def uid() -> str:
    return uuid.uuid4().hex


def clean(value: Any, limit: int = 250) -> str:
    if not isinstance(value, str):
        raise APIError(400, 'Informe um texto válido.')
    return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', value).strip()[:limit]


def normalized(text: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFKD', text.lower()) if not unicodedata.combining(c))


def affirmative(text: str) -> bool:
    # Uma afirmação com nova escolha/alteração ("sim, quero uma cola") NÃO confirma.
    if '?' in text:
        return False
    text = normalized(text)
    text = re.sub(r'[^a-z0-9 ]', ' ', text)
    text = re.sub(r'\b(por favor|obrigado|obrigada)\b', ' ', text)
    text = re.sub(r'\b(para a cozinha|para cozinha|o pedido|pedido)\b', ' ', text)
    text = ' '.join(text.split())
    allowed = {'sim', 'confirmo', 'confirmo sim', 'confirmado', 'sim confirmado',
               'pode enviar', 'sim pode enviar', 'pode mandar', 'sim pode mandar',
               'pode confirmar', 'sim pode confirmar', 'pode fechar', 'sim pode fechar',
               'envia', 'manda', 'sim envia', 'sim manda'}
    return text in allowed


def table_identifier(value):
    if type(value) not in (str, int) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 _-]{0,11}', str(value)):
        raise APIError(400, 'Informe o número da mesa ou um identificador do ponto de atendimento (até 12 caracteres).', 'INVALID_TABLE')
    value = str(value).strip()
    if value.isdigit():
        if len(value) > 3 or int(value) == 0:
            raise APIError(400, 'O número da mesa deve estar entre 1 e 999.', 'INVALID_TABLE')
        return str(int(value)).zfill(2)
    return value


def quantity(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 20:
        raise APIError(400, 'A quantidade deve ser um inteiro entre 1 e 20.')
    return value


def money(cents: int) -> str:
    return 'R$ ' + ('%.2f' % (cents / 100)).replace('.', ',')


def drink_prompt(product_id):
    if product_id == 'cola':
        return 'Quer um copo à parte, com gelo ou limão? Pode pedir sem complementos também.'
    if product_id == 'guarana':
        return 'Quer um copo com gelo e uma fatia de laranja ou limão? Ou prefere sem complementos?'
    if product_id in ('water', 'sparkling'):
        return 'Quer um copo com gelo ou limão? Se gostar, também posso pedir um pouquinho de limão espremido.'
    return ''


def line_drink_prompt(line, product):
    values = line.get('options', [])
    if product.get('legacy_drink_options') and line['product_id'] in ('water', 'sparkling') and 'lemon' in values and 'squeezed_lemon' not in values:
        return 'Quer que esprema só um pouquinho do limão no copo também?'
    return product.get('drink_options_prompt', '')


def decorate_product(product):
    product = dict(product)
    # Older SQLite catalogs derived preparation rules from the bundled drink IDs.
    # Imported profiles always store an explicit options list, including an empty one.
    legacy = 'drink_options' not in product and product['category'] == 'drink'
    allowed = DRINK_CONFIG['products'].get(product['id'], []) if legacy else []
    if allowed:
        product['legacy_drink_options'] = True
        product['drink_options'] = [{'id': key, 'label': DRINK_CONFIG['labels'][key]} for key in allowed]
        product['drink_options_prompt'] = drink_prompt(product['id'])
    elif product.get('drink_options'):
        product['drink_options_prompt'] = 'Como prefere o preparo de %s? Opções: %s, ou sem complementos.' % (
            product['name'], ', '.join(option['label'] for option in product['drink_options']))
    product.setdefault('allow_ingredient_removal', bool(product.get('ingredients')) and product['category'] != 'drink')
    return product


def normalize_drink_options(product, values):
    if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
        raise APIError(400, 'Os complementos devem ser uma lista de opções válidas.', 'INVALID_DRINK_OPTIONS')
    allowed = [option['id'] for option in product.get('drink_options', [])]
    if any(value not in allowed for value in values):
        raise APIError(400, 'Esse complemento não está disponível para esse item.', 'INVALID_DRINK_OPTIONS')
    selected = set(values)
    if not product.get('legacy_drink_options'):
        return [key for key in allowed if key in selected]
    if 'lemon' in selected and 'orange' in selected:
        raise APIError(400, 'Escolha limão ou laranja para o guaraná, uma fruta por vez.', 'INVALID_DRINK_OPTIONS')
    if 'squeezed_lemon' in selected:
        selected.add('lemon')
    if selected.intersection(('ice', 'lemon', 'orange', 'squeezed_lemon')):
        selected.add('cup')
    return [key for key in allowed if key in selected]


def option_labels(product, values):
    return [option['label'] for option in product.get('drink_options', []) if option['id'] in values]


def prepare_options(product, args, existing=None):
    eligible = bool(product.get('drink_options'))
    if args.get('options') is not None:
        values = normalize_drink_options(product, args['options'])
    elif existing is not None:
        values = list(existing.get('options', []))
    else:
        values = []
    confirmed = args.get('options_confirmed')
    if confirmed is not None and not isinstance(confirmed, bool):
        raise APIError(400, 'Confirmação de complementos inválida.', 'INVALID_DRINK_OPTIONS')
    if not eligible:
        confirmed = True
    elif confirmed is None:
        # Atualização de quantidade não cria questionário para dados legados.
        confirmed = existing.get('options_confirmed') if existing is not None else False
    result = {'options': values, 'option_labels': option_labels(product, values)}
    if confirmed is not None:
        result['options_confirmed'] = confirmed
    return result


def pending_drink(session):
    return next((line for line in session['cart'] if line.get('options_confirmed') is False), None)


def pending_details(line, product):
    product_id = line['product_id']
    return {'pending_line_id': line['id'], 'pending_product_id': product_id,
            'drink_options': product.get('drink_options', []),
            'drink_options_prompt': line_drink_prompt(line, product)}


def ensure_drinks_confirmed(session, store, connection):
    line = pending_drink(session)
    if line:
        product = store.product(connection, line['product_id'])
        raise APIError(409, 'Só falta combinar o preparo de %s. %s' % (line['name'], line_drink_prompt(line, product)),
                       'DRINK_OPTIONS_PENDING', **pending_details(line, product))


def line_description(line):
    details = list(line.get('option_labels', []))
    if line.get('removed_ingredients'):
        details.append('sem ' + ', '.join(line['removed_ingredients']))
    if line.get('notes'):
        details.append(line['notes'])
    return '%s× %s%s' % (line['quantity'], line['name'], ' (%s)' % '; '.join(details) if details else '')


def normalize_removed_ingredients(product, values):
    if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
        raise APIError(400, 'As retiradas devem ser uma lista de ingredientes do catálogo.', 'INVALID_REMOVED_INGREDIENTS')
    ingredients = product.get('ingredients', [])
    if (values and not product['allow_ingredient_removal']) or any(value not in ingredients for value in values):
        raise APIError(400, 'Só é possível retirar ingredientes disponíveis para retirada nesse produto, usando os nomes do catálogo.', 'INVALID_REMOVED_INGREDIENTS')
    selected = set(values)
    return [ingredient for ingredient in ingredients if ingredient in selected]


def normalize_order(order):
    # Compatibilidade de leitura: pedidos históricos não precisam de migração destrutiva.
    for line in order.get('items', []):
        line.setdefault('removed_ingredients', [])
    return order


class Store:
    def __init__(self, path: Path, catalog_path: Optional[Path] = None):
        self.path, self.catalog_path = path, catalog_path
        self.lock = threading.RLock()
        path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def connect(self):
        conn = sqlite3.connect(str(self.path), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys = ON')
        return conn

    def initialize(self):
        with self.lock, self.connect() as c:
            c.execute('PRAGMA journal_mode = WAL')
            c.executescript('''
                CREATE TABLE IF NOT EXISTS products (id TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, table_no TEXT NOT NULL,
                    customer_name TEXT NOT NULL DEFAULT '', cart TEXT NOT NULL DEFAULT '[]',
                    revision INTEGER NOT NULL DEFAULT 0, reviewed_revision INTEGER,
                    history TEXT NOT NULL DEFAULT '[]', updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS orders (number INTEGER PRIMARY KEY AUTOINCREMENT,
                    id TEXT NOT NULL UNIQUE, session_id TEXT NOT NULL REFERENCES sessions(id),
                    cart_revision INTEGER NOT NULL, data TEXT NOT NULL,
                    UNIQUE(session_id,cart_revision));
                CREATE TABLE IF NOT EXISTS calls (id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL REFERENCES sessions(id), data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS call_requests (
                    session_id TEXT NOT NULL REFERENCES sessions(id), request_id TEXT NOT NULL,
                    call_id TEXT NOT NULL REFERENCES calls(id), created_at TEXT NOT NULL,
                    PRIMARY KEY(session_id,request_id));
            ''')
            # v1.2: calls usam JSON flexível. Backfill idempotente sem recriar tabelas/dados.
            for row in c.execute('SELECT id,data FROM calls').fetchall():
                original = json.loads(row['data'])
                migrated = normalize_call(original)
                if migrated != original:
                    c.execute('UPDATE calls SET data=? WHERE id=?', (json.dumps(migrated, ensure_ascii=False), row['id']))
            c.execute('INSERT OR IGNORE INTO settings(id,data) VALUES(1,?)', (json.dumps(DEFAULT_SETTINGS, ensure_ascii=False),))
            if self.catalog_path and not c.execute('SELECT id FROM products LIMIT 1').fetchone():
                catalog = json.loads(self.catalog_path.read_text(encoding='utf-8'))
                if isinstance(catalog, dict):
                    catalog = catalog.get('products', [])
                for product in catalog:
                    c.execute('INSERT INTO products(id,data) VALUES(?,?)', (product['id'], json.dumps(product, ensure_ascii=False)))

    def import_restaurant(self, profile):
        # The CLI validates the entire profile before creating/opening the database.
        with self.lock, self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            settings = json.loads(c.execute('SELECT data FROM settings WHERE id=1').fetchone()['data'])
            settings.update(profile['settings'])
            c.execute('UPDATE settings SET data=? WHERE id=1', (json.dumps(settings, ensure_ascii=False),))
            for product in profile['products']:
                c.execute('INSERT INTO products(id,data) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data',
                          (product['id'], json.dumps(product, ensure_ascii=False)))

    def products(self, c=None):
        if c is not None:
            return [decorate_product(json.loads(r['data'])) for r in c.execute('SELECT data FROM products ORDER BY rowid')]
        with self.connect() as conn:
            return self.products(conn)

    def settings(self):
        with self.connect() as c:
            return json.loads(c.execute('SELECT data FROM settings WHERE id=1').fetchone()['data'])

    def product(self, c, product_id):
        row = c.execute('SELECT data FROM products WHERE id=?', (product_id,)).fetchone()
        if not row:
            raise APIError(404, 'Produto não encontrado.', 'PRODUCT_NOT_FOUND')
        return decorate_product(json.loads(row['data']))

    def _session(self, c, session_id):
        r = c.execute('SELECT * FROM sessions WHERE id=?', (session_id,)).fetchone()
        if not r:
            raise APIError(404, 'Atendimento não encontrado. Inicie um novo atendimento.', 'SESSION_NOT_FOUND')
        cart = json.loads(r['cart'])
        for line in cart:
            line.setdefault('removed_ingredients', [])
            if 'options' in line and 'option_labels' not in line:
                line['option_labels'] = option_labels(self.product(c, line['product_id']), line['options'])
        return {'id': r['id'], 'table': r['table_no'], 'customer_name': r['customer_name'], 'cart': cart,
                'total_cents': sum(x['line_total_cents'] for x in cart), 'revision': r['revision'],
                'reviewed_revision': r['reviewed_revision'], 'updated_at': r['updated_at']}

    def session(self, session_id):
        with self.connect() as c:
            return self._session(c, session_id)

    def new_session(self, table):
        table = table_identifier(table)
        session_id = uid()
        with self.lock, self.connect() as c:
            c.execute('INSERT INTO sessions(id,table_no,updated_at) VALUES(?,?,?)', (session_id, table, now()))
            return self._session(c, session_id)

    def _save(self, c, s):
        s['updated_at'] = now()
        c.execute('UPDATE sessions SET customer_name=?,cart=?,revision=?,reviewed_revision=?,updated_at=? WHERE id=?',
                  (s['customer_name'], json.dumps(s['cart'], ensure_ascii=False), s['revision'], s['reviewed_revision'], s['updated_at'], s['id']))
        s['total_cents'] = sum(x['line_total_cents'] for x in s['cart'])

    def _touch_cart(self, s):
        s['revision'] += 1
        s['reviewed_revision'] = None

    def _refresh(self, c, s):
        changed = False
        for line in s['cart']:
            p = self.product(c, line['product_id'])
            if not p['available']:
                raise APIError(409, '%s está esgotado. Remova ou troque esse item.' % p['name'], 'PRODUCT_UNAVAILABLE')
            try:
                normalize_removed_ingredients(p, line.get('removed_ingredients', []))
                normalize_drink_options(p, line.get('options', []))
            except APIError:
                raise APIError(409, 'O preparo de %s mudou. Ajuste ou remova o item antes de enviar.' % p['name'],
                               'PREPARATION_CHANGED')
            labels = option_labels(p, line.get('options', []))
            if line.get('option_labels', []) != labels:
                line['option_labels'] = labels
                changed = True
            price = p.get('promo_price_cents') if p.get('promo_price_cents') is not None else p['price_cents']
            if line['unit_price_cents'] != price or line['name'] != p['name']:
                changed = True
                line.update(name=p['name'], unit_price_cents=price, line_total_cents=price * line['quantity'])
        if changed:
            self._touch_cart(s)
        return changed

    def add_items(self, session_id, items, expected_revision):
        with self.lock, self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            s = self._session(c, session_id)
            self._check_revision(s, expected_revision)
            result = {'session': s, 'message': ''}
            for args in items:
                result = self._add_item(c, s, args)
            self._save(c, s)
            return result

    @staticmethod
    def _check_revision(session, expected):
        if type(expected) is not int or expected != session['revision']:
            raise APIError(409, 'Seu pedido foi atualizado em outra tela. Confira o resumo e tente novamente.', 'CART_CHANGED')

    def _add_item(self, c, s, args):
        result = {'session': s, 'message': ''}
        p = self.product(c, args.get('product_id', ''))
        if not p['available']:
            raise APIError(409, '%s está esgotado no momento.' % p['name'], 'PRODUCT_UNAVAILABLE')
        qty, notes = quantity(args.get('quantity', 1)), clean(args.get('notes', ''), 250)
        price = p.get('promo_price_cents') if p.get('promo_price_cents') is not None else p['price_cents']
        preparation = prepare_options(p, args)
        removed = normalize_removed_ingredients(p, args['removed_ingredients'] if args.get('removed_ingredients') is not None else [])
        same = next((x for x in s['cart'] if x['product_id'] == p['id'] and x['notes'] == notes and x['unit_price_cents'] == price and x.get('options', []) == preparation['options'] and x.get('options_confirmed') is preparation['options_confirmed'] and x.get('removed_ingredients', []) == removed), None)
        if same:
            same['quantity'] = quantity(same['quantity'] + qty)
            same['line_total_cents'] = same['quantity'] * price
        else:
            if len(s['cart']) >= 30:
                raise APIError(400, 'Seu pedido já tem muitos itens. Posso chamar um garçom para ajudar.')
            s['cart'].append({'id': uid(), 'product_id': p['id'], 'name': p['name'], 'quantity': qty,
                              'notes': notes, 'unit_price_cents': price, 'line_total_cents': qty * price, 'removed_ingredients': removed, **preparation})
        self._touch_cart(s)
        if preparation['options_confirmed'] is False:
            line = same or s['cart'][-1]
            result.update(product=p, message='%s está no rascunho. %s' % (p['name'], line_drink_prompt(line, p)), **pending_details(line, p))
        else:
            result.update(product=p, message='%s adicionado ao seu pedido. Quer mais alguma coisa ou já podemos revisar?' % p['name'])
        return result

    def action(self, session_id, args):
        action = args.get('action')
        if action not in ACTIONS:
            raise APIError(400, 'Ação desconhecida.')
        if action == 'get_order_status':
            state = self.session(session_id)
            status = self.order_status(session_id, args.get('order_number'))
            return {'session': state, 'order_status': status, 'message': status_message(status)}
        with self.lock, self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            s = self._session(c, session_id)
            if action in ('add_item', 'update_item', 'set_drink_options', 'set_removed_ingredients', 'remove_item', 'clear_cart', 'review_order') and 'expected_revision' in args:
                self._check_revision(s, args['expected_revision'])
            result = {'session': s, 'message': ''}
            if action == 'set_name':
                s['customer_name'] = clean(args.get('name', ''), 80)
                result['message'] = ('Prazer, %s! O que você está com vontade de comer?' % s['customer_name']) if s['customer_name'] else 'Tudo bem! O que gostaria de pedir?'
            elif action == 'show_product':
                p = self.product(c, args.get('product_id', ''))
                result.update(product=p, message='%s: %s. %s%s' % (p['name'], p['description'], money(p.get('promo_price_cents') if p.get('promo_price_cents') is not None else p['price_cents']), '' if p['available'] else ' — esgotado no momento.'))
            elif action == 'present_products':
                ids, mode = args.get('product_ids'), args.get('mode')
                if not isinstance(ids, list) or not 1 <= len(ids) <= 10 or any(not isinstance(value, str) for value in ids) or len(set(ids)) != len(ids):
                    raise APIError(400, 'Escolha de 1 a 10 produtos diferentes do catálogo.', 'INVALID_PRESENTATION')
                if mode not in ('photo', 'ingredients'):
                    raise APIError(400, 'Escolha apresentação por foto ou ingredientes.', 'INVALID_PRESENTATION')
                products = [self.product(c, product_id) for product_id in ids]
                steps = []
                for product in products:
                    unavailable = ' Está esgotado no momento.' if not product['available'] else ''
                    if mode == 'photo':
                        price = product.get('promo_price_cents') if product.get('promo_price_cents') is not None else product['price_cents']
                        narration = '%s. %s. %s.%s' % (product['name'], product['description'].rstrip('.'), money(price), unavailable)
                    else:
                        narration = '%s.%s' % (product['name'], unavailable)
                    steps.append({'product_id': product['id'], 'view': 'photo', 'ingredient_index': None, 'narration': narration})
                    if mode == 'ingredients':
                        steps.extend({'product_id': product['id'], 'view': 'layers', 'ingredient_index': index, 'narration': ingredient + '.'}
                                     for index, ingredient in enumerate(product.get('ingredients', [])))
                result.update(presentation={'id': uid(), 'steps': steps}, message=' '.join(step['narration'] for step in steps))
                return result
            elif action == 'add_item':
                result = self._add_item(c, s, args)
            elif action in ('update_item', 'set_drink_options', 'set_removed_ingredients', 'remove_item'):
                line = next((x for x in s['cart'] if x['id'] == args.get('line_id')), None)
                if not line:
                    raise APIError(404, 'Item do pedido não encontrado.', 'LINE_NOT_FOUND')
                if action == 'remove_item':
                    s['cart'].remove(line)
                    result['message'] = 'Removi %s do rascunho.' % line['name']
                elif action == 'set_removed_ingredients':
                    product = self.product(c, line['product_id'])
                    if not product['allow_ingredient_removal']:
                        raise APIError(400, 'Esse produto não permite retirada de ingredientes.', 'INVALID_REMOVED_INGREDIENTS')
                    removed = normalize_removed_ingredients(product, args.get('removed_ingredients'))
                    changed = removed != line.get('removed_ingredients', [])
                    line['removed_ingredients'] = removed
                    result['message'] = ('%s ficou sem %s.' % (line['name'], ', '.join(removed))) if removed else '%s está com todos os ingredientes do catálogo.' % line['name']
                    if changed:
                        self._touch_cart(s)
                    self._save(c, s)
                    return result
                elif action == 'set_drink_options':
                    product = self.product(c, line['product_id'])
                    if not product.get('drink_options'):
                        raise APIError(400, 'Esse produto não tem complementos de preparo.', 'INVALID_DRINK_OPTIONS')
                    values = normalize_drink_options(product, args.get('options'))
                    changed = values != line.get('options', []) or line.get('options_confirmed') is not True
                    line.update(options=values, option_labels=option_labels(product, values), options_confirmed=True)
                    result['message'] = ('Combinado: %s. Quer mais alguma coisa ou já podemos revisar?' % ', '.join(line['option_labels'])) if values else 'Combinado, sem complementos. Quer mais alguma coisa ou já podemos revisar?'
                    if changed:
                        self._touch_cart(s)
                    self._save(c, s)
                    return result
                else:
                    if args.get('removed_ingredients') is not None:
                        line['removed_ingredients'] = normalize_removed_ingredients(self.product(c, line['product_id']), args['removed_ingredients'])
                    line.update(prepare_options(self.product(c, line['product_id']), args, existing=line))
                    line['quantity'] = quantity(args.get('quantity', line['quantity']))
                    line['notes'] = clean(args.get('notes', line['notes']), 250)
                    line['line_total_cents'] = line['unit_price_cents'] * line['quantity']
                    result['message'] = 'Atualizei %s. Vamos conferir antes de enviar.' % line['name']
                self._touch_cart(s)
            elif action == 'clear_cart':
                s['cart'] = []
                self._touch_cart(s)
                result['message'] = 'Limpei o rascunho. O que vamos escolher agora?'
            elif action == 'review_order':
                if not s['cart']:
                    raise APIError(400, 'Seu pedido ainda está vazio.', 'EMPTY_CART')
                ensure_drinks_confirmed(s, self, c)
                self._refresh(c, s)
                s['reviewed_revision'] = s['revision']
                total = sum(x['line_total_cents'] for x in s['cart'])
                summary = ', '.join(line_description(x) for x in s['cart'])
                result.update(review_required=True, message='Vamos conferir: %s. Total %s. Quer mais alguma coisa ou já posso enviar para a cozinha?' % (summary, money(total)))
            elif action == 'confirm_order':
                rev = args.get('revision')
                if isinstance(rev, bool) or not isinstance(rev, int):
                    raise APIError(400, 'Revise o pedido antes de confirmar.', 'REVIEW_REQUIRED')
                if args.get('confirmed') is not True:
                    raise APIError(400, 'O cliente precisa confirmar o envio.', 'CONFIRMATION_REQUIRED')
                if args.get('source') == 'voice' and not affirmative(str(args.get('confirmation_text', ''))):
                    raise APIError(400, 'Aguarde uma confirmação afirmativa do cliente.', 'CONFIRMATION_REQUIRED')
                previous = c.execute('SELECT data FROM orders WHERE session_id=? AND cart_revision=?', (session_id, rev)).fetchone()
                if previous:
                    order = normalize_order(json.loads(previous['data']))
                    result.update(order=order, message='O pedido #%03d já foi recebido pela cozinha. Quando precisar, aperte o botão para chamar %s novamente!' % (order['number'], (self.settings()['assistant_name'] or 'o atendimento')))
                    return result
                if rev != s['revision'] or s['reviewed_revision'] != rev:
                    raise APIError(409, 'Seu pedido mudou. Revise o resumo novamente antes de enviar.', 'REVIEW_REQUIRED')
                if not s['cart']:
                    raise APIError(400, 'Seu pedido ainda está vazio.', 'EMPTY_CART')
                ensure_drinks_confirmed(s, self, c)
                old_cart = json.dumps(s['cart'], sort_keys=True)
                self._refresh(c, s)
                if json.dumps(s['cart'], sort_keys=True) != old_cart:
                    raise APIError(409, 'Um preço foi atualizado. Revise o resumo novamente.', 'PRICE_CHANGED')
                stamp = now()
                order = {'id': uid(), 'number': 0, 'session_id': session_id, 'table': s['table'], 'customer_name': s['customer_name'],
                         'items': json.loads(json.dumps(s['cart'])), 'total_cents': sum(x['line_total_cents'] for x in s['cart']),
                         'status': 'received', 'created_at': stamp, 'updated_at': stamp}
                row = c.execute('INSERT INTO orders(id,session_id,cart_revision,data) VALUES(?,?,?,?)', (order['id'], session_id, rev, '{}'))
                order['number'] = row.lastrowid
                c.execute('UPDATE orders SET data=? WHERE id=?', (json.dumps(order, ensure_ascii=False), order['id']))
                s['cart'] = []
                self._touch_cart(s)
                result.update(order=order, message='Pedido #%03d enviado para a cozinha, mesa %s! Obrigada%s. Quando precisar, aperte o botão para chamar %s novamente!' % (order['number'], s['table'], ', ' + s['customer_name'] if s['customer_name'] else '', (self.settings()['assistant_name'] or 'o atendimento')))
            elif action == 'call_waiter':
                result['call'] = self._call(c, s, clean(args.get('reason', 'Cliente solicitou atendimento humano.'), 250), args.get('request_id'))
                result['message'] = ('Esta solicitação de atendimento da mesa %s já foi concluída.' % s['table']) if result['call']['status'] == 'done' else (('Reforcei seu chamado para a mesa %s. A equipe vê que você solicitou novamente.' % s['table']) if result['call']['request_count'] >= 2 else 'Acionei um garçom para a mesa %s. O chamado já está no painel de atendimento.' % s['table'])
            self._save(c, s)
            return result

    def _call(self, c, s, reason, request_id=None):
        request_id = call_request_id(request_id)
        if request_id is not None:
            original = c.execute('SELECT calls.data FROM call_requests JOIN calls ON calls.id=call_requests.call_id WHERE call_requests.session_id=? AND call_requests.request_id=?', (s['id'], request_id)).fetchone()
            if original:
                return normalize_call(json.loads(original['data']))
        # Executado dentro de BEGIN IMMEDIATE: contagem/reuso são atômicos entre conexões.
        existing = c.execute('SELECT data FROM calls WHERE session_id=? ORDER BY rowid DESC', (s['id'],)).fetchall()
        stamp = now()
        for row in existing:
            call = normalize_call(json.loads(row['data']))
            if call['status'] in ('pending', 'attending'):
                call.update(request_count=call['request_count'] + 1, last_requested_at=stamp, updated_at=stamp,
                            reason=reason or call['reason'])
                c.execute('UPDATE calls SET data=? WHERE id=?', (json.dumps(call, ensure_ascii=False), call['id']))
                if request_id is not None:
                    c.execute('INSERT INTO call_requests(session_id,request_id,call_id,created_at) VALUES(?,?,?,?)', (s['id'], request_id, call['id'], stamp))
                return call
        call = {'id': uid(), 'session_id': s['id'], 'table': s['table'], 'customer_name': s['customer_name'],
                'reason': reason or 'Cliente solicitou atendimento humano.', 'status': 'pending', 'created_at': stamp, 'updated_at': stamp,
                'request_count': 1, 'last_requested_at': stamp}
        c.execute('INSERT INTO calls(id,session_id,data) VALUES(?,?,?)', (call['id'], s['id'], json.dumps(call, ensure_ascii=False)))
        if request_id is not None:
            c.execute('INSERT INTO call_requests(session_id,request_id,call_id,created_at) VALUES(?,?,?,?)', (s['id'], request_id, call['id'], stamp))
        return call

    def order_status(self, session_id, order_number=None):
        if order_number is not None and (isinstance(order_number, bool) or not isinstance(order_number, int) or not 1 <= order_number <= 2147483647):
            raise APIError(400, 'Informe um número de pedido inteiro e positivo.', 'INVALID_ORDER_NUMBER')
        with self.connect() as c:
            self._session(c, session_id)
            if order_number is None:
                rows = c.execute('SELECT data FROM orders WHERE session_id=? ORDER BY number DESC', (session_id,)).fetchall()
            else:
                rows = c.execute('SELECT data FROM orders WHERE session_id=? AND number=? ORDER BY number DESC', (session_id, order_number)).fetchall()
            orders = [normalize_order(json.loads(row['data'])) for row in rows]
        return {'orders': orders, 'checked_at': now()}

    def records(self, table):
        if table not in ('orders', 'calls'):
            raise ValueError('unsupported record')
        with self.connect() as c:
            if table == 'calls':
                # Classifique antes do limite para não esconder chamados antigos ainda ativos.
                values = [normalize_call(json.loads(row['data'])) for row in c.execute('SELECT data FROM calls ORDER BY rowid DESC')]
                active = [value for value in values if value['status'] in ('pending', 'attending')]
                done = [value for value in values if value['status'] not in ('pending', 'attending')]
                active.sort(key=lambda value: (0 if value['request_count'] >= 2 else 1, value['created_at'], value['id']))
                done.sort(key=lambda value: value['updated_at'], reverse=True)
                return (active + done)[:300]
            return [normalize_order(json.loads(r['data'])) for r in c.execute('SELECT data FROM orders ORDER BY number DESC LIMIT 300')]

    def update_record(self, table, record_id, status):
        states = ORDER_STATES if table == 'orders' else CALL_STATES
        if status not in states:
            raise APIError(400, 'Situação inválida.')
        with self.lock, self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT data FROM %s WHERE id=?' % table, (record_id,)).fetchone()
            if not row:
                raise APIError(404, 'Registro não encontrado.')
            value = normalize_call(json.loads(row['data'])) if table == 'calls' else normalize_order(json.loads(row['data']))
            current = states.index(value['status'])
            desired = states.index(status)
            if desired not in (current, current + 1):
                raise APIError(409, 'Atualize uma etapa de cada vez.', 'INVALID_TRANSITION')
            value.update(status=status, updated_at=now())
            c.execute('UPDATE %s SET data=? WHERE id=?' % table, (json.dumps(value, ensure_ascii=False), record_id))
            return value

    def update_product(self, product_id, changes):
        with self.lock, self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT data FROM products WHERE id=?', (product_id,)).fetchone()
            if row is None:
                raise APIError(404, 'Produto não encontrado.', 'PRODUCT_NOT_FOUND')
            p = json.loads(row['data'])
            if 'available' in changes:
                if not isinstance(changes['available'], bool):
                    raise APIError(400, 'Disponibilidade inválida.')
                p['available'] = changes['available']
            for field in ('price_cents', 'promo_price_cents'):
                if field in changes:
                    v = changes[field]
                    if field == 'promo_price_cents' and v is None:
                        p[field] = None
                    elif isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 100000:
                        raise APIError(400, 'Informe um preço em centavos entre 1 e 100000.')
                    else:
                        p[field] = v
            if p.get('promo_price_cents') is not None and p['promo_price_cents'] > p['price_cents']:
                raise APIError(400, 'O preço promocional deve ser menor ou igual ao preço normal.')
            c.execute('UPDATE products SET data=? WHERE id=?', (json.dumps(p, ensure_ascii=False), product_id))
            return decorate_product(p)

    def update_settings(self, changes):
        with self.lock, self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            settings = json.loads(c.execute('SELECT data FROM settings WHERE id=1').fetchone()['data'])
            for field in ('restaurant_name', 'assistant_name', 'promotion_title', 'promotion_description'):
                if field in changes:
                    settings[field] = clean(changes[field], 250 if field == 'promotion_description' else 80)
                    if field == 'restaurant_name' and not settings[field]:
                        raise APIError(400, 'Informe o nome do estabelecimento.')
            for field in ('idle_timeout_seconds', 'warn_after_seconds'):
                if field in changes:
                    v = changes[field]
                    if isinstance(v, bool) or not isinstance(v, int) or not 5 <= v <= 300:
                        raise APIError(400, 'O tempo deve ser um inteiro entre 5 e 300 segundos.')
                    settings[field] = v
            if settings['warn_after_seconds'] >= settings['idle_timeout_seconds']:
                raise APIError(400, 'O aviso deve acontecer antes do encerramento.')
            c.execute('UPDATE settings SET data=? WHERE id=1', (json.dumps(settings, ensure_ascii=False),))
        return settings

    def history(self, session_id):
        with self.connect() as c:
            row = c.execute('SELECT history FROM sessions WHERE id=?', (session_id,)).fetchone()
            if not row:
                raise APIError(404, 'Atendimento não encontrado.')
            return json.loads(row['history'])

    def append_history(self, session_id, text, reply):
        history = self.history(session_id)
        history.extend([{'role': 'user', 'content': text}, {'role': 'assistant', 'content': reply}])
        with self.lock, self.connect() as c:
            c.execute('UPDATE sessions SET history=? WHERE id=?', (json.dumps(history[-24:], ensure_ascii=False), session_id))


def call_request_id(value=None):
    if value is None:
        return uid()
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9._:-]{1,160}', value):
        raise APIError(400, 'Identificador da solicitação inválido.', 'INVALID_REQUEST_ID')
    return value


def normalize_call(value):
    value = dict(value)
    count = value.get('request_count')
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        count = 1
    value['request_count'] = count
    if not isinstance(value.get('last_requested_at'), str) or not value['last_requested_at']:
        value['last_requested_at'] = value.get('created_at') or value.get('updated_at') or now()
    return value


def status_message(status):
    orders = status['orders']
    if not orders:
        return 'Não encontrei pedido enviado neste atendimento com essa consulta. Se você já pediu em outro atendimento, posso chamar um garçom para verificar.'
    labels = {'received': 'foi recebido pela cozinha', 'preparing': 'está em preparo',
              'ready': 'está pronto', 'delivered': 'foi marcado como entregue'}
    return ' '.join('O pedido #%03d %s.' % (order['number'], labels.get(order['status'], 'está com status não identificado; um garçom pode verificar')) for order in orders)


def status_inquiry(text):
    t = normalized(text)
    subject = bool(re.search(r'\b(pedido|prato|refeicao|sobremesa|bebida|lanche|hamburguer|hamburger|burger|burguer)\b', t))
    inquiry = bool(re.search(r'\b(status|andamento|cade|pronto|pronta|preparo|demor\w*|cheg\w*)\b|como (?:esta|ta|anda|vai)|onde (?:esta|ta)|ja saiu|(?:ve|ver|consulta|consultar|saber).*(?:pedido|lanche)', t))
    generic = bool(re.search(r'\b(ja|ainda)\s+(?:nao\s+)?(?:esta|ta|ficou)?\s*(?:pronto|pronta|saiu|chegou)\b|quanto tempo falta', t))
    short = bool(re.fullmatch(r'\s*(?:e\s+)?(?:o\s+)?(?:meu|nosso)\s+(?:pedido|lanche)[?!. ]*', t))
    if re.search(r'\bnao quero\s+(?:ver|saber|consultar).*\b(pedido|status)\b', t):
        return False
    return subject and inquiry or generic or short


def status_order_number(text):
    t = normalized(text)
    match = re.search(r'\bpedido\s*(?:numero|n[.oº°]*)?\s*#?\s*(\d+)\b', t)
    if match:
        return int(match.group(1))
    spoken = {'um': 1, 'dois': 2, 'tres': 3, 'quatro': 4, 'cinco': 5, 'seis': 6,
              'sete': 7, 'oito': 8, 'nove': 9, 'dez': 10, 'onze': 11, 'doze': 12,
              'treze': 13, 'catorze': 14, 'quatorze': 14, 'quinze': 15, 'dezesseis': 16,
              'dezessete': 17, 'dezoito': 18, 'dezenove': 19, 'vinte': 20, 'trinta': 30,
              'quarenta': 40, 'cinquenta': 50, 'sessenta': 60, 'setenta': 70, 'oitenta': 80, 'noventa': 90}
    match = re.search(r'\bpedido\s+(?:numero\s+)?(' + '|'.join(spoken) + r')\b', t)
    if not match:
        return None
    value = spoken[match.group(1)]
    tail = re.match(r'\s+e\s+(um|dois|tres|quatro|cinco|seis|sete|oito|nove)\b', t[match.end():])
    return value + spoken[tail.group(1)] if tail and value >= 20 else value


def human_request(text):
    t = normalized(text)
    human = r'(?:garcom|garcon|humano|atendente)'
    articles = r'(?:(?:um|uma|o|a|nenhum|nenhuma)\s+)?'
    if re.fullmatch(r'\s*(?:um |uma |o |a )?' + human + r'(?: humano)?[?!. ]*', t):
        return True
    negative_human = re.search(r'\b(?:nao|nunca)\s+(?:quero|precis[ao])\s+(?:(?:falar|conversar)\s+com\s+)?' + articles + human + r'\b', t)
    negative_call = re.search(r'\b(?:nao|nunca)\s+(?:(?:quero|precis[ao]|pode|deve|va|vai)\s+)?(?:(?:que|mais)\s+)?cham\w*\s+' + articles + r'(?:' + human + r'|ninguem)\b', t)
    refusal = negative_human or negative_call or re.search(r'\b(?:nao precisa|nao quero mais|pode cancelar|cancela|cancelar) (?:chamar|o chamado|a solicitacao)\b', t)
    if refusal:
        return False
    meta = re.search(r'^(?:como|onde|por que|porque|qual|quais|quando|tem|existe|voces tem|voce tem|e possivel|o que|para que|pra que|se|caso)\b|\b(?:saber como|explica como|acontece se|o que acontece)\b', t)
    if meta:
        return False
    reinforcement = bool(re.search(r'\bja (?:chamei|chamamos|pedi|solicitei)\b.*(?:ninguem|nao).*(?:veio|chegou|atendeu|apareceu)|ninguem (?:veio|me atendeu|apareceu)|ainda (?:estou|to) esperando (?:o |um )?garcom|continuo (?:esperando|aguardando).*(?:garcom|atendimento)|garcom.*(?:ainda )?nao (?:veio|chegou|apareceu)|nao veio (?:nenhum |o |um )?garcom|cade (?:o |um )?garcom|(?:reforca|reforcar|reforce|reiterar|reitera) (?:o |meu |esse |este )?chamado', t))
    if reinforcement:
        return True
    pattern = r'\b(?:chama|chame|chamar|solicito|solicite|quero|preciso)(?:\s+(?:de|um|uma|o|a|por|favor|falar|conversar|com|atendimento|me|pode)){0,7}\s+' + human + r'\b'
    for match in re.finditer(pattern, t):
        prefix = t[:match.start()]
        if not re.search(r'\b(?:nao|nunca)(?:\s+(?:quero|preciso|precisa|de|um|uma|o|a|por|favor|que|voce|pode|para)){0,7}\s*$', prefix) and not re.search(r'\b(?:se|caso|quando)\b[^,.!;]*$', prefix):
            return True
    return False


def tool_definitions(realtime=False):
    tools = []
    for name, (description, properties, required) in ACTIONS.items():
        tools.append({'type': 'function', 'name': name, 'description': description,
                      'parameters': {'type': 'object', 'properties': properties, 'required': required, 'additionalProperties': False}})
        if not realtime:
            tools[-1]['strict'] = True
    return tools


def instructions(store, session):
    settings = store.settings()
    personality = PERSONALITY['instructions'].replace('{{assistant_name}}', settings['assistant_name'] or 'a assistência virtual').replace('{{restaurant_name}}', settings['restaurant_name'] or 'restaurante')
    return personality + '\n\n# Dados atuais do atendimento\n' + json.dumps({
        'promotion_title': settings['promotion_title'],
        'promotion_description': settings['promotion_description'],
        'catalog': store.products(), 'session': session,
    }, ensure_ascii=False)


def declines_squeezing(text):
    return bool(re.search(r'\b(?:sem|nem|nao(?:\s+(?:quero(?:\s+que)?|precis[ao](?:\s+de)?))?)\s+(?:espremer|esprema|espremido)\b', normalized(text)))


def demo_preparation_notes(notes, values, refused):
    # Remova apenas fragmentos padronizados contraditórios, preservando texto livre.
    contradictions = set()
    if 'ice' in values:
        contradictions.add('sem gelo')
    if 'lemon' in values:
        contradictions.add('sem limao')
    if 'squeezed_lemon' in values:
        contradictions.add('nao espremer o limao')
    parts = [part.strip() for part in notes.split(';') if part.strip()]
    parts = [part for part in parts if normalized(part) not in contradictions]
    parts.extend(value for value in refused if value not in parts)
    return '; '.join(parts)


def demo_drink_options(text, current=None):
    """Roteiro: recusas parciais preservam escolhas; escolhas com só substituem."""
    t = normalized(text)
    previous = list(current or [])
    if re.search(r'\b(sem (?:complementos|nada|extras)|natural|pura|puro|so a lata|so a garrafa)\b|nao quero complementos', t):
        return []
    if re.search(r'(?:seguir|servir|ficar|deixar|deixa).*como esta|como esta|assim mesmo|deixa assim', t):
        return previous
    if re.fullmatch(r'\s*(?:nao|nao precisa|nao obrigado|nao obrigada)[.! ]*', t):
        return [key for key in previous if key != 'squeezed_lemon']
    if not re.search(r'\b(copo|gelo|limao|laranja|espremer|esprema|espremido)\b', t):
        return None
    selected = set() if re.search(r'\b(so|apenas|somente)\b', t) else set(previous)
    positives, negatives = set(), set()
    for word, key in [('copo', 'cup'), ('gelo', 'ice'), ('limao', 'lemon'), ('laranja', 'orange')]:
        for match in re.finditer(r'\b' + word + r'\b', t):
            prefix = t[max(0, match.start() - 28):match.start()]
            target = negatives if re.search(r'(?:sem|nem|nao quero|nao precisa(?: de)?)\s*$', prefix) else positives
            target.add(key)
    if 'orange' in positives and 'lemon' not in positives:
        selected.difference_update(('lemon', 'squeezed_lemon'))
    elif 'lemon' in positives and 'orange' not in positives:
        selected.discard('orange')
    selected.update(positives)
    selected.difference_update(negatives)
    if 'lemon' in negatives:
        selected.discard('squeezed_lemon')
    for match in re.finditer(r'\b(espremer|esprema|espremido)\b', t):
        prefix = t[max(0, match.start() - 28):match.start()]
        if declines_squeezing(prefix + match.group(0)):
            selected.discard('squeezed_lemon')
        else:
            selected.add('squeezed_lemon')
    return [key for key in DRINK_CONFIG['labels'] if key in selected]


DEMO_PRODUCT_ALIASES = {'classic': [r'\bclassico\b'], 'cheddar': [r'\bcheddar\b', r'\bduplo\b'], 'bacon': [r'\bbacon\b'], 'veggie': [r'\bvegetariano\b', r'\bveggie\b', r'\bvegetal\b', r'\bverde\b'], 'cola': [r'\bcola\b', r'\bcoca\b'], 'guarana': [r'\bguarana\b'], 'orange': [r'\blaranja\b'], 'passion': [r'\bmaracuja\b'], 'sparkling': [r'\bagua com gas\b'], 'water': [r'\bagua sem gas\b', r'\bagua\b']}


class ProductMention(NamedTuple):
    start: int
    end: int
    product_id: str


ITEM_SEPARATOR = re.compile(r'(?:\s+e\s+|,\s*)(?:(um|uma|dois|duas|tres|quatro|\d+)\s+)?$')


def product_mentions(products, text):
    """Prefer the longest complete catalog name; ask before choosing a shared alias."""
    matches = []
    for product in products.values():
        names = [product['name'], *product.get('aliases', [])]
        patterns = [r'(?<!\w)' + re.escape(normalized(name)) + r'(?!\w)' for name in names]
        if 'aliases' not in product:
            patterns.extend(DEMO_PRODUCT_ALIASES.get(product['id'], []))
        for pattern in patterns:
            for match in re.finditer(pattern, text):
                # A slice in a drink is not an order for the legacy orange juice.
                if ('aliases' not in product and product['id'] == 'orange'
                        and re.search(r'\b(guarana|agua|cola|coca)\b', text) and not re.search(r'\bsuco(?: de)? laranja\b', text)):
                    continue
                matches.append((match.start(), match.end(), product['id']))
    matches.sort(key=lambda item: (item[0], -item[1]))
    accepted, used = [], set()
    last_end = 0
    for start, end, product_id in matches:
        if accepted and accepted[-1][:2] == (start, end) and accepted[-1][2] != product_id:
            raise APIError(400, 'Mais de um produto corresponde a esse nome. Qual item do cardápio você quer?', 'PRODUCT_CLARIFICATION_REQUIRED')
        if start < last_end or product_id in used:
            continue
        preceding = text[last_end:start]
        if re.search(r'\bsem\s+', preceding):
            # A catalog name after "sem" can be an ingredient. Only a new item
            # boundary ends that exclusion, e.g. "sem tomate e café espresso".
            separator = ITEM_SEPARATOR.search(preceding)
            if not separator or not accepted:
                continue
            previous = products[accepted[-1].product_id]
            name = text[start:end]
            if not separator.group(1) and any(normalized(ing) == name or normalized(ing).startswith(name + ' ')
                                              for ing in previous.get('ingredients', [])):
                raise APIError(400, 'Você quer retirar esse ingrediente ou pedir outro produto? Informe os itens separadamente.', 'PRODUCT_CLARIFICATION_REQUIRED')
        accepted.append(ProductMention(start, end, product_id))
        last_end = end
        used.add(product_id)
    return accepted


CHOICE_SEPARATOR = re.compile(r'(?:\s+e\s+|\s*,\s*)')


def consume_label(phrase, labels):
    """Consume an entire catalog label, including internal conjunctions."""
    for label in labels:
        if phrase.startswith(label):
            rest = phrase[len(label):]
            if not rest:
                return label, ''
            separator = CHOICE_SEPARATOR.match(rest)
            if separator:
                return label, rest[separator.end():]
    return None, phrase


def preparation_from_text(product, text, current=None, *, include_ingredients=False):
    """Return confirmed options (or None if pending) and explicit ingredient removals."""
    if product.get('legacy_drink_options'):
        return demo_drink_options(text, current), []
    by_label = {}
    for option in product.get('drink_options', []):
        by_label.setdefault(normalized(option['label']), []).append(option['id'])
    labels = sorted(by_label, key=len, reverse=True)
    for empty_preparation in ('sem complementos', 'sem nada', 'sem extras'):
        if empty_preparation not in by_label:
            by_label[empty_preparation] = []
            labels.append(empty_preparation)
    ingredient_labels = sorted((normalized(value) for value in product.get('ingredients', [])), key=len, reverse=True)
    phrase = text.strip(' ,.!')
    if phrase not in by_label:
        phrase = re.sub(r'^(?:eu quero|quero|pode ser|prefiro|gostaria)\s+(?=com\s)', '', phrase)
    selected, removed = None, []
    removing = False
    while phrase:
        label, rest = consume_label(phrase, labels)
        if label is None and phrase.startswith('com '):
            label, rest = consume_label(phrase[4:], labels)
        if label is not None:
            ids = by_label[label]
            if len(ids) > 1:
                raise APIError(400, 'Há opções com o mesmo nome. Escolha o preparo na tela.', 'PREPARATION_CLARIFICATION_REQUIRED')
            selected = (selected or []) + ids
            removing = False
        elif include_ingredients and (phrase.startswith('sem ') or removing):
            phrase = re.sub(r'^(?:sem\s+)?(?:(?:o|a|os|as)\s+)?', '', phrase)
            ingredient, rest = consume_label(phrase, ingredient_labels)
            if ingredient is None:
                parts = CHOICE_SEPARATOR.split(phrase, maxsplit=1)
                ingredient = parts[0]
                rest = parts[1] if len(parts) == 2 else ''
            removed.append(resolve_ingredient(product, ingredient))
            removing = True
        else:
            if include_ingredients and (selected is not None or removed or re.search(r'\bsem\s+', phrase)):
                raise APIError(400, 'Não identifiquei todas as escolhas para %s. Informe o preparo e os ingredientes novamente.' % product['name'], 'PREPARATION_CLARIFICATION_REQUIRED')
            return None, []
        phrase = rest
    return selected, removed


def resolve_ingredient(product, phrase):
    choices = [value for value in product.get('ingredients', []) if normalized(value) == phrase]
    if not choices:
        # Nomes curtos só são resolvidos quando há um único ingrediente correspondente.
        choices = [value for value in product.get('ingredients', []) if normalized(value).startswith(phrase + ' ')]
    if len(choices) != 1:
        raise APIError(400, 'Qual ingrediente de %s você quer retirar? Os ingredientes são: %s.' % (product['name'], ', '.join(product.get('ingredients', []))), 'INGREDIENT_CLARIFICATION_REQUIRED')
    return choices[0]


def demo_removed_ingredients(product, text):
    """Resolve apenas retiradas claras; os valores retornados são nomes do catálogo."""
    clauses = re.findall(r'\b(?:sem|tir(?:a|ar|e)|retir(?:a|ar|e)|remov(?:a|er|e))\s+(.*?)(?=\b(?:do|da|no|na)\s+(?:meu\s+|minha\s+)?(?:lanche|hamburguer|brasa|classico|bacon|cheddar|duplo|verde|veggie|vegetariano)\b|$)', normalized(text))
    if not clauses:
        return None
    selected = []
    for clause in clauses:
        for phrase in re.split(r'\s+e\s+|,|\s+sem\s+', clause):
            phrase = re.sub(r'^(?:o|a|os|as)\s+|\s+(?:por favor|obrigad[oa])[.! ]*$', '', phrase.strip()).strip(' .!?')
            if not phrase:
                continue
            selected.append(resolve_ingredient(product, phrase))
    return normalize_removed_ingredients(product, selected)


def demo_change_ingredients(store, session, text, products):
    """Retirar um ingrediente jamais passa pela remoção da linha inteira."""
    t = normalized(text)
    command = re.search(r'\b(?:tir(?:a|ar|e)|retir(?:a|ar|e)|remov(?:a|er|e))\s+', t)
    starts_without = re.match(r'\s*sem\s+', t)
    if not command and not starts_without:
        return None
    customizable = [product for product in products.values() if product['allow_ingredient_removal']]
    # "Tira o bacon" pode ser o lanche inteiro; ingredientes pedem contexto inequívoco.
    ingredient_words = {normalized(ingredient) for product in customizable for ingredient in product['ingredients']}
    ingredient_words.update(value.split()[0] for value in list(ingredient_words))
    target_phrase = re.search(r'\b(?:do|da|no|na)\s+(?:meu\s+|minha\s+)?(.+)$', t)
    removal_text = t[:target_phrase.start()] if target_phrase else t
    mentioned = any(re.search(r'\b' + re.escape(word) + r'\b', removal_text) for word in ingredient_words)
    product_only = command and product_mentions(products, t[command.end():])
    if not starts_without and not target_phrase and (not mentioned or product_only):
        return None
    candidates = [line for line in session['cart'] if products[line['product_id']]['allow_ingredient_removal']]
    if target_phrase:
        target_ids = [match.product_id for match in product_mentions(products, target_phrase.group(1))]
        if not target_ids and target_phrase.group(1).strip(' .!?') not in ('produto', 'item', 'prato', 'lanche', 'pedido', 'hamburguer'):
            return {'session': session, 'message': 'Qual é o nome do item no rascunho?'}
        if target_ids:
            candidates = [line for line in candidates if line['product_id'] in target_ids]
    if len(candidates) != 1:
        message = 'De qual item do rascunho você quer retirar esse ingrediente?' if candidates else 'Não encontrei esse item no rascunho. Se o pedido já foi enviado, posso chamar um garçom para ajudar.'
        return {'session': session, 'message': message}
    line = candidates[0]
    try:
        removed = demo_removed_ingredients(products[line['product_id']], removal_text)
    except APIError as exc:
        return {'session': session, 'message': exc.message}
    if removed is None:
        return None
    return store.action(session['id'], {'action': 'set_removed_ingredients', 'line_id': line['id'], 'removed_ingredients': line.get('removed_ingredients', []) + removed})


def demo_chat(store, session_id, text, request_id=None):
    """Roteiro determinístico; a interface o identifica como demonstração sem OpenAI."""
    request_id = call_request_id(request_id)
    s, t = store.session(session_id), normalized(text)
    fallback = {'session': s, 'message': ''}
    if human_request(text):
        return store.action(session_id, {'action': 'call_waiter', 'reason': text, 'request_id': request_id})
    if status_inquiry(text):
        return store.action(session_id, {'action': 'get_order_status', 'order_number': status_order_number(text)})
    pending = pending_drink(s)
    products = {product['id']: product for product in store.products()}
    try:
        matches = product_mentions(products, t)
    except APIError as error:
        return {'session': s, 'message': error.message}
    new_product_order = bool(matches and re.search(r'\b(?:quero|adicion\w*|coloca\w*|manda\w*)\b', t))
    prep_target = pending or next((line for line in reversed(s['cart']) if products[line['product_id']].get('drink_options')), None)
    prep_product = products[prep_target['product_id']] if prep_target else None
    question = '?' in text or re.search(r'\b(como|tem|qual|quanto|mostra|foto|ingredientes)\b', t) and 'como esta' not in t
    prep, removed = None, []
    if prep_target and not question:
        try:
            prep, removed = preparation_from_text(
                prep_product, t, prep_target.get('options', []),
                include_ingredients=bool(pending and not matches and prep_product['allow_ingredient_removal']))
        except APIError as exc:
            return {'session': s, 'message': exc.message}
    # A afirmação se refere só à pergunta anterior de espremer limão, jamais ao envio.
    squeezed_followup = bool(pending and prep_product.get('legacy_drink_options') and pending['product_id'] in ('water', 'sparkling') and 'lemon' in pending.get('options', []) and 'squeezed_lemon' not in pending.get('options', []))
    if squeezed_followup and affirmative(text):
        prep = list(pending['options']) + ['squeezed_lemon']
    if prep_target and prep is not None and not new_product_order:
        values = normalize_drink_options(prep_product, prep)
        no_squeeze = declines_squeezing(text) or bool(re.search(r'nao precisa|como esta|natural|sem (?:nada|extras|complementos)', t))
        ask_squeezed = prep_product.get('legacy_drink_options') and prep_target['product_id'] in ('water', 'sparkling') and 'lemon' in values and 'squeezed_lemon' not in values and not squeezed_followup and not no_squeeze and not (prep_target.get('options_confirmed') is True and 'lemon' in prep_target.get('options', []))
        if ask_squeezed:
            result = store.action(session_id, {'action': 'update_item', 'line_id': prep_target['id'], 'options': values, 'options_confirmed': False})
            current = next(line for line in result['session']['cart'] if line['id'] == prep_target['id'])
            result.update(message=line_drink_prompt(current, prep_product), **pending_details(current, prep_product))
        elif removed:
            result = store.action(session_id, {'action': 'update_item', 'line_id': prep_target['id'], 'options': values,
                                               'options_confirmed': True, 'removed_ingredients': prep_target.get('removed_ingredients', []) + removed,
                                               'expected_revision': s['revision']})
        else:
            result = store.action(session_id, {'action': 'set_drink_options', 'line_id': prep_target['id'], 'options': values})
        if prep_product.get('legacy_drink_options'):
            refused = []
            if re.search(r'sem gelo|nao quero gelo', t):
                refused.append('Sem gelo')
            if re.search(r'sem limao|nao quero limao', t):
                refused.append('Sem limão')
            if declines_squeezing(text):
                refused.append('Não espremer o limão')
            notes = demo_preparation_notes(prep_target.get('notes', ''), values, refused)
            if notes != prep_target.get('notes', ''):
                updated = store.action(session_id, {'action': 'update_item', 'line_id': prep_target['id'], 'notes': notes})
                result['session'] = updated['session']
        return result
    if pending and affirmative(text):
        return {'session': s, 'message': line_drink_prompt(pending, prep_product), **pending_details(pending, prep_product)}
    if re.search(r'\b(nao|nunca)\b', t):
        fallback['message'] = 'Tudo bem, não alterei seu pedido nem abri chamado. O que você prefere fazer?'
        return fallback
    if not new_product_order and not question:
        changed_ingredients = demo_change_ingredients(store, s, text, products)
        if changed_ingredients is not None:
            return changed_ingredients
    if re.fullmatch(r'\s*(?:um |uma |o |a )?(?:garcom|garcon|humano|atendente|atendimento humano)[.! ]*', t):
        return store.action(session_id, {'action': 'call_waiter', 'reason': text, 'request_id': request_id})
    if re.search(r'\b(limpar|esvaziar|recomecar)\b', t) or 'cancelar pedido' in t:
        return store.action(session_id, {'action': 'clear_cart'})
    if affirmative(text) and s['reviewed_revision'] == s['revision'] and s['cart']:
        return store.action(session_id, {'action': 'confirm_order', 'revision': s['revision'], 'confirmed': True, 'source': 'voice', 'confirmation_text': text})
    if re.search(r'\b(revisar|resumo|conferir|finalizar|fechar pedido)\b', t) or 'enviar pedido' in t:
        return store.action(session_id, {'action': 'review_order'})
    name_match = re.search(r'(?:meu nome [eé]|me chamo|sou (?:o|a))\s+([\wÀ-ÿ][\wÀ-ÿ \-]{0,65})', text, re.I)
    requested_categories = {p['category'] for p in products.values()
                            if re.search(r'(?<!\w)' + re.escape(normalized(p['category'])) + r'(?!\w)', t)}
    name_only = not matches and not requested_categories and not question and len(text.split()) <= 3 and not re.search(r'\b(quero|lanche|menu|cardapio|oi|ola|bom|boa|tudo|sim|nao|pular|prefiro|sem|quanto|qual|promocao|agua|suco|cola|bacon|classico|cheddar|vegetariano|guarana|refrigerante|pode|enviar|manda|confirmo|confirmar|revisar|finalizar|fechar|remover|limpar|chamar|copo|gelo|limao|espremer|espremido|natural|pedido|status|andamento|pronto|pronta)\b', t)
    if name_match or (not s['customer_name'] and name_only):
        return store.action(session_id, {'action': 'set_name', 'name': name_match.group(1) if name_match else text})
    if re.search(r'\b(promocao|oferta|economizar)\b', t):
        offers = [p for p in products.values() if p.get('promo_price_cents') is not None]
        p = next((offer for offer in offers if offer['available']), None)
        if p is None:
            return {'session': s, 'message': 'O item em promoção está esgotado.' if offers else 'O cardápio não tem promoção cadastrada no momento.'}
        result = store.action(session_id, {'action': 'show_product', 'product_id': p['id']})
        result['message'] = '%s por %s. Gostaria de acrescentar ao pedido?' % (p['name'], money(p['promo_price_cents']))
        return result
    if re.search(r'\b(recomenda|sugere|sugestao|opiniao|indica|gosto|melhor)\b', t):
        available = [p for p in products.values() if p['available']]
        if not available:
            return {'session': s, 'message': 'O cardápio está indisponível no momento. Posso chamar um garçom para ajudar?'}
        # Prefer an explicitly mentioned product or ingredient over the first menu item.
        preferred = [products[match.product_id] for match in matches if products[match.product_id]['available']]
        if re.search(r'\b(alerg\w*|intoler\w*|gluten|lactose|vegetarian\w*|vegan\w*)\b|\bsem carne\b', t):
            return {'session': s, 'message': 'Posso mostrar os ingredientes cadastrados. Para confirmar restrições alimentares e o preparo, posso chamar um garçom.'}
        p = next(iter(preferred), None)
        if p is None:
            p = next((p for p in available if any(normalized(ing) in t for ing in p['ingredients'])), available[0])
        result = store.action(session_id, {'action': 'show_product', 'product_id': p['id']})
        result['message'] = '%s está disponível. %s' % (p['name'], p['description'])
        return result
    if matches:
        if len(matches) > 1 and re.search(r'\bou\b', t) and not question:
            return {'session': s, 'message': 'Qual desses produtos você gostaria de pedir?'}
        remove = bool(re.search(r'\b(remov\w*|tir\w*|exclu\w*)\b', t))
        explore = bool(re.search(r'\bquero\s+(?:conhecer|ver|saber|entender|olhar)\b', t))
        query = explore or bool(re.search(r'\b(mostra\w*|foto|ingrediente\w*|preco|quanto|como|tem|qual)\b', t)) and not re.search(r'\b(quero|adicion\w*|coloca\w*|manda\w*)\b', t)
        if query:
            result = store.action(session_id, {'action': 'present_products', 'product_ids': [match.product_id for match in matches], 'mode': 'ingredients' if re.search(r'\bingrediente\w*\b', t) else 'photo'})
            # O campo antigo continua disponível para clientes sem apresentação sequencial.
            result['product'] = next(product for product in store.products() if product['id'] == matches[0].product_id)
            return result
        additions = []
        result = fallback
        for match_index, (pos, end, product_id) in enumerate(matches):
            if remove:
                current = store.session(session_id)
                lines = [x for x in current['cart'] if x['product_id'] == product_id]
                if len(lines) > 1:
                    return {'session': current, 'message': 'Há mais de uma linha desse item. Qual delas você quer remover?'}
                if not lines:
                    result = {'session': current, 'message': 'Esse produto não está no seu rascunho.'}
                else:
                    result = store.action(session_id, {'action': 'remove_item', 'line_id': lines[0]['id']})
            else:
                before = t[max(0, pos - 25):pos].split()
                token = before[-1] if before else ''
                numbers = {'um': 1, 'uma': 1, 'dois': 2, 'duas': 2, 'tres': 3, 'quatro': 4}
                qty = int(token) if token.isdigit() else numbers.get(token, 1)
                next_start = matches[match_index + 1].start if match_index + 1 < len(matches) else len(t)
                suffix = t[end:next_start]
                if match_index + 1 < len(matches):
                    suffix = ITEM_SEPARATOR.sub('', suffix)
                product = products[product_id]
                notes, extra = '', {}
                options = None
                try:
                    if product.get('drink_options'):
                        options, removed = preparation_from_text(product, suffix, include_ingredients=product['allow_ingredient_removal'])
                        extra['removed_ingredients'] = removed
                    elif product['allow_ingredient_removal']:
                        extra['removed_ingredients'] = demo_removed_ingredients(product, suffix) or []
                except APIError as exc:
                    return {'session': s, 'message': exc.message}
                if options is not None:
                    values = normalize_drink_options(product, options)
                    no_squeeze = declines_squeezing(suffix) or bool(re.search(r'natural|sem (?:nada|extras|complementos)', suffix))
                    needs_squeezed = product.get('legacy_drink_options') and product_id in ('water', 'sparkling') and 'lemon' in values and not no_squeeze and 'squeezed_lemon' not in values
                    extra.update(options=values, options_confirmed=not needs_squeezed)
                if product.get('legacy_drink_options'):
                    notes = '; '.join(label for label in ('Sem gelo', 'Sem limão') if normalized(label) in suffix)
                additions.append({'product_id': product_id, 'quantity': qty, 'notes': notes, **extra})
        if additions:
            result = store.add_items(session_id, additions, s['revision'])
        if len(matches) > 1 and not query and not remove:
            result['message'] = 'Adicionei os itens ao rascunho. Quer mais alguma coisa ou já podemos revisar?'
        current = store.session(session_id)
        pending = pending_drink(current)
        if pending and not query and not remove:
            result.update(message='Os itens estão no rascunho. ' + line_drink_prompt(pending, products[pending['product_id']]), **pending_details(pending, products[pending['product_id']]))
        return result
    if s['reviewed_revision'] == s['revision'] and re.search(r'\b(nao|espera|ainda)\b', t):
        fallback['message'] = 'Tudo bem, não enviei. O que você quer ajustar?'
    elif requested_categories or re.search(r'\b(cardapio|menu|opcoes|lanches)\b', t):
        available = [p['id'] for p in products.values() if p['available']
                     and (not requested_categories or p['category'] in requested_categories)]
        if available:
            return store.action(session_id, {'action': 'present_products', 'product_ids': available[:10], 'mode': 'ingredients' if 'ingredientes' in t else 'photo'})
        fallback['message'] = 'O cardápio está indisponível no momento. Posso chamar um garçom para ajudar?'
    elif not s['customer_name'] and not re.search(r'\b(pular|prefiro|sem nome)\b', t):
        settings = store.settings()
        name = settings['assistant_name']
        venue = settings['restaurant_name']
        identity = (name + ', assistente virtual') if name else 'a assistência virtual'
        fallback['message'] = 'Oi! Sou %s%s. Como você se chama?' % (identity, ' de ' + venue if venue else '')
    else:
        fallback['message'] = 'Neste atendimento por texto, peça um produto pelo nome ou escreva “cardápio”, “revisar pedido” ou “chamar garçom”. O atendimento livre por IA fica disponível depois de configurar a OpenAI.'
    return fallback


def transcription_config(products, assistant_name=''):
    profile = PERSONALITY.get('transcription', {})
    glossary = []
    for product in products:
        glossary.extend([product.get('name', ''), *product.get('ingredients', []),
                         *[item.get('label', '') for item in product.get('drink_options', [])]])
    glossary = list(dict.fromkeys(value for value in glossary if isinstance(value, str) and value))
    base = profile.get('prompt', 'Transcreva fielmente a fala em português brasileiro. Não complete palavras nem invente pedidos.')
    identity = ('Assistente: ' + assistant_name + '. ') if assistant_name else ''
    prompt = base + '\n' + identity + 'Vocabulário do cardápio para reconhecer sem inventar: ' + ', '.join(glossary)
    if len(prompt) > 900:
        prompt = prompt[:900]
        boundary = max(prompt.rfind(' '), prompt.rfind('\n'), prompt.rfind('\t'))
        if boundary > 0:
            prompt = prompt[:boundary]
        prompt = prompt.rstrip(' ,;')
    return {'model': os.getenv('OPENAI_TRANSCRIBE_MODEL', profile.get('model', 'gpt-4o-mini-transcribe')),
            'language': profile.get('language', 'pt'), 'prompt': prompt}


async def openai_post(path, payload, key):
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(45, connect=15)) as client:
            response = await client.post('https://api.openai.com/v1/' + path, headers={'Authorization': 'Bearer ' + key}, json=payload)
    except (httpx.TimeoutException, httpx.NetworkError):
        raise APIError(502, 'Não consegui conectar à OpenAI agora. Tente novamente ou chame um garçom.', 'AI_CONNECTION_ERROR')
    if response.status_code >= 400:
        message = 'A OpenAI recusou a solicitação. Confira a chave, o acesso ao modelo e os créditos no servidor.'
        if response.status_code == 429:
            message = 'O serviço de IA atingiu um limite. Tente novamente em instantes ou chame um garçom.'
        raise APIError(502, message, 'AI_UPSTREAM_ERROR')
    try:
        return response.json()
    except ValueError:
        raise APIError(502, 'O serviço de IA retornou uma resposta inválida.', 'AI_UPSTREAM_ERROR')


async def ai_chat(store, session_id, text, request_id=None):
    key = os.getenv('OPENAI_API_KEY', '').strip()
    if not key:
        raise APIError(503, 'A chave OpenAI ainda não foi configurada no servidor.', 'AI_NOT_CONFIGURED')
    request_id = call_request_id(request_id)
    s = store.session(session_id)
    history = store.history(session_id)
    inputs = history + [{'role': 'user', 'content': text}]
    result = {'session': s, 'message': ''}
    for _ in range(5):
        response = await openai_post('responses', {'model': os.getenv('OPENAI_TEXT_MODEL', 'gpt-4.1-mini'),
            'instructions': instructions(store, store.session(session_id)), 'input': inputs,
            'tools': tool_definitions(), 'store': False, 'max_output_tokens': 1000, 'parallel_tool_calls': False}, key)
        output = response.get('output', [])
        calls = [x for x in output if x.get('type') == 'function_call']
        if not calls:
            message = ''.join(part.get('text', '') for item in output for part in item.get('content', []) if part.get('type') == 'output_text').strip()
            result.update(session=store.session(session_id), message=message or 'Posso ajudar a escolher um lanche ou chamar um garçom?')
            store.append_history(session_id, text, result['message'])
            return result
        inputs += output
        for call in calls[:8]:
            try:
                args = json.loads(call.get('arguments', '{}'))
                args.update(action=call['name'], source='voice', confirmation_text=text)
                if call['name'] == 'call_waiter':
                    args['request_id'] = request_id
                # A revisão precisa existir ANTES desta mensagem; impede revisar e confirmar no mesmo turno.
                if call['name'] == 'confirm_order' and s['reviewed_revision'] != s['revision']:
                    raise APIError(400, 'Primeiro revise o pedido e espere uma nova confirmação do cliente.', 'CONFIRMATION_REQUIRED')
                operation = store.action(session_id, args)
                result.update(operation)
                response_data = operation
            except (APIError, ValueError, TypeError, KeyError) as exc:
                response_data = {'error': exc.message, 'code': exc.code, **exc.details} if isinstance(exc, APIError) else {'error': 'Argumentos inválidos da ferramenta.'}
            inputs.append({'type': 'function_call_output', 'call_id': call['call_id'], 'output': json.dumps(response_data, ensure_ascii=False)})
    raise APIError(502, 'Não consegui concluir o atendimento. Seu rascunho foi preservado; tente novamente ou chame um garçom.', 'AI_TOOL_LIMIT')


class Hardware:
    def __init__(self):
        self.button = None
        self.pin = None
        self.loop = None
        self.clients = set()
        self.last_press = 0.0

    async def start(self):
        self.loop = asyncio.get_running_loop()
        pin = os.getenv('GPIO_PIN', '').strip()
        if not pin:
            return
        try:
            number = int(pin)
            if not 2 <= number <= 27:
                raise ValueError('GPIO_PIN fora da faixa')
            from gpiozero import Button
            self.button = Button(number, pull_up=True, bounce_time=0.05)
            self.pin = number
            self.button.when_pressed = self._pressed
        except Exception:
            # Não expõe detalhes nem interrompe a demonstração em computador sem GPIO.
            self.button, self.pin = None, None
            print('GPIO indisponível: confira GPIO_PIN, pinagem da tela e permissões do usuário.')

    def _pressed(self):
        stamp = time.monotonic()
        if stamp - self.last_press < 0.15:
            return
        self.last_press = stamp
        if self.loop and not self.loop.is_closed():
            asyncio.run_coroutine_threadsafe(self.broadcast(), self.loop)

    async def broadcast(self):
        for client in list(self.clients):
            try:
                await client.send_json({'type': 'button_pressed'})
            except Exception:
                self.clients.discard(client)

    async def stop(self):
        if self.button:
            self.button.close()
        self.button = None
        for client in list(self.clients):
            with contextlib.suppress(Exception):
                await client.close()
        self.clients.clear()


def create_app(db_path: Optional[Path] = None, catalog_path: Optional[Path] = None, web_path: Optional[Path] = None):
    database = Path(db_path or os.getenv('MESA_DB_PATH', str(ROOT / 'data' / 'mesa.sqlite3')))
    web = Path(web_path or ROOT / 'web')
    store, hardware = Store(database, catalog_path), Hardware()

    @asynccontextmanager
    async def lifespan(app):
        await hardware.start()
        yield
        await hardware.stop()

    app = FastAPI(title='Brasa · Mesa IA local', lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store, app.state.hardware = store, hardware
    token_buckets = {}

    @app.exception_handler(APIError)
    async def api_error(request, exc):
        return JSONResponse({'error': exc.message, 'code': exc.code, **exc.details}, status_code=exc.status)

    def is_local(host):
        if host in ('testclient', 'localhost'):
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False

    def token_valid(request):
        expected = os.getenv('ADMIN_TOKEN', '')
        token = request.headers.get('authorization', '').removeprefix('Bearer ')
        if not token:
            token = request.cookies.get('mesa_admin', '')
        return bool(expected and hmac.compare_digest(token, expected))

    @app.middleware('http')
    async def protect_local_api(request, call_next):
        remote = not is_local(request.client.host if request.client else '')
        hostname = (request.url.hostname or '').lower()
        allowed_hosts = {'localhost', '127.0.0.1', '::1', 'testserver', socket.gethostname().lower(), socket.gethostname().lower() + '.local'}
        allowed_hosts.update(x.strip().lower() for x in os.getenv('MESA_ALLOWED_HOSTS', '').split(',') if x.strip())
        try:
            host_is_private = ipaddress.ip_address(hostname).is_private
        except ValueError:
            host_is_private = False
        if hostname not in allowed_hosts and not host_is_private:
            return JSONResponse({'error': 'Nome de servidor não autorizado.', 'code': 'INVALID_HOST'}, status_code=403)
        if remote and request.url.path.startswith('/api/') and request.url.path != '/api/auth' and not token_valid(request):
            return JSONResponse({'error': 'Acesso remoto exige autenticação do restaurante.', 'code': 'AUTH_REQUIRED'}, status_code=401)
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            origin = request.headers.get('origin')
            if origin and origin != str(request.base_url).rstrip('/'):
                return JSONResponse({'error': 'Origem não autorizada.', 'code': 'INVALID_ORIGIN'}, status_code=403)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'same-origin'
        if request.url.path.startswith('/api/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.get('/acesso')
    async def access_form():
        return HTMLResponse('''<!doctype html><html lang="pt-BR"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Acesso · Mesa IA</title><style>body{background:#faf7f2;color:#292622;font:18px system-ui;max-width:420px;margin:10vh auto;padding:24px}input,button{font:inherit;padding:14px;border:1px solid #ddd;border-radius:12px;box-sizing:border-box;width:100%;margin:8px 0}button{background:#e45d35;color:white;border:0}</style><h1>Brasa · Mesa IA</h1><p>Informe o token de acesso definido no servidor do restaurante.</p><form method="post"><input name="token" type="password" autocomplete="current-password" required aria-label="Token de acesso"><button>Entrar</button></form></html>''')

    @app.post('/acesso')
    async def access_login(request: Request):
        # Form simples sem dependência python-multipart.
        from urllib.parse import parse_qs
        if int(request.headers.get('content-length', '0') or '0') > 4096:
            return JSONResponse({'error': 'Solicitação inválida.'}, status_code=400)
        form = parse_qs((await request.body()).decode('utf-8', errors='replace'))
        expected, supplied = os.getenv('ADMIN_TOKEN', ''), form.get('token', [''])[0]
        if not expected or not hmac.compare_digest(expected, supplied):
            return HTMLResponse('<p>Acesso não autorizado. <a href="/acesso">Tentar novamente</a></p>', status_code=401)
        response = RedirectResponse('/', status_code=303)
        response.set_cookie('mesa_admin', supplied, httponly=True, samesite='strict', max_age=8 * 3600, secure=request.url.scheme == 'https')
        return response

    async def body(request):
        data = await request.body()
        if len(data) > 32768:
            raise APIError(413, 'Solicitação muito grande.')
        try:
            value = json.loads(data or b'{}')
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except ValueError:
            raise APIError(400, 'Envie um objeto JSON válido.')

    @app.post('/api/auth')
    async def api_login(request: Request):
        data = await body(request)
        expected, supplied = os.getenv('ADMIN_TOKEN', ''), data.get('token', '')
        if not isinstance(supplied, str) or not expected or not hmac.compare_digest(expected, supplied):
            raise APIError(401, 'Token de acesso inválido.', 'AUTH_REQUIRED')
        response = JSONResponse({'ok': True})
        response.set_cookie('mesa_admin', supplied, httponly=True, samesite='strict', max_age=8 * 3600, secure=request.url.scheme == 'https')
        return response

    @app.get('/api/bootstrap')
    async def bootstrap():
        return {'products': store.products(), 'settings': store.settings(),
                'voice': {'configured': bool(os.getenv('OPENAI_API_KEY', '').strip()), 'model': os.getenv('OPENAI_REALTIME_MODEL', 'gpt-realtime')},
                'hardware': {'available': hardware.button is not None, 'gpio_pin': hardware.pin}, 'deployment': 'raspberry'}

    @app.post('/api/sessions')
    async def new_session(request: Request):
        data = await body(request)
        return store.new_session(data.get('table'))

    @app.get('/api/sessions/{session_id}')
    async def get_session(session_id: str):
        return store.session(session_id)

    @app.get('/api/sessions/{session_id}/order-status')
    async def get_session_order_status(session_id: str, order_number: Optional[str] = None):
        if order_number is not None and (len(order_number) > 10 or not re.fullmatch(r'[0-9]+', order_number)):
            raise APIError(400, 'Informe um número de pedido inteiro e positivo.', 'INVALID_ORDER_NUMBER')
        return store.order_status(session_id, int(order_number) if order_number is not None else None)

    @app.post('/api/sessions/{session_id}/action')
    async def do_action(session_id: str, request: Request):
        return store.action(session_id, await body(request))

    @app.post('/api/sessions/{session_id}/chat')
    async def chat(session_id: str, request: Request):
        data = await body(request)
        text = clean(data.get('text', ''), 2000)
        if not text:
            raise APIError(400, 'Digite uma mensagem.')
        if data.get('mode', 'demo') == 'openai':
            return await ai_chat(store, session_id, text, data.get('request_id'))
        result = demo_chat(store, session_id, text, data.get('request_id'))
        store.append_history(session_id, text, result['message'])
        return result

    @app.get('/api/orders')
    async def get_orders():
        return store.records('orders')

    @app.patch('/api/orders/{record_id}')
    async def patch_order(record_id: str, request: Request):
        return store.update_record('orders', record_id, (await body(request)).get('status'))

    @app.get('/api/calls')
    async def get_calls():
        return store.records('calls')

    @app.post('/api/calls')
    async def post_call(request: Request):
        data = await body(request)
        return store.action(data.get('session_id', ''), {'action': 'call_waiter', 'reason': data.get('reason', ''), 'request_id': data.get('request_id')})['call']

    @app.patch('/api/calls/{record_id}')
    async def patch_call(record_id: str, request: Request):
        return store.update_record('calls', record_id, (await body(request)).get('status'))

    @app.patch('/api/products/{product_id}')
    async def patch_product(product_id: str, request: Request):
        return store.update_product(product_id, await body(request))

    @app.patch('/api/settings')
    async def patch_settings(request: Request):
        return store.update_settings(await body(request))

    @app.post('/api/voice/token')
    async def voice_token(request: Request):
        key = os.getenv('OPENAI_API_KEY', '').strip()
        if not key:
            raise APIError(503, 'Configure a chave OpenAI no servidor para ativar a conversa por voz.', 'AI_NOT_CONFIGURED')
        data = await body(request)
        session = store.session(data.get('session_id', ''))
        bucket_key = session['id']
        ticks = [v for v in token_buckets.get(bucket_key, []) if time.monotonic() - v < 60]
        if len(ticks) >= 5:
            raise APIError(429, 'Aguarde alguns instantes antes de reiniciar a conversa.', 'RATE_LIMITED')
        ticks.append(time.monotonic())
        token_buckets[bucket_key] = ticks
        response = await openai_post('realtime/client_secrets', {
            'expires_after': {'anchor': 'created_at', 'seconds': 60},
            'session': {'type': 'realtime', 'model': os.getenv('OPENAI_REALTIME_MODEL', 'gpt-realtime'),
                'instructions': instructions(store, session), 'output_modalities': ['audio'],
                'audio': {'input': {'noise_reduction': {'type': PERSONALITY.get('transcription', {}).get('noise_reduction', 'near_field')},
                    'transcription': transcription_config(store.products(), store.settings()['assistant_name']),
                    'turn_detection': {'type': 'server_vad',
                        'threshold': PERSONALITY.get('transcription', {}).get('vad_threshold', 0.55),
                        'prefix_padding_ms': PERSONALITY.get('transcription', {}).get('prefix_padding_ms', 400),
                        'silence_duration_ms': PERSONALITY.get('transcription', {}).get('silence_duration_ms', 1000),
                        'create_response': True, 'interrupt_response': True}},
                    'output': {'voice': os.getenv('OPENAI_VOICE', 'marin')}},
                'tools': tool_definitions(realtime=True), 'tool_choice': 'auto', 'max_output_tokens': 800}}, key)
        value = response.get('value')
        if not isinstance(value, str) or not value:
            raise APIError(502, 'Não foi possível iniciar uma sessão de voz.', 'AI_UPSTREAM_ERROR')
        return {'value': value, 'expires_at': response.get('expires_at')}

    @app.websocket('/api/hardware/events')
    async def hardware_events(websocket: WebSocket):
        host = websocket.client.host if websocket.client else ''
        origin = websocket.headers.get('origin', '')
        # A ponte física é acessível somente pelo navegador local e origem da própria página.
        from urllib.parse import urlparse
        if not is_local(host) or (origin and urlparse(origin).hostname not in ('localhost', '127.0.0.1', '::1')):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        hardware.clients.add(websocket)
        try:
            while True:
                await websocket.receive_text()
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            hardware.clients.discard(websocket)

    @app.get('/{path:path}')
    async def static(path: str):
        if path.startswith('api/'):
            raise APIError(404, 'Endpoint não encontrado.', 'NOT_FOUND')
        target = (web / path).resolve()
        if target.is_relative_to(web.resolve()) and target.is_file():
            return FileResponse(target)
        index = web / 'index.html'
        if index.is_file() and not Path(path).suffix:
            return FileResponse(index)
        if not web.exists():
            return HTMLResponse('<h1>Mesa IA</h1><p>A interface ainda não foi empacotada nesta instalação. Consulte README_PORTUGUES.md.</p>', status_code=503)
        raise APIError(404, 'Arquivo não encontrado.', 'NOT_FOUND')

    return app


# A aplicação é criada pela factory somente na execução; testes usam banco temporário.
if __name__ == '__main__':
    import uvicorn
    bind = os.getenv('MESA_BIND', '127.0.0.1')
    if bind not in ('127.0.0.1', '::1', 'localhost') and not os.getenv('ADMIN_TOKEN', '').strip():
        raise SystemExit('Defina ADMIN_TOKEN antes de habilitar acesso de rede (MESA_BIND).')
    uvicorn.run(create_app(), host=bind, port=int(os.getenv('MESA_PORT', '8080')), access_log=False)
