# Windows PowerShell 5.1+. Run this file after extracting the installer ZIP.
[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'High')]
param(
    [Parameter(Mandatory = $true)][string]$ServerAddress,
    [Parameter(Mandatory = $true)][string]$SshUser,
    [ValidateRange(1, 65535)][int]$SshPort = 22
)

$ErrorActionPreference = 'Stop'
$parsedAddress = $null
if (-not [System.Net.IPAddress]::TryParse($ServerAddress, [ref]$parsedAddress) -or
    $parsedAddress.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetwork -or
    $parsedAddress.ToString() -cne $ServerAddress) {
    throw 'Informe o IPv4 do servidor em -ServerAddress.'
}
$ServerAddress = $parsedAddress.ToString()
if ($SshUser -cnotmatch '^[a-z_][a-z0-9_-]*$') {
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
$remoteHome = if ($SshUser -eq 'root') { '/root' } else { '/home/' + $SshUser }
$remoteArchive = $remoteHome + '/brasa_instalador_github.zip'
$remoteFolder = $remoteHome + '/brasa-instalador-github'
$adoptPath = $remoteHome + '/apps/brasa-mesa-ia'
$target = $SshUser + '@' + $ServerAddress
if (-not $PSCmdlet.ShouldProcess("$target (porta $SshPort)", 'Enviar o pacote e executar o instalador')) {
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

    # Values interpolated below are IPv4, a validated username and fixed paths.
    # No password, token or API key is passed as an argument or environment value.
    $remoteCommand = @"
set -eu
umask 077
mkdir -p $remoteFolder
python3 -m zipfile -e $remoteArchive $remoteFolder
cd $remoteFolder
if [ -f $adoptPath/compose.yaml ]; then
    exec sudo bash installer/install.sh --install-dependencies --adopt $adoptPath --public-url https://${ServerAddress}:8443
else
    exec sudo bash installer/install.sh --install-dependencies --public-url https://${ServerAddress}:8443
fi
"@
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
