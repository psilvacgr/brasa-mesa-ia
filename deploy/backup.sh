#!/usr/bin/env bash
set -euo pipefail
umask 077
brasa_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$brasa_root"
brasa_stamp="$(date -u +%Y%m%dT%H%M%SZ)"
brasa_name="brasa-${brasa_stamp}.sqlite3"
mkdir -p backups
chmod 700 backups
docker compose exec -T app python -m server.manage backup --output "/data/backups/${brasa_name}"
brasa_container="$(docker compose ps -q app)"
if [[ -z "$brasa_container" ]]; then
    echo 'Application container is not running.' >&2
    exit 1
fi
docker cp "${brasa_container}:/data/backups/${brasa_name}" "backups/${brasa_name}"
chmod 600 "backups/${brasa_name}"
printf 'Backup exported: %s\n' "${brasa_root}/backups/${brasa_name}"
