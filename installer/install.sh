#!/usr/bin/env bash
# Install the local Brasa manager; deployment is handled by manager.py.
# No environment file is sourced, and existing Docker installations are kept.
set -Eeuo pipefail
umask 077
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
unset PYTHONPATH PYTHONHOME
export PYTHONNOUSERSITE=1

usage() {
    cat <<'EOF'
Uso: sudo bash installer/install.sh [opções]

  --adopt CAMINHO             Adota os dados da instalação existente na pasta indicada.
  --public-url ORIGEM         Origem HTTPS desta instalação, obrigatória.
  --restaurant-profile JSON  Importa o perfil indicado somente na configuração inicial.
  --install-dependencies     Instala dependências ausentes; Docker existente é mantido.
  -h, --help                 Mostra esta ajuda.

Sem --adopt, inicia uma instalação nova a partir do modelo da versão assinada. A instalação requer Ubuntu
22.04 ou mais recente, root e um daemon Docker local. O gerenciador solicita
somente no terminal as credenciais necessárias à configuração inicial.
EOF
}

fail() {
    printf 'Erro: %s\n' "$*" >&2
    exit 1
}

source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
adopt_path=''
public_url=''
restaurant_profile=''
install_dependencies=false

while (($#)); do
    case "$1" in
        --adopt)
            (($# >= 2)) && [[ -n "$2" ]] || fail '--adopt exige um caminho.'
            adopt_path="$2"
            shift 2
            ;;
        --public-url)
            (($# >= 2)) && [[ -n "$2" ]] || fail '--public-url exige uma origem HTTPS.'
            public_url="$2"
            shift 2
            ;;
        --restaurant-profile)
            (($# >= 2)) && [[ -n "$2" ]] || fail '--restaurant-profile exige um arquivo JSON local.'
            restaurant_profile="$2"
            shift 2
            ;;
        --install-dependencies)
            install_dependencies=true
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *) fail "Opção desconhecida: $1. Use --help." ;;
    esac
done

[[ -n "$public_url" ]] || fail 'Informe a origem HTTPS deste servidor com --public-url.'
if [[ -n "$restaurant_profile" ]]; then
    [[ -f "$restaurant_profile" && ! -L "$restaurant_profile" ]] || fail 'Informe um perfil JSON regular, sem link simbólico.'
fi
[[ "$(id -u)" == 0 ]] || fail 'Execute este instalador com sudo ou em um terminal root.'
[[ -f /etc/os-release ]] || fail 'Não foi possível identificar a distribuição Linux.'

# /etc/os-release is parsed as data, without shell evaluation.
os_id=''
os_version=''
os_codename=''
while IFS='=' read -r name value; do
    value="${value#\"}"
    value="${value%\"}"
    case "$name" in
        ID) os_id="$value" ;;
        VERSION_ID) os_version="$value" ;;
        VERSION_CODENAME) os_codename="$value" ;;
    esac
done < /etc/os-release
[[ "$os_id" == ubuntu ]] || fail 'Instalação automática disponível somente para Ubuntu.'
[[ "$os_version" =~ ^([0-9]+)\.[0-9]+$ ]] || fail 'Versão do Ubuntu não reconhecida.'
(( BASH_REMATCH[1] >= 22 )) || fail 'É necessário Ubuntu 22.04 ou mais recente.'
[[ "$os_codename" =~ ^[a-z]+$ ]] || fail 'Codinome do Ubuntu não reconhecido.'

if [[ -x /usr/bin/python3 ]]; then
    /usr/bin/python3 -IB "$source_dir/manager.py" check-origin "$public_url" || fail 'Origem HTTPS inválida.'
fi
if [[ -n "$adopt_path" && ! -d "$adopt_path" ]]; then
    fail 'Informe uma pasta existente em --adopt.'
fi

for filename in manager.py db_tasks.py; do
    [[ -f "$source_dir/$filename" && ! -L "$source_dir/$filename" ]] || \
        fail "Pacote de instalação incompleto: installer/$filename."
done
for filename in brasa-mesa-update.service brasa-mesa-update.timer; do
    [[ -f "$source_dir/systemd/$filename" && ! -L "$source_dir/systemd/$filename" ]] || \
        fail "Pacote de instalação incompleto: installer/systemd/$filename."
done

missing_dependencies=()
for command_name in git ssh ssh-keygen curl flock; do
    command -v "$command_name" >/dev/null 2>&1 || missing_dependencies+=("$command_name")
done
[[ -x /usr/bin/python3 ]] || missing_dependencies+=(python3)
if ((${#missing_dependencies[@]})) && ! "$install_dependencies"; then
    fail 'Faltam dependências. Reexecute com --install-dependencies para permitir a instalação.'
fi
if ! command -v docker >/dev/null 2>&1 && ! "$install_dependencies"; then
    fail 'Docker não encontrado. Instale-o ou reexecute com --install-dependencies.'
fi

if "$install_dependencies" && ((${#missing_dependencies[@]})); then
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates curl git openssh-client python3 util-linux
fi

if ! command -v docker >/dev/null 2>&1; then
    # This path is only for a fresh host. Never remove an existing runtime.
    for package in docker.io docker-ce docker-ce-cli podman-docker containerd containerd.io runc; do
        if [[ "$(dpkg-query -W -f='${Status}' "$package" 2>/dev/null || true)" == 'install ok installed' ]]; then
            fail 'Existe um runtime de contêiner instalado. Ajuste o Docker manualmente; nenhum pacote foi removido.'
        fi
    done
    [[ ! -e /etc/apt/sources.list.d/brasa-docker.sources && ! -L /etc/apt/sources.list.d/brasa-docker.sources ]] || \
        fail 'Já existe brasa-docker.sources. Verifique a configuração APT antes de continuar.'
    [[ ! -e /etc/apt/keyrings/brasa-docker.asc && ! -L /etc/apt/keyrings/brasa-docker.asc ]] || \
        fail 'Já existe brasa-docker.asc. Verifique a configuração APT antes de continuar.'
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ca-certificates curl
    install -d -o 0 -g 0 -m 0755 /etc/apt/keyrings
    docker_key_temp="$(mktemp /etc/apt/keyrings/.brasa-docker.XXXXXX)"
    trap '[[ -z "${docker_key_temp:-}" ]] || rm -f -- "$docker_key_temp"' EXIT
    curl --fail --show-error --silent --location --proto '=https' --tlsv1.2 \
        https://download.docker.com/linux/ubuntu/gpg -o "$docker_key_temp"
    install -o 0 -g 0 -m 0644 "$docker_key_temp" /etc/apt/keyrings/brasa-docker.asc
    rm -f -- "$docker_key_temp"
    docker_key_temp=''
    architecture="$(dpkg --print-architecture)"
    [[ "$architecture" =~ ^[a-z0-9]+$ ]] || fail 'Arquitetura APT não reconhecida.'
    cat > /etc/apt/sources.list.d/brasa-docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $os_codename
Components: stable
Architectures: $architecture
Signed-By: /etc/apt/keyrings/brasa-docker.asc
EOF
    chmod 0644 /etc/apt/sources.list.d/brasa-docker.sources
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi

/usr/bin/python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' || \
    fail 'É necessário Python 3.10 ou mais recente.'
/usr/bin/python3 -IB "$source_dir/manager.py" check-origin "$public_url" || fail 'Origem HTTPS inválida.'
install_args=(--public-url "$public_url")
if [[ -n "$adopt_path" ]]; then
    install_args+=(--adopt "$adopt_path")
fi
docker --host unix:///var/run/docker.sock compose version >/dev/null 2>&1 || \
    fail 'Docker Compose não está disponível. O Docker existente não foi substituído; ajuste o plugin Compose manualmente.'
docker --host unix:///var/run/docker.sock info >/dev/null 2>&1 || \
    fail 'O daemon Docker local não está acessível. Verifique o serviço Docker antes de continuar.'
command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]] || \
    fail 'O servidor precisa estar executando systemd para instalar o timer de atualização.'

# Use the same lock as the manager while replacing its installed files.
[[ ! -L /run/lock/brasa-mesa-ia.lock ]] || fail 'O arquivo de trava não pode ser um link simbólico.'
exec 9>/run/lock/brasa-mesa-ia.lock
flock -n 9 || fail 'Outro processo de instalação ou atualização do Brasa está em andamento.'

# Refuse an unrequested adoption before replacing even the installed manager.
# The manager checks again under its own lock before making deployment changes.
/usr/bin/python3 -IB "$source_dir/manager.py" check-install "${install_args[@]}"

for directory in /opt/brasa-mesa-ia /opt/brasa-mesa-ia/installer /opt/brasa-mesa-ia/installer/systemd; do
    [[ ! -L "$directory" ]] || fail "O diretório de instalação não pode ser um link: $directory"
    install -d -o 0 -g 0 -m 0755 "$directory"
done

install_file() {
    local source_path="$1" target_path="$2" mode="$3"
    local temporary_path
    [[ ! -L "$target_path" ]] || fail "O destino não pode ser um link: $target_path"
    temporary_path="$(mktemp "${target_path}.new.XXXXXX")"
    if ! install -o 0 -g 0 -m "$mode" -- "$source_path" "$temporary_path"; then
        rm -f -- "$temporary_path"
        fail "Não foi possível preparar o arquivo de instalação: $target_path"
    fi
    if ! mv -fT -- "$temporary_path" "$target_path"; then
        rm -f -- "$temporary_path"
        fail "Não foi possível instalar o arquivo: $target_path"
    fi
}

for filename in manager.py db_tasks.py; do
    install_file "$source_dir/$filename" "/opt/brasa-mesa-ia/installer/$filename" 0644
done
install_file "$source_dir/install.sh" /opt/brasa-mesa-ia/installer/install.sh 0644
for filename in brasa-mesa-update.service brasa-mesa-update.timer; do
    install_file "$source_dir/systemd/$filename" "/opt/brasa-mesa-ia/installer/systemd/$filename" 0644
    [[ ! -L "/etc/systemd/system/$filename" ]] || fail 'A unidade systemd instalada não pode ser um link simbólico.'
    # Keep a previously configured maintenance window during reinstalls.
    if [[ "$filename" != brasa-mesa-update.timer || ! -f "/etc/systemd/system/$filename" ]]; then
        install_file "$source_dir/systemd/$filename" "/etc/systemd/system/$filename" 0644
    fi
done

[[ ! -L /usr/local/bin/brasa ]] || fail '/usr/local/bin/brasa não pode ser um link simbólico.'
wrapper_temp="$(mktemp /opt/brasa-mesa-ia/installer/.brasa-wrapper.XXXXXX)"
cat > "$wrapper_temp" <<'EOF'
#!/bin/sh
unset PYTHONPATH PYTHONHOME
export PYTHONNOUSERSITE=1
exec /usr/bin/python3 /opt/brasa-mesa-ia/installer/manager.py "$@"
EOF
install_file "$wrapper_temp" /usr/local/bin/brasa 0755
rm -f -- "$wrapper_temp"
systemctl daemon-reload
# Enabling the timer is an explicit manager operation; do not start it here.
flock -u 9
exec 9>&-

printf 'Gerenciador instalado. Iniciando a configuração do Brasa.\n'
if [[ -n "$restaurant_profile" ]]; then
    install_args+=(--restaurant-profile "$restaurant_profile")
fi
exec /usr/local/bin/brasa install "${install_args[@]}"
