# Exemplo de botão do microfone em BCM 26

Neste exemplo de montagem, o botão momentâneo normalmente aberto liga **GPIO26 / BCM 26 / pino físico 37** ao **GND / pino físico 39**. O pull-up é interno: solto é HIGH; pressionado é LOW. O botão controla a captura por software e não participa da conexão de áudio. O pino físico 26 não é usado.

## Verificação antes de habilitar

Antes de definir `GPIO_PIN=26`, confira no equipamento a pinagem da tela LCD, os overlays ativos e consumidores do GPIO. Consulte `pinctrl get 26`, `gpioinfo` (quando disponível), `/boot/firmware/config.txt` e serviços que reservem o pino. Um GPIO sem consumidor reportado não substitui a conferência do esquema da tela. Se a tela ou outro serviço usar BCM 26, mantenha o GPIO desativado e informe o conflito; não remova overlays nem interrompa o outro consumidor para liberar o pino automaticamente.

O serviço começa sem GPIO quando nenhuma configuração seleciona um pino. O microfone começa desligado mesmo com o botão configurado.

## Arquitetura encontrada e controle

- `lib/mesa/voice.ts` usa `navigator.mediaDevices.getUserMedia` e WebRTC (`RTCPeerConnection`) do Chromium. Não há seleção de índice ALSA, PyAudio ou captura Python. Na primeira ativação, o navegador usa sua entrada de áudio configurada; a identificação da entrada obtida é preservada para reativar o mesmo microfone nessa conversa. O dispositivo físico deve ser conferido no Raspberry: não se presume uma placa USB ou modelo de microfone.
- `VoiceClient` controla o estado do microfone e informa a interface. Botão na tela e botão físico chamam a mesma alternância. A indicação “Microfone ligado” depende da captura pronta, não apenas do clique.
- Ao desligar, as faixas de captura são interrompidas, o envio de novos áudios cessa e o buffer de entrada é descartado. Não é feito um commit da fala parcial. A conexão Realtime e a reprodução da resposta são preservadas. A proteção existente contra captura da reprodução continua no adaptador de voz. Uma fala já concluída antes do clique não é desfeita.
- `raspberry/client.py` não abre microfone. Ele usa `gpiozero.Button(26, pull_up=True, bounce_time=0.2)` quando o pino 26 foi configurado. `when_pressed` emite somente a borda de pressão, sem repetição por botão segurado. Uma segunda barreira de 200 ms no loop filtra eventos muito próximos.
- O callback GPIO agenda trabalho com `loop.call_soon_threadsafe`; o envio WebSocket acontece no loop do aplicativo. Inicialização e encerramento são idempotentes; o encerramento remove o callback, libera o GPIO, cancela tarefas e fecha os sockets.
- `/api/hardware/events` permanece restrito ao navegador local pareado. Um clique gera `{ "type": "button_pressed" }` somente para a última conexão. A conexão anterior recebe `{ "type": "hardware_control", "active": false }` para desligar sua captura e permanece conectada. A nova recebe `active: true`; isso concede controle, sem abrir o microfone. Ao fechar a conexão ativa, a última sobrevivente recupera o controle, também sem iniciar captura. Um clique com falha de envio não é repetido em outra janela.
- Recomenda-se manter uma única janela do quiosque. O controle pela tela continua disponível sem GPIO. As regras de atendimento e de envio à cozinha não são alteradas pelo botão.

## Dependências e inicialização existentes

O lock `raspberry/requirements.txt` inclui `wsproto==1.3.2` para habilitar o WebSocket do Uvicorn. A instalação simples de `uvicorn` não inclui esse transporte. Essa versão é Python puro (`py3-none-any`), requer Python 3.10 ou superior e usa `h11>=0.16.0,<1`, compatível com o `h11==0.16.0` já fixado. Não é necessário instalar `websockets` ou compilar uma extensão para essa ponte. [Metadados oficiais no PyPI](https://pypi.org/project/wsproto/1.3.2/).

Validação da dependência: em um ambiente virtual Windows isolado, com Python 3.14.2, `uvicorn==0.54.0`, `wsproto==1.3.2` e sem `websockets`, o Uvicorn selecionou automaticamente o transporte `wsproto`. Um teste TCP real em loopback confirmou o handshake da rota `/api/hardware/events`, o recebimento de `button_pressed`, a entrega exclusiva à janela ativa, a devolução de controle após desconexão e a rejeição HTTP 403 para origem externa. `pip check` não encontrou dependências incompatíveis. O callback do botão foi simulado, o GPIO permaneceu desabilitado e o servidor central foi substituído por transporte local de teste; isso não valida o botão físico do Raspberry.

Use o usuário da sessão gráfica, que já executa `brasa-mesa-cliente.service`. O ambiente gerenciado é criado com `--system-site-packages`, permitindo usar os pacotes GPIO do Raspberry Pi OS:

```bash
sudo apt install python3-gpiozero python3-lgpio
id -nG
ls -l /dev/gpiochip* /dev/gpiomem
```

Se o usuário não tiver acesso ao GPIO, confirme o grupo proprietário dos dispositivos. Quando esse grupo for `gpio`, adicione somente o usuário do cliente a ele, se necessário; uma nova sessão de login é necessária para adquirir o grupo. Não execute toda a aplicação como root e não conceda permissão global de escrita aos dispositivos.

**Somente depois de verificar que o pino está livre**, acrescente um drop-in ao serviço existente:

```bash
systemctl --user edit brasa-mesa-cliente.service
```

```ini
[Service]
Environment=GPIO_PIN=26
```

```bash
systemctl --user daemon-reload
systemctl --user restart brasa-mesa-cliente.service
journalctl --user -u brasa-mesa-cliente.service -n 40
```

`GPIO_PIN=26` no ambiente do serviço tem precedência sobre `gpio_pin` no arquivo privado de pareamento, inclusive quando esse campo é `null`. Não é necessário editar nem substituir a credencial para habilitar o botão. Sem `GPIO_PIN`, vale o pino do arquivo; se ambos estiverem ausentes ou desativados, a ponte não reserva GPIO.

O drop-in fica fora das versões atualizáveis. Não crie outro serviço de captura. A instalação gerenciada já usa `install-managed.sh`, `~/.local/bin/brasa-cliente` e `~/.local/share/brasa-mesa-ia/current`. A atualização existente é:

```bash
~/.local/bin/brasa-cliente update --check-only
~/.local/bin/brasa-cliente update
```

A janela continua sendo iniciada na sessão gráfica pelo `kiosk.sh` da versão atual. Na primeira captura, o Chromium pode solicitar permissão para o microfone; o botão físico não contorna essa permissão. Confira também o volume e a entrada já selecionados no sistema.

Falha de biblioteca, reserva do pino ou permissão gera mensagem no journal e mantém o cliente de mesa e o controle na tela operacionais. Os logs não incluem credenciais nem detalhes de exceções que possam conter informações privadas.

## Validação

Os testes automatizados da ponte usam GPIO e WebSockets simulados. Eles verificam pull-up/BCM 26, debounce de 200 ms, primeiro e segundo clique, ausência de repetição enquanto segurado, callbacks de outra thread, inicialização/encerramento repetidos, falha de permissão, biblioteca ausente, conexão fechada e entrega exclusiva à janela ativa. Esses testes não comprovam o circuito, a entrada de áudio ou a tela LCD reais.

Comandos, executados na raiz do repositório:

```bash
python -m pytest raspberry/tests/test_client.py -q
npm run test:web
npm run build
```

Os testes de permissões POSIX e links simbólicos do cliente devem ser executados em Linux; eles não equivalem a testes de ACL do Windows.

Resultado desta alteração: `raspberry/tests/test_client.py` executado em Linux isolado com Docker teve **64 testes aprovados, 1 aviso, em 2,17 segundos**. O GPIO nesses testes é simulado; a execução não ocorreu no Raspberry real. O resultado inclui os testes POSIX que não podem ser validados da mesma forma no Windows. Na entrega desta revisão, o acesso SSH ao Raspberry estava indisponível; o GPIO não foi habilitado e a inspeção de conflito com a tela, o circuito e os cliques físicos continuam pendentes.

No Raspberry real, validar: inicialização com microfone desligado; clique liga e segundo clique desliga; pressão longa não alterna repetidamente; cliques rápidos respeitam o filtro; o botão na tela acompanha o físico; desligar durante uma frase não envia a fala parcial; reativar não reproduz entrada antiga; a resposta da assistente continua após desligar; LCD permanece funcional. Validar áudio e sincronização com uma conversa real, distinguindo esse resultado de testes simulados. Registrar a inspeção do GPIO e os resultados físicos no relatório da implantação.

## Arquivos desta alteração

- `lib/mesa/voice.ts`: estado e alternância da captura, descarte de entrada e preservação da conexão e reprodução.
- `app/page.tsx`: integração do botão físico e dos controles da tela com o estado do microfone.
- `app/components/kiosk-stage.tsx`: controle e indicação do microfone na tela da assistente.
- `app/components/product-presentation.tsx` e `app/components/product-presentation-kiosk.css`: controle acessível durante a apresentação de produtos.
- `raspberry/client.py`: ponte GPIO, debounce, entrega exclusiva de eventos e liberação de recursos.
- `raspberry/tests/test_client.py`: testes da ponte, ciclo de vida e contrato WebSocket.
- `tests/voice-client.test.mjs` e `tests/presentation-voice.test.mjs`: testes do áudio e da apresentação durante a alternância.
- `docs/BOTAO_MICROFONE_GPIO26.md`: ligação, configuração, arquitetura e limites da validação.
