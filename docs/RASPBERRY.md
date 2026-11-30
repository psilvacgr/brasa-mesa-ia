# Cliente Raspberry

Para instalar o cliente com serviço e atualizações automáticas, use `bash install-managed.sh` como o usuário da sessão gráfica, conforme [instalador e atualizações](INSTALADOR_ATUALIZACOES.md#4-instalar-e-operar-o-raspberry). O procedimento abaixo continua disponível para executar o cliente manualmente. Use somente um modo de serviço por equipamento, evitando dois processos na porta 8080.

O pacote do Raspberry é um cliente do servidor central. Ele contém a interface, um serviço local de comunicação e a integração do botão. Não contém a API central, a chave da OpenAI, senha administrativa, token de produção, banco do restaurante ou dados de clientes.

## Preparação

Use Raspberry Pi OS com interface gráfica, Python 3.10 ou superior, acesso à internet e Chromium. Conecte a tela, um microfone reconhecido pelo Linux e uma saída de som. O navegador abrirá a interface local em `http://localhost:8080`; esse endereço é usado para a permissão de microfone e para a comunicação com o botão no mesmo equipamento.

Extraia o pacote do cliente em uma pasta do usuário do Raspberry. A partir da pasta do cliente:

```bash
bash install.sh
```

O instalador prepara o ambiente Python. Nenhuma chave da OpenAI deve ser configurada no Raspberry.

## Parear uma mesa

1. No site do servidor Linux, entre como administrador.
2. Abra **Configurações → Totens do restaurante** e gere um código informando um nome para o equipamento e sua mesa.
3. No Raspberry, execute:

```bash
read -r -p 'Origem HTTPS do restaurante: ' origem
.venv/bin/python client.py pair --server "$origem"
```

Informe o código quando o terminal solicitar. O código é temporário e de uso único. O cliente valida o certificado HTTPS e recebe uma credencial limitada àquele dispositivo e à mesa cadastrada.

Essa credencial é criada durante o pareamento e guardada em `~/.config/brasa-mesa-ia/device.json`, com permissão `0600` e diretório `0700`. Execute o pareamento com o mesmo usuário que executará o serviço. Ela não vem no download e não é enviada ao JavaScript da página. Caso o equipamento seja substituído ou perdido, revogue-o em **Configurações → Totens do restaurante** e faça outro pareamento. Não distribua uma configuração já pareada junto com a imagem de outros totens.

## Iniciar o totem

```bash
bash start.sh
```

Em outro terminal:

```bash
bash kiosk.sh
```

Primeiro permita o microfone no Chromium e faça um atendimento completo. A mesa é definida pelo cadastro do dispositivo; não deve ser alterada pela URL. Cozinha e garçons acessam o site HTTPS em outros computadores, com login.

O serviço local deve continuar limitado ao loopback. Não é necessário expor a porta 8080 do Raspberry à rede do restaurante.

## Botão físico

O botão usa uma entrada GPIO e GND, com filtro de repique e um evento por pressão. Consulte a pinagem da tela instalada e confirme um pino livre antes de configurar a entrada. Não há pino habilitado por padrão. Não conecte 5 V à entrada.

A pinagem escolhida e as permissões do usuário precisam ser conferidas no equipamento. O arquivo `raspberry/brasa-mesa-cliente.service.example` é um exemplo para execução automática; adapte o usuário e o caminho da instalação. O Chromium deve ser iniciado na sessão gráfica do usuário, depois do serviço local. A porta pode ser ajustada por `MESA_LOCAL_PORT`; mantenha a configuração do navegador e do serviço compatíveis.

## Verificações no equipamento

- A tela está na orientação correta e a interface não abre painéis administrativos.
- O microfone escolhido realmente captura a voz do cliente e o áudio sai pela saída esperada.
- Uma pressão no botão inicia ou encerra a conversa sem disparos duplicados.
- Ao concluir um pedido, a despedida termina antes de fechar a conexão de voz.
- Ao voltar, a assistente consulta o status registrado pela cozinha.
- Se a conexão cair, o cliente mostra o erro e permite tentar novamente; não deve afirmar que um pedido foi enviado sem confirmação do servidor.

Para detalhes específicos do instalador, consulte também o README incluído na pasta `raspberry`.
