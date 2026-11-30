from fastapi.testclient import TestClient

from server.app import create_app
from server.menu_images import MAX_PHOTO_BYTES


def test_menu_photos_use_restaurant_data_and_require_authentication(tmp_path):
    app = create_app(tmp_path / 'restaurant.sqlite3', public_base_url='http://localhost', development=True)
    directory = tmp_path / 'menu-images'
    directory.mkdir()
    photo = b'\x89PNG\r\n\x1a\n' + b'image'
    (directory / 'cafe.png').write_bytes(photo)
    (directory / 'wrong.png').write_text('not a photo')
    (directory / 'alias.png').symlink_to(directory / 'cafe.png')
    (directory / 'big.png').write_bytes(b'\0' * (MAX_PHOTO_BYTES + 1))
    with TestClient(app, base_url='http://localhost') as client:
        assert client.get('/menu-images/cafe.png').status_code == 401
        code = app.state.auth.create_pair_code('Balcao', 'C1')['code']
        device = client.post('/api/devices/pair', json={'code': code}).json()
        headers = {'Authorization': 'Bearer ' + device['device_token']}
        path = '/menu-images/'
        result = client.get(path + 'cafe.png', headers=headers)
        assert result.status_code == 200 and result.content == photo
        assert result.headers['content-type'] == 'image/png'
        for name in ('alias.png', 'big.png', 'wrong.png', 'unknown.png', 'wrong.txt'):
            assert client.get(path + name, headers=headers).status_code == 404
        app.state.auth.revoke_device(device['device_id'])
        assert client.get(path + 'cafe.png', headers=headers).status_code == 401
