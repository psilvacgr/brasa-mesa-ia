# Instalação e atualizações do Brasa · Mesa IA

O servidor Linux guarda as credenciais, o banco, as configurações e as cópias de recuperação. O Raspberry recebe do servidor uma credencial limitada à sua mesa. O repositório público distribui o código e os exemplos.

## 1. Preparar o instalador

Antes de usar o gerenciador, siga o guia de [versões assinadas e migração](ATUALIZACOES_ASSINADAS.md) para autenticar o instalador inicial e provisionar a chave pública do publicador. O primeiro lançamento assinado precisa estar disponível. O código também pode ser avaliado pela [instalação manual](INSTALACAO_LINUX.md) em uma cópia revisada.

No Windows, abra `installer/instalar-brasa.cmd` na cópia verificada, informe o host, a porta e o usuário SSH do **seu** servidor, além da origem HTTPS pública do restaurante e confira o destino exibido antes de autorizar a transferência. Compare a identidade SSH com a informação fornecida pelo administrador do servidor. O bootstrap usa OpenSSH do Windows e solicita as credenciais no terminal, quando necessário.

No Linux, execute na pasta que contém o instalador verificado. Para iniciar um restaurante novo, informe a origem HTTPS.

```bash
read -r -p 'Origem HTTPS da instalação, com a porta: ' origem
sudo bash installer/install.sh --public-url "$origem"
```

A instalação nova usa o modelo da versão assinada. Um `.env` ou `.env.example` deixado na pasta de onde você executa o comando fica fora da configuração. Se houver configuração, contêineres ou volumes de dados e certificados de um Brasa anterior no servidor, o instalador interrompe a operação. Para adotar a instalação existente, indique a pasta original. No PowerShell, use `-AdoptPath` com o caminho no Linux.

```bash
read -r -p 'Pasta da instalação a adotar: ' pasta
sudo bash installer/install.sh --public-url "$origem" --adopt "$pasta"
```

Para retomar uma instalação interrompida, repita a mesma origem e a mesma opção de adoção. Em uma central já gerenciada, consulte `sudo brasa status` e use `sudo brasa update` para atualizar.

Para cadastrar o cardápio ao instalar, acrescente `--restaurant-profile "$perfil"`, onde `perfil` é o caminho de um JSON privado no Linux. No assistente PowerShell, `-RestaurantProfile` também aponta para o arquivo no Linux. Você pode instalar com o cardápio vazio e cadastrá-lo depois com `sudo brasa restaurant --file "$perfil"`. [Formato e exemplo](PERFIL_DO_RESTAURANTE.md). A opção `--install-dependencies` permite instalar dependências ausentes. O servidor precisa de Ubuntu 22.04 ou mais recente, Python 3.10+, systemd e Docker com Compose. Na implantação por IPv4, confira a disponibilidade da porta 80 e da porta HTTPS escolhida conforme o [guia de HTTPS por IP](ACESSO_POR_IP.md).

## 2. Atualizações

A instalação gerenciada requer lançamentos assinados pelo publicador. O administrador escolhe se quer habilitar a verificação agendada. O cliente Raspberry verifica o pacote na origem HTTPS já pareada. As verificações agendadas do servidor e do cliente seguem suas janelas de manutenção.

A imagem candidata é construída antes da troca, mantendo a versão atual atendendo durante a preparação. Para ativar uma nova versão, o gerenciador verifica a disponibilidade novamente, fecha o proxy e para a aplicação do projeto, gera um snapshot consistente do banco e inicia a candidata. Somente depois das verificações de saúde e banco o tráfego é reaberto e o HTTPS é conferido.

O controle de disponibilidade considera pedidos ainda não entregues, chamados ainda não concluídos e uma janela de pelo menos **10 minutos sem atividade real de atendimento**. Voz ativa, digitação e ações na interface mantêm os sinais de atividade. Consultas automáticas de status, bootstrap e atualização não mantêm o sistema ocupado. Rastreamento ausente ou inválido bloqueia a atualização automática.

Falha antes da abertura do tráfego permite recuperar a geração e o snapshot preservados. **Depois que o proxy foi aberto, uma falha de verificação HTTPS não restaura um banco antigo**: o código e o banco atuais são mantidos, e o gerenciador informa a pendência para retomada. Essa separação evita apagar pedidos que possam ter chegado após a abertura.

O Raspberry consulta apenas `/api/client-update/manifest` e `/api/client-update/package` na origem HTTPS pareada. O manifesto informa revisão, SHA256 e tamanho; não manda buscar outro endereço. O cliente valida certificado, checksum, limites e caminhos do ZIP, prepara a versão e as dependências fora da versão ativa, verifica novamente a quietude e reinicia o serviço. Se a nova revisão não responder à verificação local, reativa a versão anterior. Pareamento e configuração privada permanecem fora dessa troca.

## 3. Operar o servidor

Execute no terminal SSH:

```bash
sudo brasa status
sudo brasa update
sudo brasa auto-update off
read -r -p 'Horário local para atualização (HH:MM): ' horario
sudo brasa auto-update on --at "$horario"
sudo brasa rollback
```

- `status` mostra revisão instalada, revisão anterior, timer e prontidão para atualização, sem imprimir credenciais.
- `update` busca e aplica uma nova revisão quando a janela de manutenção estiver disponível.
- `rollback` troca o **código** pela geração anterior, preservando o banco atual. Não é uma restauração de histórico de pedidos. Depois do rollback, o timer é pausado para não reaplicar o lançamento na madrugada seguinte; use `auto-update on` quando decidir voltar ao fluxo normal.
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

## 4. Instalar e operar o Raspberry

Use o ZIP atualizado **do cliente**, que contém `install-managed.sh`, `updater.py` e a interface compilada. O ZIP de bootstrap do servidor não é o instalador do totem. O pacote do cliente também pode ser obtido em `/api/client-update/package` no site Linux, após login administrativo.

No Raspberry Pi OS com sessão gráfica, Python 3.10+, suporte a `venv`, Chromium e `systemd --user`, extraia o pacote e execute como o **usuário da sessão gráfica**, sem `sudo`:

```bash
bash install-managed.sh
read -r -p 'Origem HTTPS deste restaurante: ' origem
~/.local/bin/brasa-cliente pair --server "$origem"
```

No site Linux, entre em **Configurações → Totens do restaurante** e crie o código temporário com o nome do equipamento e sua mesa. O comando de pareamento solicita esse código sem exibi-lo. Alternativamente, `bash install-managed.sh --server "$origem"` já solicita o pareamento durante a primeira instalação.

O serviço local abre somente em `127.0.0.1:8080`. No Chromium desse Raspberry, abra `http://localhost:8080/?kiosk=1`, autorize o microfone e confira saída de áudio e botão. A mesa é fixada pelo servidor no pareamento. O início automático do Chromium é separado: configure o `kiosk.sh` da versão `~/.local/share/brasa-mesa-ia/current/` no autostart da sessão gráfica.

As versões ficam em `~/.local/share/brasa-mesa-ia/releases/`, com o link `current`. O comando instalado fica em `~/.local/bin/brasa-cliente`; use o caminho completo se essa pasta ainda não estiver no `PATH`.

```bash
~/.local/bin/brasa-cliente status
~/.local/bin/brasa-cliente update --check-only
~/.local/bin/brasa-cliente update
~/.local/bin/brasa-cliente auto-update off
read -r -p 'Horário local no totem (HH:MM): ' horario
~/.local/bin/brasa-cliente auto-update on --at "$horario"
systemctl --user list-timers brasa-mesa-cliente-update.timer
journalctl --user -u brasa-mesa-cliente-update.service -n 60
```

`--check-only` também respeita a quietude: um totem em uso pode adiar até a consulta de atualização. Para uma parada manual combinada, existe `brasa-cliente update --allow-busy`. Não há comando manual de rollback no cliente; a reversão descrita acima ocorre automaticamente se a ativação de uma atualização falhar.

O timer começa desligado. O horário escolhido usa o fuso do equipamento. Os serviços e o timer são do usuário. Precisam do gerenciador `systemd --user` ativo no horário programado; o instalador não habilita *lingering*, login automático do Linux ou abertura automática do navegador. Em um totem, configure e valide a sessão gráfica conforme a política do equipamento. Sem sessão/gerenciador de usuário ativo, não conte com atualização naquele horário.

Se um dispositivo foi revogado, gere um novo código administrativo e pareie novamente:

```bash
~/.local/bin/brasa-cliente pair --server "$origem" --replace
```

O serviço é reiniciado após o novo pareamento. Não substitua o arquivo privado por uma cópia de outro totem.

## Verificação e limites

O projeto inclui testes automatizados dos contratos de autenticação, isolamento por mesa, integridade dos pacotes, disponibilidade e recuperação. A construção de uma imagem não substitui a homologação funcional do atendimento; não há uma esteira de CI configurada por este procedimento.

Docker, `systemd`, emissão pública do certificado, conexão SSH do Windows e áudio/GPIO do Raspberry precisam ser verificados nos equipamentos reais. Os testes deste ambiente não constituem comprovação de implantação nesse servidor. Conclua os testes de login, pedido, cozinha, chamado, voz e atualização antes de colocar as mesas em operação.
