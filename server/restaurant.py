"""Validate a restaurant's private JSON profile without external dependencies."""
import argparse
import json
import re
import sys
from pathlib import Path

MAX_PROFILE_BYTES = 2 * 1024 * 1024
SETTINGS_LIMITS = {'restaurant_name': 80, 'assistant_name': 80,
                   'promotion_title': 80, 'promotion_description': 250}
ID = re.compile(r'[a-zA-Z0-9_-]{1,80}')


def fields(data, allowed, required, where):
    if not isinstance(data, dict) or set(data) - allowed or not required <= set(data):
        raise ValueError(f'{where}: campos ausentes ou desconhecidos. Confira o formato do perfil.')


def text(value, limit, where, required=True):
    if not isinstance(value, str) or len(value) > limit or any(ord(ch) < 32 for ch in value):
        raise ValueError(f'{where}: texto inválido ou acima do limite de {limit} caracteres.')
    value = value.strip()
    if required and not value:
        raise ValueError(f'{where}: informe um valor.')
    return value


def identifier(value, where):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError(f'{where}: use de 1 a 80 letras ASCII, números, hífen ou sublinhado.')
    return value


def boolean(value, where):
    if not isinstance(value, bool):
        raise ValueError(f'{where}: informe true ou false.')
    return value


def price(value, where):
    if type(value) is not int or not 1 <= value <= 100000:
        raise ValueError(f'{where}: informe um valor inteiro entre 1 e 100000 centavos.')
    return value


def validate_product(item, index):
    where = f'products[{index}]'
    required = {'id', 'name', 'category', 'price_cents'}
    fields(item, required | {'available', 'description', 'ingredients', 'image', 'badge',
                             'promo_price_cents', 'preparation_options', 'drink_options', 'allow_ingredient_removal', 'aliases'},
           required, where)
    product = {'id': identifier(item['id'], where + '.id'),
               'name': text(item['name'], 100, where + '.name'),
               'category': text(item['category'], 80, where + '.category'),
               'price_cents': price(item['price_cents'], where + '.price_cents'),
               'available': boolean(item.get('available', True), where + '.available'),
               'description': text(item.get('description', ''), 1000, where + '.description', False)}
    if item.get('promo_price_cents') is not None:
        promo = price(item['promo_price_cents'], where + '.promo_price_cents')
        if promo > product['price_cents']:
            raise ValueError(f'{where}: o preço promocional excede o preço normal.')
        product['promo_price_cents'] = promo
    if 'badge' in item:
        product['badge'] = text(item['badge'], 80, where + '.badge', False)
    image = item.get('image', '')
    if not isinstance(image, str) or (image and not re.fullmatch(r'/(?:images|menu-images)/[A-Za-z0-9][A-Za-z0-9_-]{0,99}\.(?:jpg|jpeg|png|webp)', image)):
        raise ValueError(f'{where}.image: use /menu-images/ para uma foto própria, /images/ para foto distribuída ou deixe vazio.')
    product['image'] = image
    aliases = item.get('aliases', [])
    if not isinstance(aliases, list) or len(aliases) > 20:
        raise ValueError(f'{where}.aliases: informe uma lista de até 20 nomes alternativos.')
    product['aliases'] = [text(alias, 100, where + '.aliases') for alias in aliases]
    ingredients = item.get('ingredients', [])
    if not isinstance(ingredients, list) or len(ingredients) > 80:
        raise ValueError(f'{where}.ingredients: informe uma lista de até 80 ingredientes.')
    product['ingredients'] = [text(value, 120, where + '.ingredients') for value in ingredients]
    if len(set(product['ingredients'])) != len(ingredients):
        raise ValueError(f'{where}.ingredients: remova ingredientes duplicados.')
    product['allow_ingredient_removal'] = boolean(item.get('allow_ingredient_removal', bool(ingredients)),
                                                   where + '.allow_ingredient_removal')
    if 'preparation_options' in item and 'drink_options' in item:
        raise ValueError(f'{where}: use apenas um campo de opções de preparo.')
    options_field = 'drink_options' if 'drink_options' in item else 'preparation_options'
    options = item.get(options_field, [])
    if not isinstance(options, list) or len(options) > 24:
        raise ValueError(f'{where}.{options_field}: informe até 24 opções de preparo.')
    product['drink_options'] = []
    for option in options:
        fields(option, {'id', 'label'}, {'id', 'label'}, f'{where}.{options_field}')
        product['drink_options'].append({'id': identifier(option['id'], f'{where}.{options_field}.id'),
                                         'label': text(option['label'], 100, f'{where}.{options_field}.label')})
    if len({option['id'] for option in product['drink_options']}) != len(options):
        raise ValueError(f'{where}.{options_field}: cada opção precisa de um ID distinto.')
    return product


def validate_profile(data):
    fields(data, {'settings', 'products'}, {'settings', 'products'}, 'Perfil')
    settings = data['settings']
    fields(settings, set(SETTINGS_LIMITS), {'restaurant_name'}, 'settings')
    cleaned = {key: text(value, SETTINGS_LIMITS[key], 'settings.' + key, key == 'restaurant_name')
               for key, value in settings.items()}
    products = data['products']
    if not isinstance(products, list) or len(products) > 2000:
        raise ValueError('products: informe uma lista de até 2000 produtos.')
    products = [validate_product(item, index) for index, item in enumerate(products)]
    if len({item['id'] for item in products}) != len(products):
        raise ValueError('products: cada produto precisa de um ID distinto.')
    return {'settings': cleaned, 'products': products}


def read_profile(source):
    if source == '-':
        data = sys.stdin.buffer.read(MAX_PROFILE_BYTES + 1)
    else:
        with Path(source).open('rb') as stream:
            data = stream.read(MAX_PROFILE_BYTES + 1)
    if len(data) > MAX_PROFILE_BYTES:
        raise ValueError('O perfil excede o limite de 2 MiB.')
    return validate_profile(json.loads(data.decode('utf-8-sig')))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Validar o perfil local de um restaurante.')
    parser.add_argument('file', help='Arquivo JSON ou - para entrada padrão')
    args = parser.parse_args()
    try:
        read_profile(args.file)
    except (ValueError, OSError, RecursionError) as error:
        parser.exit(1, f'Perfil inválido: {error}\n')
    print('Perfil válido.')
