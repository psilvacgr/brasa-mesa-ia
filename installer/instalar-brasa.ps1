# Windows PowerShell 5.1+. Run this file after extracting the installer ZIP.
[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'High')]
param(
    [Parameter(Mandatory = $true)][string]$ServerAddress,
    [Parameter(Mandatory = $true)][string]$SshUser,
    [Parameter(Mandatory = $true)][ValidateRange(1, 65535)][int]$SshPort,
    [Parameter(Mandatory = $true)][string]$PublicUrl,
    [string]$RestaurantProfile,
    [string]$AdoptPath
)

$ErrorActionPreference = 'Stop'
$dnsLabel = '[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?'
if ($ServerAddress.Length -gt 253 -or $ServerAddress -cnotmatch ("^" + $dnsLabel + "(?:\." + $dnsLabel + ")*\z")) {
    throw 'Informe o nome DNS ou IPv4 do destino SSH em -ServerAddress.'
}
# Keep every interpolated token safe for the remote shell. HTTPS may have
# a different host/port from SSH. The final origin is checked again on Linux.
if ($PublicUrl -cnotmatch '^https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?/?\z') {
    throw 'Informe a origem HTTPS do restaurante em -PublicUrl, sem caminho ou credenciais.'
}
try { $uri = [Uri]$PublicUrl } catch { throw 'Origem HTTPS invalida.' }
if (-not $uri.IsAbsoluteUri -or $uri.Port -le 0 -or $uri.Port -eq 80) { throw 'Porta HTTPS invalida.' }
$options = "--public-url '$PublicUrl'"
foreach ($entry in @(@{ Name='--restaurant-profile'; Path=$RestaurantProfile }, @{ Name='--adopt'; Path=$AdoptPath })) {
    if ($entry.Path) {
        if (-not $entry.Path.StartsWith('/') -or $entry.Path.Contains("'") -or $entry.Path -match '[\x00-\x1f\x7f]') {
            throw 'Informe um caminho absoluto no servidor, sem aspas simples nem caracteres de controle.'
        }
        $options += " " + $entry.Name + " '" + $entry.Path + "'"
    }
}
if ($SshUser -cnotmatch '^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}\z') {
    throw 'Nome de usuario SSH invalido.'
}
foreach ($tool in @('ssh.exe', 'scp.exe', 'Compress-Archive')) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "Comando necessario nao encontrado: $tool"
    }
}

$sourceFolder = $PSScriptRoot
$temporaryFolder = Join-Path ([System.IO.Path]::GetTempPath()) ('brasa-bootstrap-' + [guid]::NewGuid().ToString('N'))
$stagedInstaller = Join-Path $temporaryFolder 'installer'
$archive = Join-Path $temporaryFolder 'brasa_instalador_github.zip'
# Relative paths resolve in the SSH account's actual home, including LDAP accounts.
$remoteArchive = '.brasa-bootstrap-' + [guid]::NewGuid().ToString('N') + '.zip'
$target = $SshUser + '@' + $ServerAddress
if (-not $PSCmdlet.ShouldProcess("$target (SSH $SshPort, origem $PublicUrl)", 'Enviar o pacote e executar o instalador')) {
    return
}

try {
    New-Item -ItemType Directory -Path $stagedInstaller -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $stagedInstaller 'systemd') -Force | Out-Null
    foreach ($name in @('manager.py', 'db_tasks.py', 'install.sh')) {
        $source = Join-Path $sourceFolder $name
        if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
            throw "Pacote incompleto: $name"
        }
        Copy-Item -LiteralPath $source -Destination (Join-Path $stagedInstaller $name)
    }
    foreach ($name in @('brasa-mesa-update.service', 'brasa-mesa-update.timer')) {
        Copy-Item -LiteralPath (Join-Path $sourceFolder ('systemd\' + $name)) `
            -Destination (Join-Path $stagedInstaller ('systemd\' + $name))
    }
    Compress-Archive -LiteralPath $stagedInstaller -DestinationPath $archive
    Write-Host 'Enviando o instalador para o servidor. Digite a senha SSH no terminal, se solicitada.'
    & scp.exe -P $SshPort -o 'ForwardAgent=no' $archive ($target + ':' + $remoteArchive)
    if ($LASTEXITCODE -ne 0) { throw 'A transferencia SSH falhou; a instalacao nao foi iniciada.' }

    # The fixed script handles only our unique transfer and temporary directory.
    $remoteCommand = @'
set -eu
umask 077
archive="$PWD/__ARCHIVE__"
staging=$(mktemp -d)
trap 'rm -rf -- "$staging"; rm -f -- "$archive"' EXIT
python3 -m zipfile -e "$archive" "$staging"
cd "$staging"
sudo bash installer/install.sh --install-dependencies __OPTIONS__
'@
    $remoteCommand = $remoteCommand.Replace('__ARCHIVE__', $remoteArchive).Replace('__OPTIONS__', $options)
    Write-Host 'Conectando ao servidor escolhido para instalar a versao assinada.'
    & ssh.exe -tt -p $SshPort -o 'ForwardAgent=no' -o 'ClearAllForwardings=yes' `
        $target ($remoteCommand.Replace("`r", ''))
    if ($LASTEXITCODE -ne 0) {
        throw 'A instalacao ainda nao foi concluida. Leia a orientacao do terminal. Para verificar a chave de publicacao, consulte docs/ATUALIZACOES_ASSINADAS.md.'
    }
    Write-Host 'Etapa do instalador concluida. Confira o status e o acesso HTTPS indicados pelo servidor.'
} finally {
    if (Test-Path -LiteralPath $temporaryFolder) {
        Remove-Item -LiteralPath $temporaryFolder -Recurse -Force
    }
}
