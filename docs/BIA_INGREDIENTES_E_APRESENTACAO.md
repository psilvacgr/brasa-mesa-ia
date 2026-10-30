# Bia: retiradas e apresentação do cardápio

## Retirar ingredientes

O rascunho registra `removed_ingredients` por linha, com os nomes do catálogo. A Bia pode registrar a retirada ao adicionar o lanche ou usar `set_removed_ingredients` para ajustar uma linha existente. A lista completa substitui a anterior; uma lista vazia restaura os ingredientes. Notas, quantidade e preço são preservados. Quantidades e observações também podem ser alteradas sem perder as retiradas.

As marcações “Sem…” aparecem no carrinho, na revisão, na cozinha e no acompanhamento do pedido. Lanches iguais com retiradas diferentes ficam em linhas separadas. Uma mudança invalida a revisão anterior: o cliente precisa revisar e confirmar novamente. Pedidos enviados não são alterados por essas ferramentas; a Bia orienta solicitar ajuda do garçom. A retirada não é uma garantia sobre alergias ou contaminação cruzada.

Na tela, abra o lanche e marque os ingredientes que deseja retirar. Exemplos para conversar com a Bia: “Quero um Clássico sem cebola e sem tomate” e “Retire a cebola do meu Clássico”. Se houver mais de uma linha possível, a Bia deve esclarecer qual delas o cliente quer ajustar.

## Foto durante a fala e ingredientes em camadas

`present_products` valida de um a dez IDs diferentes do catálogo e retorna uma sequência de trechos. O modo `photo` apresenta nome, foto, descrição e preço atual. O modo `ingredients` começa pela foto e depois segue os ingredientes na ordem do catálogo.

O navegador pede uma resposta de áudio por trecho, com ferramentas desativadas durante essa leitura. Cada resposta recebe identificadores próprios; o quadro aparece ao receber `output_audio_buffer.started` daquela resposta. O próximo trecho só é solicitado depois de a resposta terminar e seu buffer de áudio ser drenado. Deltas de transcrição não controlam a troca das imagens.

O desenho do lanche é uma ilustração SVG leve, com uma camada para cada ingrediente real do catálogo e destaque no ingrediente narrado. Não é uma fotografia do lanche desmontado. A tela respeita redução de movimento e foi adaptada para 800×480 e 480×800.

Uma nova fala, texto digitado, cancelamento ou encerramento interrompe a apresentação. Respostas atrasadas não podem retomar a sequência anterior. Se os eventos de reprodução não chegarem, a apresentação encerra após um limite de segurança, sem adivinhar o tempo da fala. O início do quadro acompanha o evento de streaming do servidor; ainda pode haver pequeno atraso de rede/reprodução no equipamento. A sincronização física com microfone e alto-falante precisa ser homologada no Raspberry.

Na conversa somente por texto, a apresentação usa controles Anterior/Próximo e informa “Explore no seu ritmo”. Ela não simula uma fala inexistente.

## Atualizar o Raspberry

O servidor produz um pacote do cliente com a nova interface. No cliente com instalação gerenciada, execute como o usuário da sessão gráfica:

```bash
~/.local/bin/brasa-cliente update --check-only
~/.local/bin/brasa-cliente update
```

A atualização preserva o pareamento e respeita as verificações de atividade. O timer configurado verifica diariamente às 05h em America/Cuiaba, com até cinco minutos de variação. Atualizar só o servidor não comprova que um Raspberry físico já recebeu o pacote.

## Validação desta alteração

- Build TypeScript/Vite e 59 testes JavaScript aprovados, incluindo apresentação, interrupção, transcrição tardia e retomada.
- Testes Python executados em contêiner Linux isolado, sem banco ou credenciais de produção.
- Fluxo visual conferido em 800×480 e 480×800: retiradas, mudança de quantidade, linhas com preparos diferentes, revisão, cozinha e histórico.
- Voz real e Raspberry físico permanecem como homologação no equipamento; os testes de eventos de áudio usam simulações controladas.

Referências do protocolo: [eventos Realtime](https://developers.openai.com/api/reference/resources/realtime/server-events) e [interrupção e truncamento](https://developers.openai.com/api/docs/guides/realtime-conversations#interruption-and-truncation).
