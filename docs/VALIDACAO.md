# Validação da edição Linux

## Configuração por restaurante

Na revisão de 30 de novembro de 2026, passaram **462 testes Python e 82 testes JavaScript**. O TypeScript compilou, o Vite gerou a interface e os pacotes Linux e Raspberry passaram nas verificações de conteúdo e integridade.

- Em Docker local, o instalador ignorou o arquivo de configuração de outro restaurante deixado na pasta de execução. Um volume de certificados de outra instalação interrompeu o processo antes do uso. Ao retomar, o instalador reconheceu os três volumes que criou para dados e certificados.
- No atendimento por texto de uma cafeteria fictícia, o cliente pediu “tapioca de queijo e tomate sem tomate e café espresso” em uma frase e escolheu “Sem açúcar” para o café. Após a confirmação, a cozinha recebeu os dois itens com as escolhas corretas por R$ 26,00. Os testes também cobriram um pedido ambíguo e um segundo item esgotado, ambos com o rascunho preservado.
- O servidor gerou uma apresentação de 10 produtos com 80 ingredientes cada. O cliente de voz percorreu os 810 passos com eventos de áudio simulados. A resposta inicial ao serviço de voz continha apenas o identificador e a contagem de passos. Cada trecho de narração foi enviado na sua vez.
- Uma imagem construída com o Dockerfile do projeto foi iniciada sem rede externa, com volume de dados temporário e sem chave OpenAI. O banco começou sem cardápio nem identidade. O exemplo de cafeteria foi importado pela entrada padrão e um dispositivo pareado no ponto `B1` recebeu a identidade e os dois produtos corretos.
- Também foi reaberto um banco criado com a revisão pública anterior. Nome, cardápio e pedido confirmado ficaram iguais após a atualização.
- Em uma cantina simulada, o cliente retirou um ingrediente e escolheu o preparo de uma bebida. A cozinha recebeu o pedido confirmado com ambas as escolhas. Uma reimportação do perfil preservou o pedido já enviado.
- A interface de mesa e a de quiosque renderizaram ingredientes de um risoto sem foto. Os testes cobriram fotos próprias, pareamento, menus vazios, IDs de mesa e horários configuráveis.
- O cliente Raspberry foi testado em software. Windows PowerShell foi exercitado com o transporte SSH simulado em Linux. Publicação de certificado, voz na conta OpenAI do operador, áudio, GPIO e inicialização dos serviços no equipamento físico exigem homologação no destino.

## Revisão anterior para publicação pública

Em 30 de novembro de 2026, as suítes locais passaram com **394 testes Python e 74 testes JavaScript**. A compilação TypeScript/Vite, a verificação das entradas de distribuição e a geração dos dois ZIPs também passaram. As verificações cobriram assinatura do atualizador com chaves descartáveis de teste, exclusão de arquivos extras e rejeição de links simbólicos nas entradas selecionadas e preservação da origem já configurada. A validação ocorreu em ambiente de desenvolvimento, sem acessar o servidor do restaurante. Certificado público, implantação em equipamento real, áudio e GPIO precisam de homologação no destino.

## Validação anterior da edição Linux

Verificações executadas no ambiente de desenvolvimento em uma revisão anterior:

| Verificação | Resultado |
| --- | --- |
| Backend central, regras existentes, cliente Raspberry, instaladores e restauração | 343 testes Python aprovados |
| Cliente de voz, prioridades e atualização do Kanban | 36 testes JavaScript aprovados |
| TypeScript e compilação da interface | Aprovados |
| Instalação npm e build em cópia limpa, sem dependências do checkout anterior | Aprovados |
| Compilação e seleção dos arquivos do cliente Raspberry | Aprovadas |
| Varredura de padrões de credenciais e exclusão de dados de execução | Aprovada nos arquivos selecionados |
| Integração servidor ↔ cliente Raspberry | Aprovada em HTTP/ASGI isolado, com banco temporário |
| Origem HTTPS com IPv4 e porta 8443 | Login, cookie seguro e rejeição de Host/Origin divergentes aprovados em ASGI |
| Gerenciador GitHub do servidor | 57 testes incluídos no total Python; adoção, backup offline, rollback, rede e recuperação após crash |
| Cliente Raspberry e atualizador | 108 testes incluídos no total Python; pacote real produtor/consumidor, integridade, quietude e reversão |
| Heartbeat e revisão de implantação | Atividade real, polling inerte e sanitização da revisão aprovados em ASGI |

Os testes incluem senha e sessão administrativa, origem das requisições, pareamento único e temporário, credenciais individuais, isolamento de mesa e sessão, revogação, pedidos, andamento do Kanban, reforço e prioridade dos chamados e transcrição parcial sem autorizar pedido.

O backend Python concentra os testes de configuração da OpenAI. Os testes JavaScript desta edição concentram-se no cliente de voz do navegador, pois a API TypeScript específica da hospedagem anterior não faz parte desta implantação.

O `package-lock.json` foi regenerado a partir de apenas `package.json`, em diretório vazio. A validação usou outra cópia isolada contendo somente os fontes necessários ao build: `npm ci --include=dev` e `npm run build` concluíram com Node.js 24.22.1 e npm 11.9.0. A verificação de lançamento também rejeita locks que apontem para diretórios locais. O lock contém 103 entradas de pacotes e não contém dependências `link`, caminhos `file:` ou referências ao checkout do Site. Nenhum symlink da instalação limpa aponta para fora do seu próprio `node_modules`.

Limites desta validação:

- O instalador PowerShell foi revisado estaticamente; não foi executado em Windows neste ambiente. A instalação e os timers systemd também precisam ser executados nos equipamentos reais.
- Não há Docker disponível neste ambiente. O operador apresentou a saída de construção bem-sucedida da imagem no servidor de destino; a execução e o acesso público continuam em homologação.
- A configuração Caddy para IP foi conferida contra a documentação oficial e o YAML foi validado. A validação pelo binário Caddy, a emissão e a renovação do certificado precisam ser confirmadas no servidor de destino.
- A inspeção visual da nova tela de login ficou pendente porque o serviço de preview não conseguiu localizar o executável do Vite, apesar de a compilação pela linha de comando ter passado.
- Não foram executadas chamadas pagas à OpenAI nesta edição, nem gravado áudio real.
- Instalação no servidor de destino, DNS, certificado HTTPS, reinício automático, microfone, saída de áudio e botão físico ainda precisam seguir o roteiro de homologação.

Este relatório descreve uma validação anterior à publicação do repositório. O transporte, a política de atualização e os padrões do instalador mudaram desde então. Consulte [versões assinadas e migração](ATUALIZACOES_ASSINADAS.md) para o procedimento atual.

O Site original no ChatGPT permanece publicado, com banco independente. Nenhum processo deste pacote o desativa ou migra seus dados automaticamente.
