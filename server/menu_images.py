"""Serve the restaurant's own menu photos from its persistent data volume."""
import os
import re
import stat

from fastapi import HTTPException, Request, Response

MAX_PHOTO_BYTES = 4 * 1024 * 1024
PHOTO_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,99}\.(jpg|jpeg|png|webp)\Z')
MIME = {'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'png': 'image/png', 'webp': 'image/webp'}


def read_photo(directory, name):
    match = PHOTO_NAME.fullmatch(name)
    if not match:
        raise ValueError()
    extension = match[1]
    folder = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        with os.fdopen(fd, 'rb') as source:
            meta = os.fstat(source.fileno())
            if not stat.S_ISREG(meta.st_mode) or not 0 < meta.st_size <= MAX_PHOTO_BYTES:
                raise ValueError()
            image = source.read(MAX_PHOTO_BYTES + 1)
    finally:
        os.close(folder)
    if len(image) > MAX_PHOTO_BYTES:
        raise ValueError()
    if extension == 'webp':
        valid = image.startswith(b'RIFF') and image[8:12] == b'WEBP'
    elif extension == 'png':
        valid = image.startswith(b'\x89PNG\r\n\x1a\n')
    else:
        valid = image.startswith(b'\xff\xd8\xff')
    if not valid:
        raise ValueError()
    return image, MIME[extension]


def register(app, directory, principal):
    @app.get('/menu-images/{name}')
    def menu_photo(name: str, request: Request):
        if not principal(request):
            raise HTTPException(401)
        try:
            data, mime = read_photo(directory, name)
        except (OSError, ValueError):
            raise HTTPException(404) from None
        return Response(data, media_type=mime, headers={'Cache-Control': 'private, no-store'})
