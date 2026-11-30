# Brasa · Mesa IA

Demonstração de atendimento de uma hamburgueria por voz, com a Bia, pedidos na cozinha e chamados para garçons. Esta edição executa em um servidor Linux próprio e atende vários totens Raspberry pelo mesmo sistema.

O Site já publicado no ChatGPT continua independente e disponível durante a homologação. Este projeto não o desativa e não sincroniza automaticamente com o banco dele.

## Componentes

| Componente | Função |
| --- | --- |
| Interface web | Login administrativo, atendimento, cardápio, cozinha, garçons e pareamento de dispositivos |
| Servidor Linux | API, banco SQLite, autenticação, credenciais da OpenAI e integração de voz |
| Cliente Raspberry | Interface local, botão GPIO e comunicação autenticada com o servidor |
| OpenAI | Conversa e áudio; o modelo não é executado no Raspberry |

O catálogo inicial tem quatro hambúrgueres, refrigerantes, sucos e águas. A Bia oferece complementos de bebidas, revisa o pedido antes do envio e consulta o andamento registrado no Kanban. Chamados humanos ficam amarelos após 2 minutos, vermelhos após 5 minutos e urgentes quando o cliente solicita novamente antes da conclusão.

## Instalação

Para usar o [instalador gerenciado](docs/INSTALADOR_ATUALIZACOES.md), obtenha o instalador e a chave pública de lançamento por um canal de confiança. O operador informa o destino. O servidor baixa por HTTPS e verifica a assinatura da versão. A instalação gerenciada precisa de uma versão assinada disponível.

O agendamento de atualizações do servidor é opcional. O Raspberry recebe seu pacote do servidor já pareado e aguarda uma janela sem atendimento. Consulte [versões assinadas e migração](docs/ATUALIZACOES_ASSINADAS.md) antes de atualizar uma instalação anterior.

Para a instalação manual, siga:

1. No servidor, siga [Instalação no Linux](docs/INSTALACAO_LINUX.md).
2. Crie o administrador pelo terminal do servidor; não existe senha padrão.
3. Acesse o site por HTTPS e gere um código na área **Configurações → Totens do restaurante**.
4. No totem, siga [Instalação do Raspberry](docs/RASPBERRY.md) e informe esse código.
5. Execute a [homologação](docs/HOMOLOGACAO.md) antes de trocar a operação para o novo servidor.

O acesso pode usar um domínio com HTTPS ou [HTTPS diretamente no IP e porta](docs/ACESSO_POR_IP.md), com certificado público para o IP. Defina a origem exata antes de iniciar o serviço.

## O que permanece no servidor

A chave da OpenAI, os hashes das senhas, as sessões administrativas e o banco do restaurante permanecem no servidor. O pacote de instalação do Raspberry não contém chave, senha, token de produção, banco ou dados de clientes.

Após o pareamento, cada Raspberry recebe uma credencial própria, limitada ao dispositivo e à mesa cadastrada. Essa credencial é armazenada localmente com permissão restrita e pode ser revogada pelo painel; ela não dá acesso administrativo. Sem uma identidade de dispositivo, não seria possível distinguir um totem autorizado de um navegador qualquer.

## Documentação

- [Arquitetura e autenticação](docs/ARQUITETURA.md)
- [Instalação Linux, Docker e HTTPS](docs/INSTALACAO_LINUX.md)
- [Instalador Windows/Linux e atualizações automáticas pelo GitHub](docs/INSTALADOR_ATUALIZACOES.md)
- [Acesso HTTPS por IP e porta, sem domínio](docs/ACESSO_POR_IP.md)
- [Raspberry, áudio e botão físico](docs/RASPBERRY.md)
- [Operação, backup, restauração e atualização](docs/OPERACAO.md)
- [Roteiro de homologação e convivência com o Site atual](docs/HOMOLOGACAO.md)
- [Segurança](SECURITY.md)
- [Validação executada e limites](docs/VALIDACAO.md)

## Desenvolvimento e testes

Requer Node.js 22.13 ou superior e Python 3.12. O servidor usa um único processo de aplicação e um banco SQLite persistente. As versões de dependências instaladas devem seguir os arquivos de lock do projeto.

```bash
npm ci --include=dev
npm run build
python3 -m venv .venv
.venv/bin/python -m pip install -r server/requirements-dev.txt
.venv/bin/python -m pytest server/tests raspberry/tests deploy/tests installer/tests -q
npm run test:web
```

O arquivo `.env.example` é um modelo vazio. Um `.env` preenchido, bancos, backups, configurações de dispositivos e diretórios de dependências não devem entrar no Git. Os testes usam bancos temporários e respostas simuladas da OpenAI; o teste do microfone e da saída de som é feito no equipamento real.

Para gerar os pacotes sem credenciais de execução:

```bash
npm run build:raspberry
npm run scan:release
npm run package:release
```

O pacote `brasa_mesa_ia_linux_v2.zip` inclui servidor, fontes, interface compilada e documentação. O pacote `brasa_mesa_ia_raspberry_cliente_v2.zip` contém apenas o cliente e a interface pública; a configuração do dispositivo é criada depois do pareamento.

## Licença

O código próprio do Brasa · Mesa IA está disponível sob a [licença MIT](LICENSE). As fotografias têm [créditos e licença próprios](public/images/CREDITS.md). Cada dependência mantém sua licença de origem.
