# Brasa Mesa IA

Sistema de atendimento de mesa para restaurantes, cafés, pizzarias e outros estabelecimentos. O cliente consulta o cardápio, monta o pedido por toque, texto ou voz e confirma o envio. A cozinha recebe o pedido com quantidades e alterações. O salão acompanha os chamados e o cliente pode consultar o andamento na própria mesa.

Cada estabelecimento hospeda a aplicação em seu servidor Linux e define sua identidade, cardápio, preços e pontos de atendimento. Uma instalação nova começa com o cardápio vazio. O mesmo software atende estabelecimentos diferentes por meio de um [perfil de restaurante](docs/PERFIL_DO_RESTAURANTE.md).

## Ferramentas do restaurante

| Área | O que você pode fazer |
| --- | --- |
| Cardápio digital | Definir categorias próprias, ingredientes, fotos, preços, promoções e disponibilidade. Oferecer complementos por produto e indicar quais itens permitem retiradas. |
| Atendimento e pedidos | Escolher por toque ou conversar em português. Mostrar pratos e ingredientes, ajustar quantidades, registrar observações e revisar o pedido antes da confirmação. O cardápio e o pedido manual funcionam sem chave de IA. |
| Assistente de voz | Conectar a conta OpenAI do estabelecimento para conversar por áudio em tempo real, mostrar o prato durante a explicação e consultar o estado de um pedido. O operador escolhe o nome da assistente. |
| Cozinha | Acompanhar os pedidos por mesa no quadro de preparo, com ingredientes retirados, complementos e observações. Avançar de recebido para em preparo, pronto e entregue. |
| Salão | Receber chamados, ver o tempo de espera e priorizar um pedido de ajuda reforçado pelo cliente. Concluir o atendimento no painel. |
| Totens | Parear um Raspberry Pi com um código temporário, vinculá-lo à mesa e revogar o acesso pelo painel. O quiosque aceita toque, microfone e botão físico opcional. |
| Operação | Administrar acessos, fazer backup e restaurar o SQLite. O gerenciador verifica versões assinadas e pode atualizar em horário escolhido, respeitando atendimentos em andamento. |

## Primeira instalação

1. **Prepare o servidor e o acesso HTTPS.** O guia manual usa Docker Compose com um domínio, um proxy existente ou um IPv4 público. O operador informa o endereço e cria sua conta administrativa no próprio servidor. [Instalação Linux](docs/INSTALACAO_LINUX.md) · [HTTPS por IP](docs/ACESSO_POR_IP.md)
2. **Cadastre seu restaurante.** Prepare seu perfil JSON, valide e importe no servidor. Há um arquivo fictício de cafeteria para experimentar em uma instalação de teste. Ele só é carregado por escolha explícita. [Formato e comandos](docs/PERFIL_DO_RESTAURANTE.md) · [Exemplo de cafeteria](examples/cafeteria.json)
3. **Abra o painel e faça um pedido de teste.** Se usar um totem, gere um código em **Configurações → Totens do restaurante** e pareie o dispositivo. Confirme que o pedido chega à cozinha com o preparo solicitado. [Raspberry Pi](docs/RASPBERRY.md) · [Roteiro de homologação](docs/HOMOLOGACAO.md)

O [instalador gerenciado para Linux, com assistente opcional para Windows](docs/INSTALADOR_ATUALIZACOES.md), exige uma versão assinada e a chave pública do publicador obtida por canal de confiança. Enquanto o publicador não disponibilizar essa versão, use a instalação manual de uma revisão conferida. [Verificação de versões e migração](docs/ATUALIZACOES_ASSINADAS.md)

## Como o sistema funciona

A interface é feita com React e TypeScript. Uma API Python com FastAPI atende os navegadores e os totens e grava os dados em SQLite. O dispositivo recebe uma credencial própria após o pareamento. A chave permanente da OpenAI fica no servidor. Voz requer internet, microfone e acesso ao serviço da OpenAI. O Raspberry usa o servidor do restaurante para consultar o cardápio e enviar pedidos. [Arquitetura e autenticação](docs/ARQUITETURA.md)

A aplicação atende em português do Brasil e mostra preços em reais. A implantação descrita usa um banco por estabelecimento. [Configuração do restaurante](docs/PERFIL_DO_RESTAURANTE.md) · [Operação, backup e recuperação](docs/OPERACAO.md) · [Segurança](SECURITY.md)

## Desenvolvimento e distribuição

Use Node.js 22.13 ou superior e Python 3.12. Na raiz do repositório:

```bash
npm ci --include=dev
npm run build
npm run test:web
python3 -m venv .venv
.venv/bin/python -m pip install -r server/requirements-dev.txt -r raspberry/requirements.txt
.venv/bin/python -m pytest server/tests raspberry/tests deploy/tests installer/tests -q
```

Para gerar os pacotes do servidor e do cliente:

```bash
npm run build:raspberry
npm run scan:release
npm run package:release
```

Os dois ZIPs ficam em `outputs/`. O pacote do Raspberry contém a interface e o cliente de mesa. O pareamento, as fotos próprias e as configurações do estabelecimento são fornecidos na instalação. Os testes de áudio e GPIO físicos fazem parte da homologação local. [Validação e limites](docs/VALIDACAO.md)

O código próprio usa a [licença MIT](LICENSE). As [fotografias distribuídas](public/images/CREDITS.md) e as dependências têm licenças próprias.
