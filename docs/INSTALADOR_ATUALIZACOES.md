# Instalação e atualizações do Brasa · Mesa IA

Este procedimento instala a versão Linux independente e seu cliente Raspberry. O Site hospedado no ChatGPT continua disponível durante a homologação; não há desativação nem sincronização automática de bancos entre os dois ambientes.

## O que fica em cada equipamento

| Local | Responsabilidade |
| --- | --- |
| GitHub privado `psilvacgr/brasa-mesa-ia`, branch `main` | Código, documentação e definições de instalação, sem dados de produção ou credenciais. |
| Servidor Linux | Aplicação, login administrativo, banco persistente, OpenAI, Docker, HTTPS e uma chave GitHub exclusiva de leitura. |
| Raspberry | Interface local, microfone, áudio, botão GPIO, proxy e atualizador. Não faz clone do GitHub. |

No servidor, a configuração usada pelo gerenciador fica em `/etc/brasa-mesa-ia/server.env`, com permissão `0600`. A chave privada GitHub também fica nessa pasta protegida. Código e estado de implantação ficam em `/opt/brasa-mesa-ia`; o banco permanece no volume Docker do projeto, fora das versões de código. Configurações e snapshots são preservados em caminhos administrativos, sem entrar no Git.

O pacote distribuído ao Raspberry não contém chave OpenAI, senha de administrador, banco, `.env` real nem credencial GitHub. Depois do pareamento, a credencial revogável daquele dispositivo fica em `~/.config/brasa-mesa-ia/device.json`, com permissão `0600`, fora das versões instaladas e do navegador.

## 1. Instalar pelo Windows

O destino padrão é o usuário SSH `operador`, porta `22`, no servidor `192.0.2.10`. O site será acessado por **`https://192.0.2.10:8443`**.

1. Extraia o ZIP do instalador em uma pasta local. Esse ZIP contém o bootstrap de `installer/` e a documentação; o código da aplicação será obtido do repositório privado.
2. Abra `installer/instalar-brasa.cmd` com dois cliques.
3. Confira a identidade do servidor na conexão SSH. Digite a senha SSH e a senha de `sudo` somente no terminal, quando solicitadas.
4. Se a autorização inicial do GitHub ainda não existir, siga o cadastro da chave pública descrito abaixo e execute o mesmo arquivo novamente.
5. Na configuração inicial, a chave OpenAI pode ser informada sem aparecer no terminal, ou deixada em branco para configurar depois. Se não houver administrador no banco, o instalador solicita a senha da conta `admin`, com no mínimo 12 caracteres. Uma conta já existente é preservada.

O `.cmd` chama o PowerShell com `-ExecutionPolicy Bypass` somente no processo deste instalador; a política persistente do Windows não é alterada. Ele envia o bootstrap por `scp` e abre uma sessão SSH interativa. Senhas e chaves privadas não são passadas como argumentos. É necessário ter os comandos OpenSSH `ssh.exe` e `scp.exe` disponíveis no Windows.

Para mudar os parâmetros SSH, abra o PowerShell na pasta `installer` e execute:

```powershell
.\instalar-brasa.ps1 -ServerAddress 192.0.2.10 -SshUser operador -SshPort 22
```

O servidor precisa executar **Ubuntu 22.04 ou mais recente**, Python 3.10+, `systemd` e Docker com Compose. O bootstrap do Windows permite instalar dependências ausentes. Um Docker existente é mantido; conflitos de runtime, daemon ou portas interrompem a operação para ajuste manual.

### Autorizar o GitHub uma vez

O servidor cria uma chave SSH exclusiva e mostra **somente sua parte pública**. A primeira execução pode terminar com código `3`, indicando que falta concluir essa autorização.

1. Abra `https://github.com/psilvacgr/brasa-mesa-ia/settings/keys`.
2. Use **Add deploy key**, informe um nome como `Brasa Linux` e cole a chave pública exibida no terminal.
3. Deixe **Allow write access desmarcado**. O servidor precisa somente ler esse repositório.
4. Execute novamente `instalar-brasa.cmd`.

Para mostrar a mesma chave pública depois, no servidor:

```bash
sudo brasa github-key
```

Não copie a chave privada, senha SSH ou chave OpenAI para o chat, para o repositório ou para o Raspberry. A autenticação SSH do GitHub mantém a verificação da chave oficial de host; não há desativação dessa verificação para contornar falhas de rede ou acesso.

## 2. Adoção da instalação existente e HTTPS

Por padrão, o instalador procura `/home/operador/apps/brasa-mesa-ia`. Quando essa instalação existe, importa sua configuração e identifica o volume de dados do projeto Docker `brasa-mesa-ia`. A pasta de origem não é apagada, limpa nem sobrescrita por um `git reset`.

A execução direta no Linux permite indicar a origem explicitamente:

```bash
sudo bash installer/install.sh --adopt /home/operador/apps/brasa-mesa-ia
```

Para permitir a instalação de dependências ausentes:

```bash
sudo bash installer/install.sh --install-dependencies --adopt /home/operador/apps/brasa-mesa-ia
```

Uma adoção com caminho de banco diferente, backend exposto fora do loopback, volume não identificado ou outros serviços Compose além dos esperados é interrompida. O instalador não remove outros serviços para liberar portas.

As portas TCP **80 e 8443** precisam estar disponíveis no host e liberadas no firewall/NAT. A porta 80 atende aos desafios de emissão e renovação do certificado; a aplicação atende em HTTPS pela 8443. O proxy Caddy solicita um certificado público válido para o IP. Não há fallback para certificado autossinado nem opção de ignorar validação TLS.

O instalador só habilita o timer do servidor depois de confirmar aplicação saudável e acesso HTTPS válido. Se a emissão ainda não tiver sido confirmada, confira os registros e o acesso às portas e retome pelo gerenciador; não é necessário desabilitar o Site do ChatGPT.

## 3. Como as atualizações funcionam

| Componente | Origem da atualização | Janela diária |
| --- | --- | --- |
| Servidor Linux | Repositório privado, `main`, por chave SSH somente de leitura | 04h de `America/Cuiaba`, com até 15 minutos de variação. |
| Raspberry | Servidor HTTPS já pareado, usando a credencial limitada do dispositivo | 05h de `America/Cuiaba`, com até 5 minutos de variação. |

Os timers usam `Persistent=false`: uma verificação perdida enquanto o equipamento estava desligado não é executada automaticamente fora da próxima janela. Uma tentativa adiada por atendimento em andamento também não força a interrupção mais tarde; é possível tentar manualmente quando o equipamento estiver livre.

No servidor, o gerenciador valida o commit completo e aceita somente avanço em linha reta a partir da revisão confiável. Um histórico reescrito ou checkout isolado alterado bloqueia a atualização, sem apagar arquivos locais. Publicar na `main` não faz uma implantação imediata: o timer ou o comando manual inicia o processo.

A imagem candidata é construída antes da troca, mantendo a versão atual atendendo durante a preparação. Para ativar uma nova versão, o gerenciador verifica a disponibilidade novamente, fecha o proxy e para a aplicação do projeto, gera um snapshot consistente do banco e inicia a candidata. Somente depois das verificações de saúde e banco o tráfego é reaberto e o HTTPS é conferido.

O controle de disponibilidade considera pedidos ainda não entregues, chamados ainda não concluídos e uma janela de pelo menos **10 minutos sem atividade real de atendimento**. Voz ativa, digitação e ações na interface mantêm os sinais de atividade. Consultas automáticas de status, bootstrap e atualização não mantêm o sistema ocupado. Rastreamento ausente ou inválido bloqueia a atualização automática.

Falha antes da abertura do tráfego permite recuperar a geração e o snapshot preservados. **Depois que o proxy foi aberto, uma falha de verificação HTTPS não restaura um banco antigo**: o código e o banco atuais são mantidos, e o gerenciador informa a pendência para retomada. Essa separação evita apagar pedidos que possam ter chegado após a abertura.

O Raspberry consulta apenas `/api/client-update/manifest` e `/api/client-update/package` na origem HTTPS pareada. O manifesto informa revisão, SHA256 e tamanho; não manda buscar outro endereço. O cliente valida certificado, checksum, limites e caminhos do ZIP, prepara a versão e as dependências fora da versão ativa, verifica novamente a quietude e reinicia o serviço. Se a nova revisão não responder à verificação local, reativa a versão anterior. Pareamento e configuração privada permanecem fora dessa troca.

## 4. Operar o servidor

Execute no terminal SSH:

```bash
sudo brasa status
sudo brasa update
sudo brasa auto-update off
sudo brasa auto-update on
sudo brasa rollback
```

- `status` mostra revisão instalada, revisão anterior, timer e prontidão para atualização, sem imprimir credenciais.
- `update` busca e aplica uma nova revisão quando a janela de manutenção estiver disponível.
- `rollback` troca o **código** pela geração anterior, preservando o banco atual. Não é uma restauração de histórico de pedidos. Depois do rollback, o timer é pausado para não reaplicar a `main` na madrugada seguinte; use `auto-update on` quando decidir voltar ao fluxo normal.
- `--allow-busy`, disponível nos comandos manuais de instalação, atualização e rollback do gerenciador, permite uma interrupção planejada. Não é usado pelo timer. Combine a parada com a operação do restaurante antes de utilizá-lo.

Para conferir agendamento e registros:

```bash
systemctl list-timers brasa-mesa-update.timer
sudo journalctl -u brasa-mesa-update.service -n 80
```

Se uma execução foi interrompida, comece por `sudo brasa status`. O gerenciador mantém um registro durável da transição e tenta recuperar uma operação incompleta antes de continuar. Não remova volumes, snapshots ou arquivos de estado como forma de desbloquear uma atualização.

### Configurar a OpenAI depois

No servidor já instalado, reserve uma janela de manutenção, pause o timer e edite somente o arquivo protegido:

```bash
sudo brasa auto-update off
sudoedit /etc/brasa-mesa-ia/server.env
```

Preencha `OPENAI_API_KEY` nesse editor. Não use comandos que mostrem o arquivo completo, não publique essa alteração no GitHub e não edite o `.env` antigo da pasta de origem esperando alterar a instalação gerenciada.

O comando manual `sudo brasa update` detecta a configuração editada e pode recriar a aplicação mesmo quando o código já está na mesma revisão, respeitando o controle de disponibilidade. Quando o código não mudou, o timer não aplica sozinho uma edição local de configuração; use a atualização manual. Depois de conferir login, voz e funcionamento do sistema, reative com `sudo brasa auto-update on`. Não existe um comando `brasa configure` nem uma opção `--force` neste gerenciador.

## 5. Instalar e operar o Raspberry

Use o ZIP atualizado **do cliente**, que contém `install-managed.sh`, `updater.py` e a interface compilada. O ZIP de bootstrap do servidor não é o instalador do totem. O pacote do cliente também pode ser obtido em `/api/client-update/package` no site Linux, após login administrativo.

No Raspberry Pi OS com sessão gráfica, Python 3.10+, suporte a `venv`, Chromium e `systemd --user`, extraia o pacote e execute como o **usuário da sessão gráfica**, sem `sudo`:

```bash
bash install-managed.sh
~/.local/bin/brasa-cliente pair --server https://192.0.2.10:8443
```

No site Linux, entre em **Configurações → Totens do restaurante** e crie o código temporário com o nome do equipamento e sua mesa. O comando de pareamento solicita esse código sem exibi-lo. Alternativamente, `bash install-managed.sh --server https://192.0.2.10:8443` já solicita o pareamento durante a primeira instalação.

O serviço local abre somente em `127.0.0.1:8080`. No Chromium desse Raspberry, abra `http://localhost:8080/?kiosk=1`, autorize o microfone e confira saída de áudio e botão. A mesa é fixada pelo servidor no pareamento. O início automático do Chromium é separado: configure o `kiosk.sh` da versão `~/.local/share/brasa-mesa-ia/current/` no autostart da sessão gráfica.

As versões ficam em `~/.local/share/brasa-mesa-ia/releases/`, com o link `current`. O comando instalado fica em `~/.local/bin/brasa-cliente`; use o caminho completo se essa pasta ainda não estiver no `PATH`.

```bash
~/.local/bin/brasa-cliente status
~/.local/bin/brasa-cliente update --check-only
~/.local/bin/brasa-cliente update
~/.local/bin/brasa-cliente auto-update off
~/.local/bin/brasa-cliente auto-update on
systemctl --user list-timers brasa-mesa-cliente-update.timer
journalctl --user -u brasa-mesa-cliente-update.service -n 60
```

`--check-only` também respeita a quietude: um totem em uso pode adiar até a consulta de atualização. Para uma parada manual combinada, existe `brasa-cliente update --allow-busy`. Não há comando manual de rollback no cliente; a reversão descrita acima ocorre automaticamente se a ativação de uma atualização falhar.

Os serviços e o timer são do usuário. Precisam do gerenciador `systemd --user` ativo no horário programado; o instalador não habilita *lingering*, login automático do Linux ou abertura automática do navegador. Em um totem, configure e valide a sessão gráfica conforme a política do equipamento. Sem sessão/gerenciador de usuário ativo, não conte com atualização naquele horário.

Se um dispositivo foi revogado, gere um novo código administrativo e pareie novamente:

```bash
~/.local/bin/brasa-cliente pair --server https://192.0.2.10:8443 --replace
```

O serviço é reiniciado após o novo pareamento. Não substitua o arquivo privado por uma cópia de outro totem.

## Verificação e limites

O projeto inclui testes automatizados dos contratos de autenticação, isolamento por mesa, integridade dos pacotes, disponibilidade e recuperação. A construção de uma imagem não substitui a homologação funcional do atendimento; não há uma esteira de CI configurada por este procedimento.

Docker, `systemd`, emissão pública do certificado, conexão SSH do Windows e áudio/GPIO do Raspberry precisam ser verificados nos equipamentos reais. Os testes deste ambiente não constituem comprovação de implantação nesse servidor. Mantenha o Site do ChatGPT até concluir os testes de login, pedido, cozinha, chamado humano, voz e atualização no Linux e no totem.
