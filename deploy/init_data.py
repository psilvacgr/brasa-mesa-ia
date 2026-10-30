"""Initialize named-volume directories before the first non-root application run."""
import os
from pathlib import Path

if os.geteuid() != 0:
    raise SystemExit('Execute this one-time command as container user 0:0.')
root = Path('/data')
for directory in (root, root / 'backups'):
    directory.mkdir(parents=True, exist_ok=True)
    os.chown(directory, 10001, 10001)
    directory.chmod(0o700)
print('Data directories ready for the application user.')
