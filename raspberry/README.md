# Cliente Raspberry · Brasa Mesa IA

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

Edite `brasa-mesa-cliente.service.example` para o usuário e caminho reais. Instale o serviço após parear com esse usuário. O início automático do Chromium é uma configuração separada da sessão gráfica; `kiosk.sh` pode ser usado no autostart do desktop.

Se o dispositivo for revogado no servidor, pareie novamente com um novo código:

```bash
./.venv/bin/python client.py pair --server https://SEU-DOMINIO --replace
```

`--config /caminho/device.json` é uma opção global antes de `pair` ou `serve`; pode ser usada para mover a configuração privada. Atualizar os arquivos do pacote não deve sobrescrever esse arquivo.

## Contrato técnico

- Serviço local somente em `127.0.0.1:8080`; `MESA_LOCAL_PORT` altera a porta local.
- Host e Origin validados; a página não funciona por IP de LAN e não aceita requisições de outras origens.
- Proxy permite apenas bootstrap, sessões de atendimento, ações, chat, consulta do pedido e emissão de token efêmero de voz. O servidor central valida mesa e sessão em cada requisição.
- Cabeçalhos do navegador, cookies e credenciais de administração não são encaminhados. O proxy monta o Bearer do dispositivo. Redirecionamentos não são seguidos.
- Credencial permanente OpenAI fica no servidor; o navegador recebe somente a credencial efêmera necessária ao WebRTC.
- Nenhum pedido ou transcrição é persistido no serviço local. O navegador guarda apenas os identificadores de sessão usados pela interface.
- Sem pareamento, a tela local mostra a orientação de conexão. Um arquivo com permissões inseguras é recusado.

Para testes automatizados, `--development-local-http` permite parear somente contra HTTP em loopback. Essa opção não permite HTTP em IP de LAN ou domínio externo e não deve ser usada na instalação do restaurante.
