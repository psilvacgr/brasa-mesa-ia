# Cliente Raspberry · Brasa Mesa IA

Informe a origem HTTPS do restaurante no pareamento. A configuração de exemplo é vazia e o GPIO inicia desativado.

Este pacote contém somente a interface do totem, um proxy local e a ponte do botão GPIO. O cardápio, os pedidos, os usuários, os chamados e a chave OpenAI ficam no servidor Linux central.

O ZIP não contém `.env`, banco, chave OpenAI, senha administrativa ou credencial de dispositivo. Depois de instalar, o pareamento cria uma credencial exclusiva e revogável, limitada à mesa. Ela fica no arquivo privado `~/.config/brasa-mesa-ia/device.json` (permissão `600`), nunca no JavaScript nem no armazenamento do navegador. O nome de usuário do serviço precisa ser o mesmo que realizou o pareamento.

## Instalação

Use Raspberry Pi OS com interface gráfica, Python 3.10+ e Chromium. No terminal, dentro desta pasta:

```bash
bash install.sh
./.venv/bin/python client.py pair --server https://SEU-DOMINIO
```

O administrador cria um código temporário no site em **Configurações → Totens do restaurante**. O comando pede esse código sem exibi-lo. Não coloque senhas administrativas nem chave OpenAI no Raspberry. O servidor precisa ter HTTPS com certificado válido.

```bash
bash start.sh
```

Em outro terminal:

```bash
bash kiosk.sh
```

O navegador abre `http://localhost:8080/?kiosk=1`. A mesa vem do pareamento; não é escolhida por parâmetro de URL. Autorize o microfone na primeira utilização e teste saída de áudio. Áudio da IA continua dependendo de internet.

## Botão físico

GPIO começa desativado. Confirme a pinagem da tela antes de escolher um GPIO livre. O serviço usa numeração **BCM**, botão momentâneo entre GPIO livre e GND, resistor de pull-up interno e filtro de repique. Não ligue tensão externa ao GPIO.

Após confirmar um pino livre e instalar `python3-gpiozero`/`python3-lgpio` do sistema, configure `GPIO_PIN` no serviço. O usuário precisa ter acesso ao grupo `gpio`. Não rode o servidor como root.

```bash
GPIO_PIN=NUMERO_BCM_LIVRE bash start.sh
```

O navegador local recebe um evento por pressão e usa o mesmo controle de voz da tela. A ponte do botão não escuta na rede.

## Inicialização e manutenção

### Instalação gerenciada e atualizações automáticas

No pacote novo do cliente, use o terminal do **usuário da sessão gráfica**, sem `sudo`. O sistema precisa oferecer Python 3.10+, `venv`, acesso ao serviço `systemd --user` e saída HTTPS para instalar dependências. Raspberry Pi OS de 64 bits é o ambiente previsto.

```bash
read -r -p 'Origem HTTPS do seu restaurante: ' origem
bash install-managed.sh --server "$origem"
```

Se esse usuário ainda não estiver pareado, o instalador solicita o código temporário sem exibi-lo. Um pareamento existente é preservado; o instalador recusa substituir silenciosamente seu servidor. O pacote inclui a interface compilada, mas não contém credencial GitHub, senha administrativa ou chave OpenAI. O Raspberry baixa suas atualizações pelo servidor do restaurante, usando a credencial revogável já criada no pareamento; a leitura do GitHub fica a cargo do servidor.

As versões ficam em `~/.local/share/brasa-mesa-ia/releases/`, com um link `current`. O arquivo privado `~/.config/brasa-mesa-ia/device.json` fica fora das versões e não é substituído pelas atualizações. O comando é instalado em `~/.local/bin/brasa-cliente`:

```bash
~/.local/bin/brasa-cliente status
~/.local/bin/brasa-cliente update --check-only
~/.local/bin/brasa-cliente update
~/.local/bin/brasa-cliente auto-update off
read -r -p 'Horário local para atualização (HH:MM): ' horario
~/.local/bin/brasa-cliente auto-update on --at "$horario"
```

Numa instalação nova a verificação automática fica desligada. Para ativá-la, forneça um horário local. Na primeira instalação também se pode passar `--auto-update-at HH:MM`. O timer usa o fuso do equipamento, com até cinco minutos de variação. Um agendamento existente pode ser reativado com `auto-update on`. Ele não executa uma atualização atrasada quando o equipamento é ligado em outro horário. Verifique o agendamento e os registros com:

```bash
systemctl --user list-timers brasa-mesa-cliente-update.timer
journalctl --user -u brasa-mesa-cliente-update.service -n 60
```

Os serviços de usuário iniciam junto da sessão desse usuário. Em um totem, configure a sessão gráfica e seu login automático conforme a política do equipamento; o instalador não altera logins do sistema nem abre o microfone. Para iniciar o Chromium em modo quiosque, use o `kiosk.sh` da versão `current` no autostart da sessão gráfica.

A atualização valida HTTPS, tamanho, SHA256 e os caminhos do ZIP; prepara as dependências em uma versão inativa e só então troca o link e reinicia o cliente. Se o cliente novo não responder com a revisão esperada, o atualizador volta à versão anterior. Falhas de instalação ficam em diretórios ocultos de diagnóstico dentro de `releases/`; uma nova tentativa do mesmo pacote prepara novamente a versão sem apagar o pareamento.

Enquanto houver atividade recente do atendimento, a atualização é adiada. O navegador envia sinais durante conversa por voz, digitação e ações; consultas automáticas e o WebSocket aberto não mantêm o totem ocupado. O atualizador exige dez minutos sem esses sinais e confere novamente depois de preparar a nova versão. Para uma manutenção manual que possa interromper uma conversa, o operador pode usar explicitamente `brasa-cliente update --allow-busy`.

Para parear novamente após revogação, use:

```bash
~/.local/bin/brasa-cliente pair --server "$origem" --replace
```

O serviço é reiniciado após o novo pareamento. O GPIO escolhido no arquivo privado do equipamento é preservado. O cadastro do dispositivo continua sendo administrado no servidor.

Edite `brasa-mesa-cliente.service.example` para o usuário e caminho reais. Instale o serviço após parear com esse usuário. O início automático do Chromium é uma configuração separada da sessão gráfica; `kiosk.sh` pode ser usado no autostart do desktop.

Se o dispositivo for revogado no servidor, pareie novamente com um novo código:

```bash
./.venv/bin/python client.py pair --server https://SEU-DOMINIO --replace
```

`--config /caminho/device.json` é uma opção global antes de `pair` ou `serve`; pode ser usada para mover a configuração privada. Atualizar os arquivos do pacote não deve sobrescrever esse arquivo.

## Contrato técnico

- Serviço local somente em `127.0.0.1:8080`; `MESA_LOCAL_PORT` altera a porta local. Use o mesmo valor no serviço do cliente, no serviço de atualização, na sessão do Chromium e nos comandos manuais.
- Host e Origin validados; a página não funciona por IP de LAN e não aceita requisições de outras origens.
- Proxy permite apenas bootstrap, sessões de atendimento, ações, chat, consulta do pedido e emissão de token efêmero de voz. O servidor central valida mesa e sessão em cada requisição.
- Cabeçalhos do navegador, cookies e credenciais de administração não são encaminhados. O proxy monta o Bearer do dispositivo. Redirecionamentos não são seguidos.
- Credencial permanente OpenAI fica no servidor; o navegador recebe somente a credencial efêmera necessária ao WebRTC.
- Nenhum pedido ou transcrição é persistido no serviço local. O navegador guarda apenas os identificadores de sessão usados pela interface.
- Sem pareamento, a tela local mostra a orientação de conexão. Um arquivo com permissões inseguras é recusado.

Para testes automatizados, `--development-local-http` permite parear somente contra HTTP em loopback. Essa opção não permite HTTP em IP de LAN ou domínio externo e não deve ser usada na instalação do restaurante.

## Licenças no pacote

A pasta `web/` do pacote acompanha a instalação. Nela, `LICENSE.txt` traz a licença MIT do projeto, `THIRD-PARTY-NOTICES.md` contém as licenças das dependências JavaScript, `TAILWIND-LICENSE.txt` contém a licença do Tailwind CSS e `images/CREDITS.md` identifica as fotografias.
